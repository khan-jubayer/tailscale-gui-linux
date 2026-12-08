"""Tests for the local API client against a fake tailscaled on a unix socket."""
import json
import os
import queue
import shutil
import socketserver
import sys
import tempfile
import threading
import time
import unittest
from http.server import BaseHTTPRequestHandler

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "src"))

from tailscale_gui import localapi  # noqa: E402

STATUS = {"BackendState": "Running", "Self": {"ID": "n1"}, "Peer": {}}
PROFILE = {"ID": "e795", "Name": "me@example.com",
           "NetworkProfile": {"DomainName": "example.com"},
           "UserProfile": {"LoginName": "me@example.com"}}


class FakeTailscaled(BaseHTTPRequestHandler):
    # settings shared by the test (set per test case)
    routes = {}
    bus_messages = []
    rejected_masks = set()
    seen = []
    hold = None          # threading.Event: keep the bus stream open until it's set

    def log_message(self, *args):
        pass

    def address_string(self):
        return "unix"

    def do_GET(self):
        FakeTailscaled.seen.append((self.path, self.headers.get("Host")))
        if self.path.startswith("/localapi/v0/watch-ipn-bus"):
            mask = int(self.path.split("mask=")[1])
            if mask in self.rejected_masks:
                return self._reply(400, b"the NotifyRateLimit IPN bus subscription bit is no "
                                        b"longer supported\n")
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.end_headers()
            for message in self.bus_messages:
                self.wfile.write(json.dumps(message).encode() + b"\n")
                self.wfile.flush()
            if self.hold is not None:
                self.hold.wait(5)
            return
        if self.path not in self.routes:
            return self._reply(404, b"404 page not found\n")
        code, body = self.routes[self.path]
        self._reply(code, body if isinstance(body, bytes) else json.dumps(body).encode())

    def _reply(self, code, body):
        self.send_response(code)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)


class Server(socketserver.ThreadingMixIn, socketserver.UnixStreamServer):
    daemon_threads = True


class LocalAPITests(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.mkdtemp(prefix="tsgui-")
        self.sock = os.path.join(self.dir, "tailscaled.sock")
        FakeTailscaled.routes = {
            "/localapi/v0/status": (200, STATUS),
            "/localapi/v0/prefs": (200, {"CorpDNS": True}),
            "/localapi/v0/profiles/": (200, [PROFILE]),
            "/localapi/v0/profiles/current": (200, PROFILE),
            "/localapi/v0/files/": (200, b"null\n"),
        }
        FakeTailscaled.bus_messages = []
        FakeTailscaled.rejected_masks = set()
        FakeTailscaled.seen = []
        FakeTailscaled.hold = None
        self.server = Server(self.sock, FakeTailscaled)
        threading.Thread(target=self.server.serve_forever, daemon=True).start()
        self.api = localapi.LocalAPI(self.sock)

    def tearDown(self):
        self.server.shutdown()
        self.server.server_close()
        shutil.rmtree(self.dir, ignore_errors=True)

    def test_reads(self):
        self.assertEqual(self.api.status(), STATUS)
        self.assertEqual(self.api.prefs(), {"CorpDNS": True})
        self.assertEqual(self.api.profiles(), ([PROFILE], PROFILE))
        self.assertEqual(self.api.waiting_files(), [])          # tailscaled sends "null"
        self.assertIn(("/localapi/v0/status", localapi.HOST), FakeTailscaled.seen)

    def test_waiting_files(self):
        FakeTailscaled.routes["/localapi/v0/files/"] = (
            200, [{"Name": "photo.jpg", "Size": 10}, {"Name": "notes.txt", "Size": 3}])
        self.assertEqual(self.api.waiting_files(), ["photo.jpg", "notes.txt"])

    def test_errors(self):
        FakeTailscaled.routes["/localapi/v0/files/"] = (403, b"file access denied\n")
        with self.assertRaises(localapi.LocalAPIError) as ctx:
            self.api.waiting_files()
        self.assertEqual(ctx.exception.status, 403)
        self.assertEqual(str(ctx.exception), "file access denied")
        FakeTailscaled.routes["/localapi/v0/prefs"] = (200, b"{not json")
        with self.assertRaises(OSError):
            self.api.prefs()

    def test_missing_socket(self):
        api = localapi.LocalAPI(os.path.join(self.dir, "nope.sock"))
        self.assertFalse(api.available())
        with self.assertRaises(FileNotFoundError):
            api.status()

    def test_summarize(self):
        self.assertEqual(localapi.summarize({"State": 6, "FilesWaiting": {}}),
                         {"state": 6, "files_waiting": True, "browse_url": "",
                          "error": "", "login_finished": False})
        self.assertFalse(localapi.summarize({"FilesWaiting": None})["files_waiting"])

    def _watch(self, retry=0.2):
        events = queue.Queue()
        watcher = localapi.BusWatcher(
            self.api, on_notify=lambda s: events.put(("notify", s)),
            on_connected=lambda up: events.put(("connected", up)), retry=retry)
        watcher.start()
        self.addCleanup(watcher.stop)
        self.watcher = watcher
        return events

    def _next(self, events):
        return events.get(timeout=3)

    def test_bus_watcher_streams_and_reconnects(self):
        FakeTailscaled.bus_messages = [{"State": 6}, {"FilesWaiting": {}}, "junk", {"Health": {}}]
        events = self._watch()
        self.assertEqual(self._next(events), ("connected", True))
        self.assertEqual(self._next(events)[1]["state"], 6)
        self.assertTrue(self._next(events)[1]["files_waiting"])
        self.assertEqual(self._next(events)[0], "notify")          # "junk" was skipped
        self.assertEqual(self._next(events), ("connected", False))  # server closed stream
        self.assertEqual(self._next(events), ("connected", True))   # ...and it reconnected

    def test_bus_watcher_drops_rejected_mask_bits(self):
        FakeTailscaled.rejected_masks = {localapi.WATCH_MASKS[0]}
        FakeTailscaled.bus_messages = [{"State": 4}]
        events = self._watch()
        self.assertEqual(self._next(events), ("connected", True))
        self.assertEqual(self._next(events)[1]["state"], 4)
        paths = [p for p, _ in FakeTailscaled.seen if "watch-ipn-bus" in p]
        self.assertEqual(paths[:2], [f"/localapi/v0/watch-ipn-bus?mask={m}"
                                     for m in localapi.WATCH_MASKS])

    def test_bus_watcher_stop_unblocks_an_open_stream(self):
        FakeTailscaled.hold = threading.Event()
        self.addCleanup(FakeTailscaled.hold.set)
        FakeTailscaled.bus_messages = [{"State": 6}]
        events = self._watch(retry=30)
        self.assertEqual(self._next(events), ("connected", True))
        self.assertEqual(self._next(events)[0], "notify")
        start = time.monotonic()
        self.watcher.stop()                   # the stream is still open: must not hang
        self.watcher.join(2)
        self.assertFalse(self.watcher._thread.is_alive())
        self.assertLess(time.monotonic() - start, 2)
        self.assertEqual(self._next(events), ("connected", False))

if __name__ == "__main__":
    unittest.main()
