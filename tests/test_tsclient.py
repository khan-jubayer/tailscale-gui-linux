import json
import os
import sys
import unittest
from datetime import datetime, timezone

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "src"))

from tailscale_gui import menus  # noqa: E402
from tailscale_gui import tsclient as ts  # noqa: E402

STATUS = {
    "Version": "1.106.4-t88274021a-g0d21e28df",
    "BackendState": "Running",
    "AuthURL": "",
    "CurrentTailnet": {"Name": "example.com", "MagicDNSSuffix": "tail1234.ts.net"},
    "Health": [],
    "Self": {
        "ID": "n1", "HostName": "laptop", "DNSName": "laptop.tail1234.ts.net.",
        "OS": "linux", "UserID": 1, "TailscaleIPs": ["100.64.0.1", "fd7a:115c:a1e0::1"],
        "Online": True, "KeyExpiry": "2027-05-11T17:26:40Z",
    },
    "Peer": {
        "k2": {"ID": "n2", "HostName": "DESKTOP-ABC", "DNSName": "office-pc.tail1234.ts.net.",
               "OS": "windows", "UserID": 1, "TailscaleIPs": ["100.64.0.2"],
               "Online": True, "ExitNodeOption": True, "ExitNode": True, "TaildropTarget": 1,
               "LastSeen": "0001-01-01T00:00:00Z"},
        "k3": {"ID": "n3", "HostName": "phone", "DNSName": "phone.tail1234.ts.net.",
               "OS": "android", "UserID": 1, "TailscaleIPs": ["100.64.0.3"],
               "Online": False, "TaildropTarget": 5,
               "LastSeen": "2026-12-08T20:13:11.123456789Z"},
        "k4": {"ID": "n4", "HostName": "server", "DNSName": "server.tail1234.ts.net.",
               "OS": "linux", "UserID": 2, "Tags": ["tag:server"],
               "TailscaleIPs": ["100.64.0.4"], "Online": True},
        "k5": {"ID": "n5", "HostName": "de-ber-wg-001", "DNSName": "de-ber-wg-001.mullvad.ts.net.",
               "OS": "linux", "UserID": 3, "TailscaleIPs": ["100.64.0.5"], "Online": True,
               "ExitNodeOption": True,
               "Location": {"Country": "Germany", "CountryCode": "DE", "City": "Berlin"}},
    },
    "User": {"1": {"LoginName": "me@example.com"}, "2": {"LoginName": "tagged-devices"}},
}
PREFS = {
    "ControlURL": "https://controlplane.tailscale.com", "CorpDNS": True, "RouteAll": False,
    "ShieldsUp": False, "RunSSH": False, "ExitNodeAllowLANAccess": True,
    "AdvertiseRoutes": ["0.0.0.0/0", "::/0"], "OperatorUser": "alice", "LoggedOut": False,
}
PROFILES = [
    {"id": "e795", "nickname": "me@example.com", "tailnet": "example.com",
     "account": "me@example.com", "selected": True},
    {"id": "a001", "nickname": "", "tailnet": "work.example", "account": "me@work.example",
     "selected": False},
]


def snapshot(status=None, prefs=None, profiles=None, username="alice"):
    return ts.parse(json.dumps(STATUS if status is None else status),
                    json.dumps(PREFS if prefs is None else prefs),
                    json.dumps(PROFILES if profiles is None else profiles), username)


class TimeTests(unittest.TestCase):
    def test_parse_time_variants(self):
        self.assertIsNone(ts.parse_time("0001-01-01T00:00:00Z"))
        self.assertIsNone(ts.parse_time(""))
        self.assertIsNone(ts.parse_time("garbage"))
        self.assertEqual(ts.parse_time("2026-12-08T20:13:11.123456789Z"),
                         datetime(2026, 12, 8, 20, 13, 11, tzinfo=timezone.utc))
        self.assertEqual(ts.parse_time("2026-12-08T22:13:11+02:00"),
                         datetime(2026, 12, 8, 20, 13, 11, tzinfo=timezone.utc))

    def test_relative(self):
        now = datetime(2026, 12, 9, tzinfo=timezone.utc)
        self.assertEqual(ts.ago(datetime(2026, 12, 8, 23, 30, tzinfo=timezone.utc), now),
                         "30 min ago")
        self.assertEqual(ts.ago(datetime(2026, 12, 1, tzinfo=timezone.utc), now), "8 days ago")
        self.assertEqual(ts.until(datetime(2026, 12, 19, tzinfo=timezone.utc), now),
                         "in 10 days")
        self.assertEqual(ts.until(datetime(2026, 12, 1, tzinfo=timezone.utc), now), "expired")
        self.assertEqual(ts.ago(None), "")


