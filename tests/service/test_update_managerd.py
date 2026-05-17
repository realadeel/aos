"""Service-level tests for update-managerd health gating."""

from unittest.mock import MagicMock


def test_optional_services_do_not_block_mark_good(
        update_managerd_mod, mock_bus, monkeypatch):
    """Missing optional adapters should not fail the required service gate."""
    required = {
        bus_name for _, bus_name, _ in update_managerd_mod.REQUIRED_SERVICES
    }
    optional = {
        bus_name for _, bus_name, _ in update_managerd_mod.OPTIONAL_SERVICES
    }

    def get_object(bus_name, obj_path):
        if bus_name in required:
            return ('proxy', bus_name)
        if bus_name in optional:
            raise RuntimeError('not installed')
        return ('proxy', bus_name)

    def make_iface(proxy, iface_name):
        iface = MagicMock()
        iface.Health.return_value = ('healthy', 'ok', 1)
        return iface

    monkeypatch.setattr(update_managerd_mod.dbus, 'Interface', make_iface)
    mock_bus.get_object.side_effect = get_object

    service = update_managerd_mod.UpdateManagerd(mock_bus)

    assert service._check_all_services() is True


def test_required_service_failure_blocks_mark_good(
        update_managerd_mod, mock_bus, monkeypatch):
    """Any unhealthy required service should fail the mark-good gate."""
    failing_bus = update_managerd_mod.REQUIRED_SERVICES[0][1]

    def get_object(bus_name, obj_path):
        return ('proxy', bus_name)

    def make_iface(proxy, iface_name):
        iface = MagicMock()
        if proxy[1] == failing_bus:
            iface.Health.return_value = ('unhealthy', 'bad', 1)
        else:
            iface.Health.return_value = ('healthy', 'ok', 1)
        return iface

    monkeypatch.setattr(update_managerd_mod.dbus, 'Interface', make_iface)
    mock_bus.get_object.side_effect = get_object

    service = update_managerd_mod.UpdateManagerd(mock_bus)

    assert service._check_all_services() is False
