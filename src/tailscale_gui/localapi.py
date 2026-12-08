"""Read tailscaled's state over its local API (the unix socket the tailscale CLI uses).

Standard library only, no GTK: requests are blocking and meant to run in worker
threads. `BusWatcher` streams tailscaled's IPN notifications so the app updates
when something changes instead of polling.

Changes (connect, exit node, preferences, login, sending files) still go through the
`tailscale` command, which validates them and has a stable interface.
"""
from __future__ import annotations

import http.client
import json
import os
import socket
import threading

SOCKET_PATHS = (
    "/run/tailscale/tailscaled.sock",
    "/var/run/tailscale/tailscaled.sock",
    "/var/snap/tailscale/common/socket/tailscaled.sock",
)
HOST = "local-tailscaled.sock"

# ipn.NotifyWatchOpt bits
NOTIFY_INITIAL_STATE = 1 << 1
NOTIFY_NO_PRIVATE_KEYS = 1 << 4
WATCH_MASKS = (NOTIFY_INITIAL_STATE | NOTIFY_NO_PRIVATE_KEYS, NOTIFY_INITIAL_STATE)


class LocalAPIError(Exception):
    """tailscaled answered with an HTTP error (e.g. 403 when not permitted)."""

    def __init__(self, status, message):
        super().__init__(message)
        self.status = status


def socket_path():
    override = os.environ.get("TAILSCALE_SOCKET")
    if override:
        return override
    return next((p for p in SOCKET_PATHS if os.path.exists(p)), SOCKET_PATHS[0])


class _UnixConnection(http.client.HTTPConnection):
    def __init__(self, path, timeout):
        super().__init__(HOST, timeout=timeout)
        self._path = path
        # http.client forgets .sock once a response owns the connection; keep our own
        # reference so BusWatcher.stop() can always interrupt a blocked read.
        self.raw_sock = None

    def connect(self):
        sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        sock.settimeout(self.timeout)
        try:
            sock.connect(self._path)
        except OSError:
            sock.close()
            raise
        self.sock = self.raw_sock = sock


class LocalAPI:
    def __init__(self, path=None):
        self._path = path

    @property
    def path(self):
        return self._path or socket_path()

    def available(self):
        return os.path.exists(self.path)

    def request(self, method, path, timeout=10.0):
        """Return the response body; raises OSError or LocalAPIError."""
        conn = _UnixConnection(self.path, timeout)
        try:
            conn.request(method, path)
            resp = conn.getresponse()
            body = resp.read()
        except http.client.HTTPException as e:
            raise OSError(f"bad response from tailscaled: {e}") from e
        finally:
            conn.close()
        if resp.status >= 400:
            text = body.decode("utf-8", "replace").strip()
            raise LocalAPIError(resp.status, text or resp.reason)
        return body

    def get_json(self, path, timeout=10.0):
        body = self.request("GET", path, timeout)
        try:
            return json.loads(body or b"null")
        except ValueError as e:
            raise OSError(f"bad JSON from tailscaled at {path}") from e

    def status(self):
        return self.get_json("/localapi/v0/status")

    def prefs(self):
        return self.get_json("/localapi/v0/prefs")

    def profiles(self):
        """(all login profiles, the current one)."""
        return (self.get_json("/localapi/v0/profiles/") or [],
                self.get_json("/localapi/v0/profiles/current") or {})

    def waiting_files(self):
        """Names of Taildrop files waiting in tailscaled's inbox."""
        files = self.get_json("/localapi/v0/files/") or []
        return [f.get("Name", "") for f in files if isinstance(f, dict) and f.get("Name")]


def summarize(notify):
    """The parts of an ipn.Notify message the app cares about."""
    return {
        "state": notify.get("State"),
        "files_waiting": notify.get("FilesWaiting") is not None,
        "browse_url": notify.get("BrowseToURL") or "",
        "error": notify.get("ErrMessage") or "",
        "login_finished": notify.get("LoginFinished") is not None,
    }


class BusWatcher:
    """Streams /localapi/v0/watch-ipn-bus on a background thread.

    on_notify(summary) is called for every message and on_connected(bool) when the
    stream opens or drops. Both run on the watcher thread: hand them to the UI
    thread yourself. Reconnects every `retry` seconds (tailscaled restarts, etc.).
    """

    def __init__(self, api, on_notify, on_connected, retry=5.0):
        self.api = api
        self.on_notify = on_notify
        self.on_connected = on_connected
        self.retry = retry
        self.connected = False
        self._stop = threading.Event()
        self._conn = None
        self._lock = threading.Lock()
        self._thread = threading.Thread(target=self._run, name="ipn-bus", daemon=True)

    def start(self):
        self._thread.start()

    def stop(self):
        self._stop.set()
        with self._lock:
            conn = self._conn
        if conn is not None and conn.raw_sock is not None:
            try:
                conn.raw_sock.shutdown(socket.SHUT_RDWR)
            except OSError:
                pass

    def join(self, timeout=None):
        self._thread.join(timeout)

    def _set_connected(self, value):
        if value != self.connected:
            self.connected = value
            self.on_connected(value)

    def _run(self):
        mask_index = 0
        while not self._stop.is_set():
            wait = self.retry
            retry_now = False
            conn = _UnixConnection(self.api.path, None)
            with self._lock:
                self._conn = conn
            try:
                conn.request("GET", f"/localapi/v0/watch-ipn-bus?mask={WATCH_MASKS[mask_index]}")
                resp = conn.getresponse()
                if resp.status == 400 and mask_index + 1 < len(WATCH_MASKS):
                    mask_index += 1          # tailscaled rejected a mask bit; try fewer
                    retry_now = True
                elif resp.status != 200:
                    wait = max(self.retry, 60.0)
                else:
                    self._set_connected(True)
                    self._read(resp)
            except (OSError, http.client.HTTPException):
                pass
            finally:
                with self._lock:
                    self._conn = None
                conn.close()
            if retry_now:
                continue
            self._set_connected(False)
            self._stop.wait(wait)

    def _read(self, resp):
        while not self._stop.is_set():
            line = resp.readline()
            if not line:
                return
            line = line.strip()
            if not line:
                continue
            try:
                notify = json.loads(line)
            except ValueError:
                continue
            if isinstance(notify, dict):
                self.on_notify(summarize(notify))
