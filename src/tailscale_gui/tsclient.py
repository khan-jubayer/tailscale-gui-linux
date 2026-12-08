"""Turn tailscaled's JSON (local API or CLI output) into small Python objects.

Nothing in this module touches GTK or runs processes, so it can be unit-tested
on any machine. `parse()` is the entry point.
"""
from __future__ import annotations

import json
import re
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone

# Snapshot.state values
NOT_INSTALLED = "not-installed"
NO_SERVICE = "no-service"
NEEDS_LOGIN = "needs-login"
NEEDS_APPROVAL = "needs-approval"
STOPPED = "stopped"
STARTING = "starting"
RUNNING = "running"

CONNECTED_STATES = (RUNNING, STOPPED, STARTING)

DENIED_RE = re.compile(
    r"access denied|permission denied|requires root|use 'sudo|--operator", re.I)
URL_RE = re.compile(r"https://\S+")
NOT_FLAGS_RE = re.compile(r"requires mentioning all non-default flags", re.I)
# `tailscale file get --verbose` prints "wrote <name> as <path>"
RECEIVED_RE = re.compile(r"^wrote (?P<name>.+?) as (?P<path>/.+)$")

TAILSCALE_CONTROL_HOSTS = ("controlplane.tailscale.com", "login.tailscale.com")
ADMIN_URL = "https://login.tailscale.com/admin/machines"
INSTALL_URL = "https://tailscale.com/download/linux"

# (prefs key, `tailscale set` flag, inverted, title, subtitle)
# "inverted" means the switch is ON when the pref is False.
PREFERENCES = [
    ("CorpDNS", "--accept-dns", False, "Use Tailscale DNS",
     "MagicDNS names and DNS settings from the admin console"),
    ("RouteAll", "--accept-routes", False, "Use Tailscale subnets",
     "Reach subnets shared by other devices"),
    ("ShieldsUp", "--shields-up", True, "Allow incoming connections",
     "Let other devices on your tailnet connect to this computer"),
    ("RunSSH", "--ssh", False, "Run Tailscale SSH server",
     "Allow SSH into this computer over Tailscale"),
]
ALLOW_LAN = ("ExitNodeAllowLANAccess", "--exit-node-allow-lan-access", False,
             "Allow local network access",
             "Keep reaching printers and devices on your local network")
RUN_EXIT = ("_AdvertiseExitNode", "--advertise-exit-node", False,
            "Run as exit node",
            "Let other devices send internet traffic through this computer")


def parse_time(text):
    """Parse the RFC 3339 timestamps Go writes (nanoseconds, 'Z'). None if unset."""
    if not text or not isinstance(text, str):
        return None
    m = re.match(r"^(\d{4})-(\d\d)-(\d\d)T(\d\d):(\d\d):(\d\d)(?:\.\d+)?(Z|[+-]\d\d:\d\d)$",
                 text)
    if not m:
        return None
    year, month, day, hour, minute, second = (int(x) for x in m.groups()[:6])
    if year < 2000:            # Go's zero time "0001-01-01T00:00:00Z"
        return None
    tz = m.group(7)
    when = datetime(year, month, day, hour, minute, second, tzinfo=timezone.utc)
    if tz != "Z":
        sign = 1 if tz[0] == "+" else -1
        when -= timedelta(minutes=sign * (int(tz[1:3]) * 60 + int(tz[4:6])))
    return when


