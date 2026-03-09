#!/usr/bin/env python3
"""AgentOS Local Model Manager.

Manages local model inventory for inference-routerd.
Tracks installed models, their capabilities, and storage usage.

Models are stored under /var/lib/agentos/models/ with a manifest.json
tracking what's installed. For v0.1 this manages the inventory and
provides the query interface — actual model download/verification
will be added when local inference backends are wired.
"""

import dbus
import dbus.service
import dbus.mainloop.glib
from gi.repository import GLib
import json
import os
import time
import logging

logging.basicConfig(level=logging.INFO, format='%(name)s: %(message)s')
logger = logging.getLogger('model-managerd')

MODELS_DIR = '/var/lib/agentos/models'
MANIFEST_FILE = os.path.join(MODELS_DIR, 'manifest.json')


class ModelStore:
    """Manages local model inventory on disk."""

    def __init__(self, models_dir=MODELS_DIR):
        self.models_dir = models_dir
        self.manifest_file = os.path.join(models_dir, 'manifest.json')
        self.models = {}  # model_id -> model info dict
        self._ensure_dirs()
        self._load_manifest()

    def _ensure_dirs(self):
        """Create model storage directory if needed."""
        try:
            os.makedirs(self.models_dir, mode=0o755, exist_ok=True)
            # Ensure world-readable so inference-routerd can access model files
            os.chmod(self.models_dir, 0o755)
        except OSError as e:
            logger.error('cannot create models dir %s: %s',
                         self.models_dir, e)

    def _load_manifest(self):
        """Load model manifest from disk."""
        if not os.path.exists(self.manifest_file):
            self.models = {}
            self._save_manifest()
            logger.info('created empty manifest at %s', self.manifest_file)
            return

        try:
            with open(self.manifest_file, 'r') as f:
                data = json.load(f)
            self.models = data.get('models', {})
            logger.info('loaded manifest: %d models', len(self.models))
        except Exception as e:
            logger.error('failed to load manifest: %s', e)
            self.models = {}

    def _save_manifest(self):
        """Save model manifest to disk."""
        try:
            data = {
                'version': 1,
                'models': self.models,
                'updated': time.time(),
            }
            with open(self.manifest_file, 'w') as f:
                json.dump(data, f, indent=2)
        except OSError as e:
            logger.error('failed to save manifest: %s', e)

    def list_models(self):
        """Return list of installed models."""
        return list(self.models.values())

    def get_model(self, model_id):
        """Get info about a specific model."""
        return self.models.get(model_id)

    def has_model_for(self, capability):
        """Check if any installed model supports a capability.

        Capabilities: 'llm', 'asr', 'tts', 'embed'
        """
        for model in self.models.values():
            if capability in model.get('capabilities', []):
                return True
        return False

    def get_best_model(self, capability):
        """Get the best installed model for a capability.

        Returns the model with the highest priority for the capability,
        or None if no model supports it.
        """
        candidates = []
        for model in self.models.values():
            if capability in model.get('capabilities', []):
                candidates.append(model)

        if not candidates:
            return None

        # Sort by priority (higher = better), then by size (smaller = faster)
        candidates.sort(
            key=lambda m: (m.get('priority', 0), -m.get('size_mb', 0)),
            reverse=True)
        return candidates[0]

    def register_model(self, model_id, info):
        """Register a model in the inventory.

        Args:
            model_id: unique identifier, e.g. "whisper-tiny", "phi-2"
            info: dict with keys:
                - name: display name
                - capabilities: list of 'llm', 'asr', 'tts', 'embed'
                - size_mb: model size in MB
                - path: path to model files relative to models_dir
                - priority: routing priority (higher = preferred)
                - backend: inference backend, e.g. "llama.cpp", "whisper.cpp"
        """
        info['model_id'] = model_id
        info['installed_at'] = time.time()
        self.models[model_id] = info
        self._save_manifest()
        logger.info('registered model: %s', model_id)

    def unregister_model(self, model_id):
        """Remove a model from the inventory."""
        if model_id in self.models:
            del self.models[model_id]
            self._save_manifest()
            logger.info('unregistered model: %s', model_id)
            return True
        return False

    def get_storage_usage(self):
        """Calculate total storage used by models."""
        total_mb = 0
        for model in self.models.values():
            total_mb += model.get('size_mb', 0)
        return total_mb