class ParseTests(unittest.TestCase):
    def test_running_snapshot(self):
        snap = snapshot()
        self.assertEqual(snap.state, ts.RUNNING)
        self.assertEqual(snap.version, "1.106.4")
        self.assertEqual(snap.user, "me@example.com")
        self.assertEqual(snap.tailnet, "example.com")
        self.assertEqual(snap.me.name, "laptop")
        self.assertEqual(snap.me.ipv4, "100.64.0.1")
        self.assertEqual(snap.me.ipv6, "fd7a:115c:a1e0::1")
        self.assertEqual(len(snap.peers), 4)

    def test_device_details(self):
        snap = snapshot()
        office = next(p for p in snap.peers if p.id == "n2")
        self.assertEqual(office.name, "office-pc")          # DNS name wins over HostName
        self.assertTrue(office.taildrop and office.is_exit and office.mine)
        self.assertIsNone(office.last_seen)
        server = next(p for p in snap.peers if p.id == "n4")
        self.assertFalse(server.mine)
        self.assertEqual(server.owner, "tagged device")
        self.assertEqual([p.name for p in snap.my_devices], ["office-pc", "phone"])
        self.assertEqual([p.name for p in snap.taildrop_targets], ["office-pc"])
        self.assertNotIn("de-ber-wg-001", [p.name for p in snap.sorted_peers])

    def test_exit_nodes(self):
        snap = snapshot()
        self.assertEqual([p.name for p in snap.exit_nodes], ["office-pc", "de-ber-wg-001"])
        self.assertEqual(snap.current_exit.name, "office-pc")
        self.assertEqual(snap.exit_nodes[1].exit_label, "Berlin, Germany (de-ber-wg-001)")
        self.assertTrue(snap.advertising_exit)

    def test_preferences(self):
        snap = snapshot()
        shields = ts.PREFERENCES[2]
        self.assertTrue(snap.switch_state(shields))          # ShieldsUp False -> allow on
        self.assertEqual(ts.set_args(shields, False), ["set", "--shields-up=true"])
        self.assertEqual(ts.set_args(ts.PREFERENCES[0], True), ["set", "--accept-dns=true"])
        self.assertTrue(snap.switch_state(ts.RUN_EXIT))
        self.assertTrue(snap.switch_state(ts.ALLOW_LAN))

    def test_operator(self):
        self.assertFalse(snapshot().needs_operator)
        self.assertTrue(snapshot(username="bob").needs_operator)
        self.assertFalse(snapshot(prefs={}, username="bob").needs_operator)  # unknown
        self.assertFalse(snapshot(username="root").needs_operator)

    def test_profiles(self):
        snap = snapshot()
        self.assertEqual([p.id for p in snap.profiles], ["e795", "a001"])
        self.assertEqual(snap.profiles[0].label, "me@example.com")
        self.assertEqual(snap.profiles[1].label, "me@work.example")
        self.assertEqual(ts.Profile("x", "me@gmail.com", "acme.org").label,
                         "me@gmail.com (acme.org)")
        self.assertEqual(ts.parse_profiles("not json"), [])

    def test_states(self):
        self.assertEqual(ts.parse("", error="failed to connect to local tailscaled\nx").state,
                         ts.NO_SERVICE)
        self.assertEqual(ts.parse("", error="failed to connect").message, "failed to connect")
        for backend, state in [("NeedsLogin", ts.NEEDS_LOGIN), ("Stopped", ts.STOPPED),
                               ("NeedsMachineAuth", ts.NEEDS_APPROVAL),
                               ("Starting", ts.STARTING)]:
            self.assertEqual(snapshot(dict(STATUS, BackendState=backend)).state, state)
        self.assertEqual(snapshot(prefs=dict(PREFS, LoggedOut=True)).state, ts.NEEDS_LOGIN)

    def test_accepts_decoded_json(self):
        snap = ts.parse(STATUS, PREFS, PROFILES, "alice")
        self.assertEqual(snap.state, ts.RUNNING)
        self.assertEqual(len(snap.profiles), 2)
        self.assertEqual(ts.parse(None, error="dial unix: no such file").state, ts.NO_SERVICE)

    def test_profiles_from_api(self):
        api = [
            {"ID": "e795", "Name": "me@example.com",
             "NetworkProfile": {"DomainName": "example.com", "DisplayName": "example.com"},
             "UserProfile": {"LoginName": "me@example.com"}},
            {"ID": "a001", "Name": "",
             "NetworkProfile": {"DomainName": "work.example"},
             "UserProfile": {"LoginName": "me@work.example"}},
            {"ID": "", "Name": "half-made"},
        ]
        converted = ts.profiles_from_api(api, {"ID": "a001"})
        self.assertEqual(converted, [
            {"id": "e795", "nickname": "me@example.com", "tailnet": "example.com",
             "account": "me@example.com", "selected": False},
            {"id": "a001", "nickname": "", "tailnet": "work.example",
             "account": "me@work.example", "selected": True},
        ])
        profiles = ts.parse_profiles(converted)
        self.assertEqual([p.label for p in profiles], ["me@example.com", "me@work.example"])
        self.assertTrue(profiles[1].selected)
        self.assertEqual(ts.profiles_from_api(None, None), [])

    def test_admin_console_only_for_tailscale_control(self):
        self.assertTrue(snapshot().uses_tailscale_control)
        headscale = dict(PREFS, ControlURL="https://hs.example.org")
        self.assertFalse(snapshot(prefs=headscale).uses_tailscale_control)

    def test_text_helpers(self):
        self.assertTrue(ts.is_denied("Access denied: prefs write access denied"))
        self.assertTrue(ts.is_denied("use 'sudo tailscale set --operator=$USER'"))
        self.assertFalse(ts.is_denied("some other error"))
        self.assertEqual(ts.find_url("To authenticate, visit:\n\n\thttps://login.tailscale.com/a/abc\n"),
                         "https://login.tailscale.com/a/abc")
        m = ts.RECEIVED_RE.match("wrote photo.jpg as /home/a/Downloads/photo (1).jpg")
        self.assertEqual(m.group("path"), "/home/a/Downloads/photo (1).jpg")
        self.assertEqual(ts.first_line("\n  hello \nworld"), "hello")


