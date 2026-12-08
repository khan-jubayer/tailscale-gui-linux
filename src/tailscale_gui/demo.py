"""Made-up tailnet used by `TAILSCALE_GUI_DEMO=1` (screenshots, trying the UI without Tailscale).

Nothing is sent to tailscaled in demo mode.
"""
import json
from datetime import datetime, timedelta, timezone


def _ts(delta):
    return (datetime.now(timezone.utc) + delta).strftime("%Y-%m-%dT%H:%M:%SZ")


def _peer(pid, name, os_name, ip, online=True, user=1, **extra):
    peer = {"ID": pid, "HostName": name, "DNSName": f"{name}.tail0000.ts.net.", "OS": os_name,
            "UserID": user, "TailscaleIPs": [ip, f"fd7a:115c:a1e0::{pid}"], "Online": online,
            "TaildropTarget": 1 if online and user == 1 else 5,
            "LastSeen": "0001-01-01T00:00:00Z" if online else _ts(-timedelta(hours=3))}
    peer.update(extra)
    return peer


def status_json():
    return json.dumps({
        "Version": "1.106.4-demo",
        "BackendState": "Running",
        "CurrentTailnet": {"Name": "example.com"},
        "Health": [],
        "Self": dict(_peer("1", "laptop", "linux", "100.101.12.7"),
                     KeyExpiry=_ts(timedelta(days=152))),
        "Peer": {
            "a": _peer("2", "office-pc", "windows", "100.88.41.20", ExitNodeOption=True),
            "b": _peer("3", "home-nas", "linux", "100.70.3.115", ExitNodeOption=True,
                       ExitNode=True),
            "c": _peer("4", "pixel-8", "android", "100.92.150.9", online=False),
            "d": _peer("5", "macbook", "macOS", "100.120.7.31"),
            "e": _peer("6", "build-server", "linux", "100.99.0.12", user=2,
                       Tags=["tag:server"]),
            "f": _peer("7", "se-sto-wg-001", "linux", "100.64.10.1", user=3,
                       ExitNodeOption=True,
                       Location={"Country": "Sweden", "City": "Stockholm"}),
        },
        "User": {"1": {"LoginName": "alex@example.com"}, "2": {"LoginName": "tagged-devices"}},
    })


def prefs_json(username):
    return json.dumps({
        "ControlURL": "https://controlplane.tailscale.com", "CorpDNS": True, "RouteAll": True,
        "ShieldsUp": False, "RunSSH": False, "ExitNodeAllowLANAccess": True,
        "AdvertiseRoutes": None, "OperatorUser": username, "LoggedOut": False,
    })


def profiles_json():
    return json.dumps([
        {"id": "a1b2", "nickname": "alex@example.com", "tailnet": "example.com",
         "account": "alex@example.com", "selected": True},
        {"id": "c3d4", "nickname": "", "tailnet": "work.example", "account": "alex@work.example",
         "selected": False},
    ])