class ModelManagerService(dbus.service.Object):
    """D-Bus service for model management."""

    IFACE = 'org.agentos.ModelManagerd'

    def __init__(self, bus):
        self._start_time = time.monotonic()
        self._bus = bus
        self._bus_name = dbus.service.BusName(self.IFACE, bus)
        super().__init__(self._bus_name, '/org/agentos/ModelManagerd')
        self._store = ModelStore()

        # Auto-register models from model.json files on disk
        self._auto_register_models()

        logger.info('registered on D-Bus (%d models)',
                     len(self._store.models))

    def _auto_register_models(self):
        """Scan model directories for model.json and auto-register.

        Looks for /var/lib/agentos/models/*/model.json files installed
        by model recipes (whisper-model, piper-voice, llama-model, etc.)
        and registers any that aren't already in the manifest.

        Also prunes stale manifest entries whose model.json no longer
        exists on disk (e.g., model directory was removed/renamed).
        """
        models_dir = self._store.models_dir
        if not os.path.isdir(models_dir):
            return

        # Phase 1: Discover models on disk
        disk_model_ids = set()
        registered = 0
        for entry in os.listdir(models_dir):
            model_dir = os.path.join(models_dir, entry)
            if not os.path.isdir(model_dir):
                continue

            model_json = os.path.join(model_dir, 'model.json')
            if not os.path.exists(model_json):
                continue

            try:
                with open(model_json, 'r') as f:
                    info = json.load(f)

                model_id = info.get('name', entry)
                disk_model_ids.add(model_id)

                # Skip if already registered
                if model_id in self._store.models:
                    continue

                self._store.register_model(model_id, info)
                registered += 1
                logger.info('auto-registered model: %s', model_id)
            except Exception as e:
                logger.warning('cannot load %s: %s', model_json, e)

        if registered > 0:
            logger.info('auto-registered %d new models', registered)

        # Phase 2: Prune stale entries not found on disk
        stale_ids = [mid for mid in self._store.models
                     if mid not in disk_model_ids]
        for mid in stale_ids:
            self._store.unregister_model(mid)
            logger.info('pruned stale model: %s (no longer on disk)', mid)

    def _emit_audit(self, event_type, data):
        """Log an audit event to the auditor."""
        try:
            proxy = self._bus.get_object('org.agentos.Auditor',
                                         '/org/agentos/Auditor')
            iface = dbus.Interface(proxy, 'org.agentos.Auditor')
            event = dict(data)
            event['event'] = event_type
            event['source'] = 'model-managerd'
            iface.LogEvent(json.dumps(event))
        except Exception:
            pass

    @dbus.service.method(IFACE, in_signature='', out_signature='sst')
    def Health(self):
        """Return service health status."""
        uptime = int(time.monotonic() - self._start_time)
        details = '%d models installed, %d MB used' % (
            len(self._store.models), self._store.get_storage_usage())
        return ('healthy', details, uptime)

    @dbus.service.method(IFACE, in_signature='', out_signature='s')
    def ListModels(self):
        """List all installed models.

        Returns JSON array of model info objects.
        """
        return json.dumps(self._store.list_models())

    @dbus.service.method(IFACE, in_signature='s', out_signature='s')
    def GetModel(self, model_id):
        """Get info about a specific model.

        Returns JSON model info or null if not found.
        """
        model = self._store.get_model(str(model_id))
        return json.dumps(model)

    @dbus.service.method(IFACE, in_signature='s', out_signature='b')
    def HasCapability(self, capability):
        """Check if any installed model supports a capability.

        Args:
            capability: 'llm', 'asr', 'tts', or 'embed'

        Returns True if at least one model supports it.
        """
        return self._store.has_model_for(str(capability))

    @dbus.service.method(IFACE, in_signature='s', out_signature='s')
    def GetBestModel(self, capability):
        """Get the best installed model for a capability.

        Returns JSON model info or null.
        """
        model = self._store.get_best_model(str(capability))
        return json.dumps(model)

    @dbus.service.method(IFACE, in_signature='ss', out_signature='b')
    def RegisterModel(self, model_id, info_json):
        """Register a model in the inventory.

        Args:
            model_id: unique identifier
            info_json: JSON with model metadata

        Returns True on success.
        """
        try:
            info = json.loads(str(info_json))
        except (json.JSONDecodeError, TypeError):
            return False

        self._store.register_model(str(model_id), info)
        self._emit_audit('model.installed', {
            'model_id': str(model_id),
            'size_mb': info.get('size_mb', 0),
            'capabilities': info.get('capabilities', []),
        })
        return True

    @dbus.service.method(IFACE, in_signature='s', out_signature='b')
    def UnregisterModel(self, model_id):
        """Remove a model from the inventory.

        Returns True if the model was found and removed.
        """
        model_id = str(model_id)
        result = self._store.unregister_model(model_id)
        if result:
            self._emit_audit('model.removed', {
                'model_id': model_id,
            })
        return result

    @dbus.service.method(IFACE, in_signature='', out_signature='s')
    def GetStorageStats(self):
        """Return storage statistics as JSON.

        Returns: {models_count, total_mb, models_dir}
        """
        return json.dumps({
            'models_count': len(self._store.models),
            'total_mb': self._store.get_storage_usage(),
            'models_dir': self._store.models_dir,
        })


def main():
    dbus.mainloop.glib.DBusGMainLoop(set_as_default=True)
    bus = dbus.SystemBus()
    logger.info('starting')
    service = ModelManagerService(bus)
    loop = GLib.MainLoop()
    logger.info('running')
    loop.run()


if __name__ == '__main__':
    main()
