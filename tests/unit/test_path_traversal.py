"""Unit tests for FsBrokerd path traversal protection.

Tests the _resolve_scoped_path static method that prevents directory
traversal attacks. This is a security-critical boundary — any regression
here could expose the host filesystem.
"""

import os
import pytest


@pytest.fixture
def resolve(fs_brokerd_mod, tmp_path, monkeypatch):
    """Bind _resolve_scoped_path with a temp BASE_SCOPE_ROOT."""
    monkeypatch.setattr(fs_brokerd_mod, 'BASE_SCOPE_ROOT', str(tmp_path))
    return fs_brokerd_mod.FsBrokerd._resolve_scoped_path


@pytest.fixture
def scope_root(tmp_path):
    """Create and return the base scope root path."""
    return str(tmp_path)


class TestPathResolution:
    """Test normal path resolution within scope."""

    def test_simple_file(self, resolve, scope_root):
        path, root = resolve('file.txt', 'default')
        assert path is not None
        assert path.startswith(scope_root)
        assert path.endswith('default/file.txt')

    def test_nested_path(self, resolve, scope_root):
        path, root = resolve('sub/dir/file.txt', 'myapp')
        assert path is not None
        assert 'myapp/sub/dir/file.txt' in path

    def test_root_path(self, resolve, scope_root):
        """Path '/' resolves to scope root."""
        path, root = resolve('/', 'default')
        assert path is not None
        assert path == root

    def test_empty_path(self, resolve, scope_root):
        """Empty path resolves to scope root."""
        path, root = resolve('', 'default')
        assert path is not None

    def test_scope_creates_namespace(self, resolve, scope_root):
        """Different scopes resolve to different directories."""
        path1, _ = resolve('file.txt', 'app1')
        path2, _ = resolve('file.txt', 'app2')
        assert path1 != path2
        assert 'app1' in path1
        assert 'app2' in path2


class TestTraversalPrevention:
    """Test that path traversal attacks are blocked."""

    def test_dotdot_escape(self, resolve):
        """../../etc/passwd must be blocked."""
        path, _ = resolve('../../etc/passwd', 'default')
        assert path is None

    def test_dotdot_in_middle(self, resolve):
        """sub/../../../etc/shadow must be blocked."""
        path, _ = resolve('sub/../../../etc/shadow', 'default')
        assert path is None

    def test_absolute_path_escape(self, resolve):
        """Leading / is stripped, so /etc/passwd stays in scope."""
        path, root = resolve('/etc/passwd', 'default')
        # Should resolve to {scope_root}/default/etc/passwd, which is in scope
        if path is not None:
            assert path.startswith(root)

    def test_scope_traversal(self, resolve):
        """Malicious scope name with .. is sanitized."""
        path, root = resolve('file.txt', '../../../etc')
        # Safe_scope normalization should prevent escape
        if path is not None:
            assert not path.startswith('/etc')

    def test_dotdot_scope_and_path(self, resolve):
        """Both scope and path try to escape."""
        path, _ = resolve('../../etc/passwd', '../../root')
        assert path is None or not path.startswith('/etc')

    def test_single_dot(self, resolve, scope_root):
        """./file.txt resolves normally (current dir)."""
        path, root = resolve('./file.txt', 'default')
        assert path is not None
        assert path.startswith(root)

    def test_encoded_dotdot(self, resolve):
        """Encoded traversal (..%2f) — normpath handles this."""
        path, root = resolve('..%2f..%2fetc%2fpasswd', 'default')
        # This doesn't decode URL encoding, so it stays as a literal filename
        if path is not None:
            assert path.startswith(root)


class TestSymlinkPrevention:
    """Test that symlinks can't escape the scope."""

    def test_symlink_to_root(self, resolve, tmp_path):
        """Symlink pointing outside scope is caught by realpath."""
        scope_dir = tmp_path / 'default'
        scope_dir.mkdir(parents=True)

        # Create symlink inside scope pointing to /etc
        link = scope_dir / 'escape'
        try:
            link.symlink_to('/etc')
        except OSError:
            pytest.skip('Cannot create symlinks')

        path, root = resolve('escape/passwd', 'default')
        # realpath resolves the symlink, which points outside scope
        assert path is None