class MenuTests(unittest.TestCase):
    def root(self, snap, **kw):
        return menus.MenuItem(children=menus.tray_menu(snap, **kw))

    def test_running_menu_shape(self):
        root = self.root(snapshot())
        labels = [i.label for i in root.children if not i.separator]
        self.assertEqual(labels[:3], ["Connected", "Disconnect", "me@example.com"])
        self.assertIn("This device: laptop (100.64.0.1)", labels)
        self.assertEqual(root.find("This device: laptop (100.64.0.1)").action,
                         ("copy", "100.64.0.1"))
        self.assertEqual(labels[-3:], ["Open Tailscale GUI", "About", "Quit"])

    def test_exit_node_menu(self):
        exits = self.root(snapshot()).find("Exit nodes")
        none, office = exits.children[0], exits.children[1]
        self.assertEqual((none.label, none.checked), ("None", False))
        self.assertEqual((office.label, office.checked, office.action),
                         ("office-pc", True, ("exit-node", "100.64.0.2")))
        germany = exits.find("Germany")
        self.assertEqual(germany.children[0].label, "Berlin")
        self.assertTrue(exits.find("Run as exit node").checked)

    def test_devices_split_into_mine_and_others(self):
        devices = self.root(snapshot()).find("Network devices")
        self.assertEqual([c.label for c in devices.children], ["My devices", "Other devices"])
        phone = devices.find("phone  100.64.0.3  (offline)")
        self.assertEqual(phone.action, ("copy", "100.64.0.3"))

    def test_accounts_and_preferences(self):
        root = self.root(snapshot(), autostart=True, receive_files=False)
        account = root.find("me@example.com")
        self.assertEqual([c.checked for c in account.children[:2]], [True, False])
        self.assertEqual(account.children[1].action, ("switch-account", "a001"))
        self.assertTrue(root.find("Launch at login").checked)
        self.assertFalse(root.find("Receive files into Downloads").checked)
        self.assertFalse(root.find("Use Tailscale subnets").checked)

    def test_disconnected_and_logged_out(self):
        stopped = self.root(snapshot(dict(STATUS, BackendState="Stopped")))
        self.assertEqual(stopped.find("Connect").action, ("connect", True))
        logged_out = self.root(snapshot(dict(STATUS, BackendState="NeedsLogin")))
        self.assertEqual(logged_out.find("Log in…").action, ("login",))
        no_service = self.root(ts.parse(""))
        self.assertEqual(no_service.find("Start Tailscale service").action, ("start-service",))

    def test_permission_item_when_not_operator(self):
        root = self.root(snapshot(username="bob"))
        self.assertEqual(root.find("Allow this app to change settings…").action, ("fix-perms",))
        self.assertIsNone(self.root(snapshot()).find("Allow this app to change settings…"))


if __name__ == "__main__":
    unittest.main()
