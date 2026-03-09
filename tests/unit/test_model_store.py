"""Unit tests for ModelStore — local model inventory management.

Tests model registration, capability queries, priority-based selection,
manifest persistence, and auto-registration from model.json files.
"""

import json
import os
import pytest


class TestModelStoreBasics:
    """Test ModelStore initialization and CRUD."""

    @pytest.fixture
    def store(self, model_managerd_mod, tmp_path):
        return model_managerd_mod.ModelStore(models_dir=str(tmp_path))

    def test_empty_store(self, store):
        assert store.list_models() == []
        assert store.get_storage_usage() == 0

    def test_register_model(self, store):
        info = {
            'name': 'test-model',
            'capabilities': ['llm'],
            'backend': 'llama.cpp',
            'model_path': '/var/lib/agentos/models/test/model.gguf',
            'priority': 5,
            'size_mb': 100,
        }
        store.register_model('test-model', info)
        assert len(store.list_models()) == 1
        assert store.get_model('test-model')['name'] == 'test-model'

    def test_unregister_model(self, store):
        store.register_model('rm-me', {'capabilities': ['llm']})
        assert store.unregister_model('rm-me') is True
        assert store.get_model('rm-me') is None

    def test_unregister_nonexistent(self, store):
        assert store.unregister_model('nope') is False

    def test_manifest_persistence(self, model_managerd_mod, tmp_path):
        """Models persist across ModelStore instances via manifest.json."""
        store1 = model_managerd_mod.ModelStore(models_dir=str(tmp_path))
        store1.register_model('persist-me', {
            'capabilities': ['asr'],
            'priority': 3,
        })

        # Create new store instance pointing at same dir
        store2 = model_managerd_mod.ModelStore(models_dir=str(tmp_path))
        assert store2.get_model('persist-me') is not None
        assert 'asr' in store2.get_model('persist-me')['capabilities']

    def test_storage_usage(self, store):
        store.register_model('m1', {'size_mb': 100, 'capabilities': []})
        store.register_model('m2', {'size_mb': 250, 'capabilities': []})
        assert store.get_storage_usage() == 350


class TestCapabilityQueries:
    """Test has_model_for and get_best_model."""

    @pytest.fixture
    def store(self, model_managerd_mod, tmp_path):
        store = model_managerd_mod.ModelStore(models_dir=str(tmp_path))
        store.register_model('whisper-tiny', {
            'name': 'whisper-tiny',
            'capabilities': ['asr'],
            'backend': 'whisper.cpp',
            'priority': 5,
            'size_mb': 75,
        })
        store.register_model('phi4-mini', {
            'name': 'phi4-mini',
            'capabilities': ['llm'],
            'backend': 'llama.cpp',
            'priority': 3,
            'size_mb': 2500,
        })
        store.register_model('piper-amy', {
            'name': 'piper-amy',
            'capabilities': ['tts'],
            'backend': 'piper',
            'priority': 5,
            'size_mb': 30,
        })
        return store

    def test_has_capability_true(self, store):
        assert store.has_model_for('llm') is True
        assert store.has_model_for('asr') is True
        assert store.has_model_for('tts') is True

    def test_has_capability_false(self, store):
        assert store.has_model_for('embed') is False
        assert store.has_model_for('nonexistent') is False

    def test_get_best_model(self, store):
        best = store.get_best_model('asr')
        assert best is not None
        assert best['name'] == 'whisper-tiny'

    def test_get_best_model_none(self, store):
        assert store.get_best_model('embed') is None

    def test_priority_ordering(self, model_managerd_mod, tmp_path):
        """Higher priority model is preferred."""
        store = model_managerd_mod.ModelStore(models_dir=str(tmp_path))
        store.register_model('low-pri', {
            'name': 'low',
            'capabilities': ['llm'],
            'priority': 1,
            'size_mb': 100,
        })
        store.register_model('high-pri', {
            'name': 'high',
            'capabilities': ['llm'],
            'priority': 10,
            'size_mb': 500,
        })

        best = store.get_best_model('llm')
        assert best['name'] == 'high'

    def test_size_tiebreaker(self, model_managerd_mod, tmp_path):
        """Same priority → smaller model preferred (faster)."""
        store = model_managerd_mod.ModelStore(models_dir=str(tmp_path))
        store.register_model('big', {
            'name': 'big',
            'capabilities': ['llm'],
            'priority': 5,
            'size_mb': 5000,
        })
        store.register_model('small', {
            'name': 'small',
            'capabilities': ['llm'],
            'priority': 5,
            'size_mb': 100,
        })

        best = store.get_best_model('llm')
        assert best['name'] == 'small'


class TestAutoRegistration:
    """Test auto-registration from model.json files on disk."""

    def test_auto_registers_from_model_json(self, model_managerd_mod, tmp_path):
        """Model directories with model.json are auto-discovered."""
        # Create model directory with model.json
        model_dir = tmp_path / 'test-model'
        model_dir.mkdir()
        model_json = {
            'name': 'test-model',
            'capabilities': ['llm'],
            'backend': 'llama.cpp',
            'model_path': str(model_dir / 'model.gguf'),
            'priority': 5,
        }
        (model_dir / 'model.json').write_text(json.dumps(model_json))

        # ModelStore auto-discovers via _auto_register (called by
        # ModelManagerService, not ModelStore directly). But we can
        # test the store's register + manifest cycle.
        store = model_managerd_mod.ModelStore(models_dir=str(tmp_path))

        # Simulate what ModelManagerService._auto_register_models does
        for entry in os.listdir(str(tmp_path)):
            entry_path = os.path.join(str(tmp_path), entry)
            if not os.path.isdir(entry_path):
                continue
            mj = os.path.join(entry_path, 'model.json')
            if os.path.exists(mj):
                with open(mj) as f:
                    info = json.load(f)
                model_id = info.get('name', entry)
                if model_id not in store.models:
                    store.register_model(model_id, info)

        assert store.has_model_for('llm')
        assert store.get_model('test-model') is not None
