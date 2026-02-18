"""BLE audio device manager for AgentOS audio-brokerd.

Wraps the BlueZ D-Bus API (org.bluez) to manage Bluetooth audio devices:
scan, pair, connect, disconnect, auto-reconnect.

When a BLE audio device connects, signals the parent AudioBrokerd to
switch the ALSA device to 'bluealsa'. On disconnect, falls back to
the previous device (USB/onboard).

Uses exponential backoff for reconnection: 1s → 2s → 4s → ... → 30s max.
"""

import dbus
import logging
import time
import threading

logger = logging.getLogger('ble-manager')

# BlueZ D-Bus constants
BLUEZ_BUS = 'org.bluez'
BLUEZ_ADAPTER_IFACE = 'org.bluez.Adapter1'
BLUEZ_DEVICE_IFACE = 'org.bluez.Device1'
BLUEZ_PROPERTIES_IFACE = 'org.freedesktop.DBus.Properties'
BLUEZ_OBJECT_MANAGER_IFACE = 'org.freedesktop.DBus.ObjectManager'

# Audio profiles we care about
AUDIO_UUIDS = {
    '0000110b-0000-1000-8000-00805f9b34fb',  # A2DP Sink
    '0000110a-0000-1000-8000-00805f9b34fb',  # A2DP Source
    '0000111e-0000-1000-8000-00805f9b34fb',  # HFP HF
    '0000111f-0000-1000-8000-00805f9b34fb',  # HFP AG
    '00001108-0000-1000-8000-00805f9b34fb',  # HSP HS
    '00001112-0000-1000-8000-00805f9b34fb',  # HSP AG
}

RECONNECT_BACKOFF_MAX = 30  # seconds