def ago(when, now=None):
    """'5 min ago', '3 h ago', '12 days ago' or '' for unknown."""
    if when is None:
        return ""
    now = now or datetime.now(timezone.utc)
    minutes = int((now - when).total_seconds() // 60)
    if minutes < 60:
        return f"{max(minutes, 1)} min ago"
    if minutes < 48 * 60:
        return f"{minutes // 60} h ago"
    return f"{minutes // (24 * 60)} days ago"


def until(when, now=None):
    """'in 3 days', 'in 5 h', 'expired' or '' for unknown."""
    if when is None:
        return ""
    now = now or datetime.now(timezone.utc)
    minutes = int((when - now).total_seconds() // 60)
    if minutes <= 0:
        return "expired"
    if minutes < 60:
        return f"in {minutes} min"
    if minutes < 48 * 60:
        return f"in {minutes // 60} h"
    return f"in {minutes // (24 * 60)} days"


def first_line(text):
    return next((line.strip() for line in (text or "").splitlines() if line.strip()), "")


def is_denied(text):
    return bool(DENIED_RE.search(text or ""))


def find_url(text):
    m = URL_RE.search(text or "")
    return m.group(0).rstrip(".,)") if m else ""


@dataclass
class Device:
    id: str = ""
    name: str = ""
    dns_name: str = ""
    host_name: str = ""
    ips: list = field(default_factory=list)
    os: str = ""
    online: bool = False
    last_seen: datetime | None = None
    exit_option: bool = False
    is_exit: bool = False
    taildrop: bool = False
    mine: bool = True
    owner: str = ""
    country: str = ""
    city: str = ""
    key_expiry: datetime | None = None

    @property
    def ipv4(self):
        return next((ip for ip in self.ips if "." in ip), self.ips[0] if self.ips else "")

    @property
    def ipv6(self):
        return next((ip for ip in self.ips if ":" in ip), "")

    @property
    def location(self):
        return ", ".join(x for x in (self.city, self.country) if x)

    @property
    def exit_label(self):
        label = f"{self.location} ({self.name})" if self.country else self.name
        return label if self.online else f"{label} (offline)"

    @classmethod
    def from_status(cls, peer, my_user_id=None, users=None):
        dns = (peer.get("DNSName") or "").rstrip(".")
        location = peer.get("Location") or {}
        user_id = peer.get("UserID")
        owner = ((users or {}).get(str(user_id)) or {}).get("LoginName", "")
        tagged = bool(peer.get("Tags"))
        return cls(
            id=str(peer.get("ID") or ""),
            name=dns.split(".")[0] or peer.get("HostName") or "?",
            dns_name=dns,
            host_name=peer.get("HostName") or "",
            ips=list(peer.get("TailscaleIPs") or []),
            os=peer.get("OS") or "",
            online=bool(peer.get("Online")),
            last_seen=parse_time(peer.get("LastSeen")),
            exit_option=bool(peer.get("ExitNodeOption")),
            is_exit=bool(peer.get("ExitNode")),
            # ipnstate.TaildropTargetStatus: 1 == available
            taildrop=peer.get("TaildropTarget") == 1,
            mine=(not tagged) and (my_user_id is None or user_id == my_user_id),
            owner="tagged device" if tagged else owner,
            country=location.get("Country") or "",
            city=location.get("City") or "",
            key_expiry=parse_time(peer.get("KeyExpiry")),
        )


@dataclass
class Profile:
    id: str
    name: str
    tailnet: str = ""
    selected: bool = False

    @property
    def label(self):
        # "me@example.com" on tailnet "example.com" needs no extra text
        if self.tailnet and self.tailnet != self.name and \
                not self.name.endswith("@" + self.tailnet):
            return f"{self.name} ({self.tailnet})"
        return self.name


@dataclass
class Snapshot:
    state: str = NO_SERVICE
    message: str = ""
    backend: str = ""
    auth_url: str = ""
    user: str = ""
    tailnet: str = ""
    me: Device | None = None
    peers: list = field(default_factory=list)
    prefs: dict = field(default_factory=dict)
    profiles: list = field(default_factory=list)
    health: list = field(default_factory=list)
    version: str = ""
    username: str = ""

    # ----- derived values -----

    @property
    def running(self):
        return self.state == RUNNING

    @property
    def has_tailnet(self):
        return self.state in CONNECTED_STATES

    @property
    def exit_nodes(self):
        """Exit nodes: your own first (by name), then location-based ones by place."""
        nodes = [p for p in self.peers if p.exit_option or p.is_exit]
        return sorted(nodes, key=lambda p: (bool(p.country), p.country.lower(),
                                            p.city.lower(), p.name.lower()))

    @property
    def current_exit(self):
        return next((p for p in self.peers if p.is_exit), None)

    @property
    def advertising_exit(self):
        routes = self.prefs.get("AdvertiseRoutes") or []
        return "0.0.0.0/0" in routes or "::/0" in routes

    @property
    def taildrop_targets(self):
        return sorted((p for p in self.peers if p.taildrop), key=lambda p: p.name.lower())

    @property
    def my_devices(self):
        return [p for p in self.sorted_peers if p.mine]

    @property
    def other_devices(self):
        return [p for p in self.sorted_peers if not p.mine]

    @property
    def sorted_peers(self):
        """Devices to list: online first. Location-based exit nodes (Mullvad) are
        left out; they only appear in the exit node list."""
        return sorted((p for p in self.peers if not p.country),
                      key=lambda p: (not p.online, p.name.lower()))

    @property
    def needs_operator(self):
        """True when we can tell the current user can't change settings without root."""
        if not self.prefs or not self.username or self.username == "root":
            return False
        return self.prefs.get("OperatorUser", "") != self.username

    @property
    def uses_tailscale_control(self):
        url = self.prefs.get("ControlURL") or ""
        return not url or any(host in url for host in TAILSCALE_CONTROL_HOSTS)

    def pref(self, key):
        """Current on/off state of a PREFERENCES / ALLOW_LAN / RUN_EXIT entry key."""
        if key == RUN_EXIT[0]:
            return self.advertising_exit
        return bool(self.prefs.get(key))

    def switch_state(self, entry):
        key, _flag, inverted = entry[:3]
        value = self.pref(key)
        return not value if inverted else value

    @property
    def title(self):
        return STATE_TITLES.get(self.state, self.backend or self.state)


STATE_TITLES = {
    NOT_INSTALLED: "Tailscale isn't installed",
    NO_SERVICE: "Tailscale service isn't running",
    NEEDS_LOGIN: "Not signed in",
    NEEDS_APPROVAL: "Waiting for approval",
    STOPPED: "Disconnected",
    STARTING: "Connecting…",
    RUNNING: "Connected",
}


def set_args(entry, switch_on):
    """`tailscale set` arguments for turning a preference switch on/off."""
    _key, flag, inverted = entry[:3]
    value = (not switch_on) if inverted else switch_on
    return ["set", f"{flag}={'true' if value else 'false'}"]


def _loads(text, default):
    """Decode JSON text; already-decoded values (from the local API) pass through."""
    if isinstance(text, (dict, list)):
        value = text
    else:
        try:
            value = json.loads(text) if text else default
        except ValueError:
            return default
    return value if isinstance(value, type(default)) else default


def profiles_from_api(profiles, current):
    """Convert local API LoginProfiles to the `tailscale switch --list --json` shape."""
    current_id = (current or {}).get("ID")
    result = []
    for prof in profiles or []:
        if not isinstance(prof, dict) or not prof.get("ID"):
            continue
        network = prof.get("NetworkProfile") or {}
        user = prof.get("UserProfile") or {}
        result.append({
            "id": prof["ID"],
            "nickname": prof.get("Name") or "",
            "tailnet": network.get("DisplayName") or network.get("DomainName") or "",
            "account": user.get("LoginName") or "",
            "selected": prof["ID"] == current_id,
        })
    return result


def parse_profiles(text):
    profiles = []
    for item in _loads(text, []):
        if not isinstance(item, dict) or not item.get("id"):
            continue
        profiles.append(Profile(
            id=str(item["id"]),
            name=item.get("nickname") or item.get("account") or item["id"],
            tailnet=item.get("tailnet") or "",
            selected=bool(item.get("selected")),
        ))
    return profiles


def parse(status_text, prefs_text="", profiles_text="", username="", error=""):
    """Build a Snapshot from the status, prefs and profile list.

    Each argument may be JSON text or the already-decoded value.
    """
    status = _loads(status_text, {})
    if not status or "BackendState" not in status:
        return Snapshot(state=NO_SERVICE, username=username,
                        message=first_line(error) or "The tailscaled service is stopped.")

    prefs = _loads(prefs_text, {})
    backend = status.get("BackendState") or ""
    if backend == "NeedsLogin" or prefs.get("LoggedOut"):
        state = NEEDS_LOGIN
    elif backend == "NeedsMachineAuth":
        state = NEEDS_APPROVAL
    elif backend == "Running":
        state = RUNNING
    elif backend == "Stopped":
        state = STOPPED
    else:                      # "Starting", or "NoState" while tailscaled boots
        state = STARTING

    users = status.get("User") or {}
    self_status = status.get("Self") or {}
    my_user_id = self_status.get("UserID")
    me = Device.from_status(self_status, my_user_id, users) if self_status else None
    peers = [Device.from_status(p, my_user_id, users)
             for p in (status.get("Peer") or {}).values()]
    login = (users.get(str(my_user_id)) or {}).get("LoginName", "")
    return Snapshot(
        state=state,
        backend=backend,
        auth_url=status.get("AuthURL") or "",
        user=login,
        tailnet=(status.get("CurrentTailnet") or {}).get("Name", ""),
        me=me,
        peers=peers,
        prefs=prefs,
        profiles=parse_profiles(profiles_text),
        health=[h for h in (status.get("Health") or []) if isinstance(h, str)],
        version=(status.get("Version") or "").split("-")[0],
        username=username,
    )
