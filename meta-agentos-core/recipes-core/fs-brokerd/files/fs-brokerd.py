#!/usr/bin/env python3
"""fs-brokerd -- Scoped filesystem access broker for AgentOS.

Provides D-Bus methods for reading, writing, listing, and stat-ing files
within a caller-specified scope directory.  All paths are validated to
prevent traversal outside the scope root.

v0.1 base scope root: /var/lib/agentos/data/
"""

import dbus
import dbus.service
import dbus.mainloop.glib
from gi.repository import GLib
import json
import os
import stat
import time
import logging

logging.basicConfig(level=logging.INFO, format='%(name)s: %(message)s')
logger = logging.getLogger('fs-brokerd')

BASE_SCOPE_ROOT = '/var/lib/agentos/data'


class FsBrokerd(dbus.service.Object):
    IFACE = 'org.agentos.FsBrokerd'

    def __init__(self, bus):
        self._start_time = time.monotonic()
        bus_name = dbus.service.BusName(self.IFACE, bus)
        super().__init__(bus_name, '/org/agentos/FsBrokerd')
        self._ensure_base_scope()
        logger.info('registered on D-Bus')

    # ------------------------------------------------------------------
    # helpers
    # ------------------------------------------------------------------

    @staticmethod
    def _ensure_base_scope():
        """Create the base scope root if it does not exist."""
        os.makedirs(BASE_SCOPE_ROOT, mode=0o755, exist_ok=True)

    @staticmethod
    def _resolve_scoped_path(path, scope):
        """Return the resolved absolute path, or None if it escapes scope.

        *scope* is joined under BASE_SCOPE_ROOT so callers cannot escape
        the data directory even with a crafted scope value.
        """
        # Build the allowed root from the base + caller-supplied scope.
        # Normalise scope to prevent traversal in the scope name itself.
        safe_scope = os.path.normpath('/' + scope).lstrip('/')
        scope_root = os.path.join(BASE_SCOPE_ROOT, safe_scope)
        scope_root = os.path.realpath(scope_root)

        # Resolve the requested path inside the scope root.
        requested = os.path.normpath(os.path.join(scope_root, path.lstrip('/')))
        requested = os.path.realpath(requested)

        # Ensure the resolved path is still within scope.
        if not (requested == scope_root or requested.startswith(scope_root + '/')):
            return None, scope_root

        return requested, scope_root

    # ------------------------------------------------------------------
    # D-Bus methods
    # ------------------------------------------------------------------

    @dbus.service.method(IFACE, in_signature='', out_signature='sst')
    def Health(self):
        uptime = int(time.monotonic() - self._start_time)
        return ('healthy', 'fs-brokerd running', uptime)

    @dbus.service.method(IFACE, in_signature='ss', out_signature='bs')
    def ReadFile(self, path, scope):
        """Read a file within the allowed scope.

        Returns (success, content_or_error).
        """
        resolved, scope_root = self._resolve_scoped_path(str(path), str(scope))
        if resolved is None:
            logger.warning('path traversal blocked: %s (scope %s)', path, scope)
            return (False, 'path escapes scope')

        try:
            os.makedirs(scope_root, mode=0o755, exist_ok=True)
            with open(resolved, 'r') as fh:
                content = fh.read()
            logger.info('ReadFile OK: %s', resolved)
            return (True, content)
        except FileNotFoundError:
            return (False, 'file not found')
        except PermissionError:
            return (False, 'permission denied')
        except IsADirectoryError:
            return (False, 'path is a directory')
        except Exception as exc:
            logger.exception('ReadFile error')
            return (False, str(exc))

    @dbus.service.method(IFACE, in_signature='sss', out_signature='bs')
    def WriteFile(self, path, content, scope):
        """Write a file within the allowed scope.

        Creates parent directories as needed.
        Returns (success, error_string).  error_string is empty on success.
        """
        resolved, scope_root = self._resolve_scoped_path(str(path), str(scope))
        if resolved is None:
            logger.warning('path traversal blocked: %s (scope %s)', path, scope)
            return (False, 'path escapes scope')

        try:
            os.makedirs(scope_root, mode=0o755, exist_ok=True)
            parent = os.path.dirname(resolved)
            os.makedirs(parent, mode=0o755, exist_ok=True)
            with open(resolved, 'w') as fh:
                fh.write(str(content))
            logger.info('WriteFile OK: %s (%d bytes)', resolved, len(str(content)))
            return (True, '')
        except PermissionError:
            return (False, 'permission denied')
        except IsADirectoryError:
            return (False, 'path is a directory')
        except Exception as exc:
            logger.exception('WriteFile error')
            return (False, str(exc))

    @dbus.service.method(IFACE, in_signature='ss', out_signature='bs')
    def ListDir(self, path, scope):
        """List directory contents within the allowed scope.

        Returns (success, json_listing_or_error).
        The JSON listing is an array of objects:
            {"name": str, "type": "file"|"dir"|"other"}
        """
        resolved, scope_root = self._resolve_scoped_path(str(path), str(scope))
        if resolved is None:
            logger.warning('path traversal blocked: %s (scope %s)', path, scope)
            return (False, 'path escapes scope')

        try:
            os.makedirs(scope_root, mode=0o755, exist_ok=True)
            entries = []
            for entry in sorted(os.listdir(resolved)):
                full = os.path.join(resolved, entry)
                if os.path.isfile(full):
                    kind = 'file'
                elif os.path.isdir(full):
                    kind = 'dir'
                else:
                    kind = 'other'
                entries.append({'name': entry, 'type': kind})
            logger.info('ListDir OK: %s (%d entries)', resolved, len(entries))
            return (True, json.dumps(entries))
        except FileNotFoundError:
            return (False, 'directory not found')
        except NotADirectoryError:
            return (False, 'path is not a directory')
        except PermissionError:
            return (False, 'permission denied')
        except Exception as exc:
            logger.exception('ListDir error')
            return (False, str(exc))

    @dbus.service.method(IFACE, in_signature='ss', out_signature='bs')
    def Stat(self, path, scope):
        """Stat a file within the allowed scope.

        Returns (success, json_stat_or_error).
        The JSON object contains: size, mode, uid, gid, atime, mtime, ctime,
        type ("file"|"dir"|"symlink"|"other").
        """
        resolved, scope_root = self._resolve_scoped_path(str(path), str(scope))
        if resolved is None:
            logger.warning('path traversal blocked: %s (scope %s)', path, scope)
            return (False, 'path escapes scope')

        try:
            os.makedirs(scope_root, mode=0o755, exist_ok=True)
            st = os.stat(resolved)
            if stat.S_ISREG(st.st_mode):
                kind = 'file'
            elif stat.S_ISDIR(st.st_mode):
                kind = 'dir'
            elif stat.S_ISLNK(st.st_mode):
                kind = 'symlink'
            else:
                kind = 'other'
            info = {
                'size': st.st_size,
                'mode': oct(st.st_mode),
                'uid': st.st_uid,
                'gid': st.st_gid,
                'atime': st.st_atime,
                'mtime': st.st_mtime,
                'ctime': st.st_ctime,
                'type': kind,
            }
            logger.info('Stat OK: %s', resolved)
            return (True, json.dumps(info))
        except FileNotFoundError:
            return (False, 'file not found')
        except PermissionError:
            return (False, 'permission denied')
        except Exception as exc:
            logger.exception('Stat error')
            return (False, str(exc))


def main():
    dbus.mainloop.glib.DBusGMainLoop(set_as_default=True)
    bus = dbus.SystemBus()
    logger.info('starting')
    service = FsBrokerd(bus)
    loop = GLib.MainLoop()
    logger.info('running')
    loop.run()


if __name__ == '__main__':
    main()