class BLEManager:
    """Manages Bluetooth audio devices via BlueZ D-Bus API."""

    def __init__(self, system_bus, on_connect=None, on_disconnect=None):
        """
        Args:
            system_bus: dbus.SystemBus instance
            on_connect: callback(device_path, device_name) on BLE audio connect
            on_disconnect: callback(device_path, device_name) on BLE audio disconnect
        """
        self._bus = system_bus
        self._on_connect = on_connect
        self._on_disconnect = on_disconnect

        self._adapter_path = None
        self._connected_device = None   # (path, name)
        self._known_device = None       # last connected device for auto-reconnect
        self._reconnect_thread = None
        self._reconnect_running = False
        self._scanning = False

        self._available = self._init_bluez()

    def _init_bluez(self):
        """Initialize BlueZ adapter."""
        try:
            obj_mgr = self._bus.get_object(BLUEZ_BUS, '/')
            iface = dbus.Interface(obj_mgr, BLUEZ_OBJECT_MANAGER_IFACE)
            objects = iface.GetManagedObjects()

            for path, interfaces in objects.items():
                if BLUEZ_ADAPTER_IFACE in interfaces:
                    self._adapter_path = path
                    logger.info('found BT adapter: %s', path)

                    # Register for property changes to detect connect/disconnect
                    self._bus.add_signal_receiver(
                        self._on_properties_changed,
                        signal_name='PropertiesChanged',
                        dbus_interface=BLUEZ_PROPERTIES_IFACE,
                        bus_name=BLUEZ_BUS,
                        path_keyword='path')
                    return True

            logger.warning('no Bluetooth adapter found')
            return False
        except dbus.DBusException as e:
            logger.warning('BlueZ unavailable: %s', e)
            return False

    @property
    def available(self):
        return self._available

    @property
    def connected(self):
        return self._connected_device is not None

    @property
    def connected_device_name(self):
        if self._connected_device:
            return self._connected_device[1]
        return None

    def _on_properties_changed(self, interface, changed, invalidated,
                                path=None):
        """Handle BlueZ property changes (connect/disconnect detection)."""
        if interface != BLUEZ_DEVICE_IFACE:
            return

        if 'Connected' in changed:
            connected = bool(changed['Connected'])
            name = self._get_device_name(path) or 'unknown'

            if connected and self._is_audio_device(path):
                logger.info('BLE audio device connected: %s (%s)', name, path)
                self._connected_device = (path, name)
                self._known_device = (path, name)
                self._stop_reconnect()
                if self._on_connect:
                    self._on_connect(path, name)

            elif not connected and self._connected_device and \
                    self._connected_device[0] == path:
                logger.info('BLE audio device disconnected: %s', name)
                self._connected_device = None
                if self._on_disconnect:
                    self._on_disconnect(path, name)
                # Start auto-reconnect
                self._start_reconnect()

    def _get_device_name(self, device_path):
        """Get the friendly name of a BlueZ device."""
        try:
            dev = self._bus.get_object(BLUEZ_BUS, device_path)
            props = dbus.Interface(dev, BLUEZ_PROPERTIES_IFACE)
            return str(props.Get(BLUEZ_DEVICE_IFACE, 'Name'))
        except Exception:
            return None

    def _is_audio_device(self, device_path):
        """Check if a device supports audio profiles."""
        try:
            dev = self._bus.get_object(BLUEZ_BUS, device_path)
            props = dbus.Interface(dev, BLUEZ_PROPERTIES_IFACE)
            uuids = props.Get(BLUEZ_DEVICE_IFACE, 'UUIDs')
            return bool(set(str(u) for u in uuids) & AUDIO_UUIDS)
        except Exception:
            return False

    def _get_audio_devices(self):
        """Get all known audio devices from BlueZ."""
        devices = []
        try:
            obj_mgr = self._bus.get_object(BLUEZ_BUS, '/')
            iface = dbus.Interface(obj_mgr, BLUEZ_OBJECT_MANAGER_IFACE)
            objects = iface.GetManagedObjects()

            for path, interfaces in objects.items():
                if BLUEZ_DEVICE_IFACE in interfaces:
                    dev_props = interfaces[BLUEZ_DEVICE_IFACE]
                    uuids = set(str(u) for u in dev_props.get('UUIDs', []))
                    if uuids & AUDIO_UUIDS:
                        devices.append({
                            'path': str(path),
                            'name': str(dev_props.get('Name', 'Unknown')),
                            'address': str(dev_props.get('Address', '')),
                            'paired': bool(dev_props.get('Paired', False)),
                            'connected': bool(dev_props.get('Connected', False)),
                            'trusted': bool(dev_props.get('Trusted', False)),
                        })
        except Exception as e:
            logger.error('cannot list BLE devices: %s', e)
        return devices

    # ── Public methods ──────────────────────────────────────

    def scan(self, duration_seconds=10):
        """Start BLE discovery scan.

        Returns list of discovered audio devices after scan completes.
        Blocking call (runs for duration_seconds).
        """
        if not self._available:
            return []

        try:
            adapter = self._bus.get_object(BLUEZ_BUS, self._adapter_path)
            adapter_iface = dbus.Interface(adapter, BLUEZ_ADAPTER_IFACE)

            # Set discovery filter for audio devices
            try:
                adapter_iface.SetDiscoveryFilter({
                    'UUIDs': dbus.Array(list(AUDIO_UUIDS), signature='s'),
                    'Transport': 'auto',
                })
            except Exception:
                pass  # older BlueZ may not support filters

            self._scanning = True
            adapter_iface.StartDiscovery()
            logger.info('BLE scan started (%ds)', duration_seconds)

            time.sleep(duration_seconds)

            adapter_iface.StopDiscovery()
            self._scanning = False
            logger.info('BLE scan stopped')

        except dbus.DBusException as e:
            logger.error('scan failed: %s', e)
            self._scanning = False

        return self._get_audio_devices()

    def pair(self, device_path):
        """Pair with a BLE device.

        Args:
            device_path: BlueZ D-Bus path (e.g., /org/bluez/hci0/dev_XX_XX_XX_XX_XX_XX)

        Returns (success: bool, error: str)
        """
        if not self._available:
            return False, 'Bluetooth unavailable'

        try:
            dev = self._bus.get_object(BLUEZ_BUS, device_path)
            dev_iface = dbus.Interface(dev, BLUEZ_DEVICE_IFACE)
            props = dbus.Interface(dev, BLUEZ_PROPERTIES_IFACE)

            # Trust the device (auto-accept)
            props.Set(BLUEZ_DEVICE_IFACE, 'Trusted', dbus.Boolean(True))

            if not bool(props.Get(BLUEZ_DEVICE_IFACE, 'Paired')):
                dev_iface.Pair()

            name = str(props.Get(BLUEZ_DEVICE_IFACE, 'Name'))
            logger.info('paired with %s (%s)', name, device_path)
            return True, ''

        except dbus.DBusException as e:
            error = str(e)
            logger.error('pair failed: %s', error)
            return False, error

    def connect(self, device_path):
        """Connect to a paired BLE audio device.

        Args:
            device_path: BlueZ D-Bus path

        Returns (success: bool, error: str)
        """
        if not self._available:
            return False, 'Bluetooth unavailable'

        try:
            dev = self._bus.get_object(BLUEZ_BUS, device_path)
            dev_iface = dbus.Interface(dev, BLUEZ_DEVICE_IFACE)
            dev_iface.Connect()

            name = self._get_device_name(device_path) or 'unknown'
            logger.info('connecting to %s (%s)', name, device_path)
            # The _on_properties_changed callback will fire when connected
            return True, ''

        except dbus.DBusException as e:
            error = str(e)
            logger.error('connect failed: %s', error)
            return False, error

    def disconnect(self):
        """Disconnect the currently connected BLE audio device.

        Returns (success: bool, error: str)
        """
        if not self._connected_device:
            return False, 'no device connected'

        path, name = self._connected_device
        self._stop_reconnect()  # don't auto-reconnect after explicit disconnect
        self._known_device = None

        try:
            dev = self._bus.get_object(BLUEZ_BUS, path)
            dev_iface = dbus.Interface(dev, BLUEZ_DEVICE_IFACE)
            dev_iface.Disconnect()
            logger.info('disconnected %s', name)
            return True, ''
        except dbus.DBusException as e:
            error = str(e)
            logger.error('disconnect failed: %s', error)
            return False, error

    def get_state(self):
        """Return BLE state as a dict."""
        return {
            'available': self._available,
            'scanning': self._scanning,
            'connected': self.connected,
            'connected_device': self._connected_device[1] if self._connected_device else None,
            'connected_path': self._connected_device[0] if self._connected_device else None,
            'known_devices': self._get_audio_devices(),
            'auto_reconnect': self._reconnect_running,
        }

    # ── Auto-reconnect ──────────────────────────────────────

    def _start_reconnect(self):
        """Start auto-reconnect loop for the last known device."""
        if not self._known_device or self._reconnect_running:
            return

        self._reconnect_running = True
        self._reconnect_thread = threading.Thread(
            target=self._reconnect_loop, daemon=True)
        self._reconnect_thread.start()
        logger.info('auto-reconnect started for %s', self._known_device[1])

    def _stop_reconnect(self):
        """Stop the auto-reconnect loop."""
        self._reconnect_running = False

    def _reconnect_loop(self):
        """Exponential backoff reconnection loop."""
        backoff = 1
        while self._reconnect_running and self._known_device:
            if self._connected_device:
                # Already reconnected (via external event)
                break

            path, name = self._known_device
            logger.info('reconnect attempt for %s (backoff %ds)', name, backoff)

            try:
                dev = self._bus.get_object(BLUEZ_BUS, path)
                dev_iface = dbus.Interface(dev, BLUEZ_DEVICE_IFACE)
                dev_iface.Connect()
                # If Connect() succeeds, _on_properties_changed will fire
                # and set _connected_device
                time.sleep(2)  # give it a moment
                if self._connected_device:
                    logger.info('reconnected to %s', name)
                    break
            except Exception as e:
                logger.info('reconnect failed: %s', e)

            time.sleep(backoff)
            backoff = min(backoff * 2, RECONNECT_BACKOFF_MAX)

        self._reconnect_running = False
