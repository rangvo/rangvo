"""Phase 95 – "Check the remote": why a phone on the same Wi-Fi can't reach the app, said plainly, with the fix.
Phase 95.1 (2.55.1) – **no PowerShell**: the owner's antivirus (Quick Heal, "Behaviour Detection") stopped
Windows PowerShell when Rangvo started it with an encoded command. Everything here now reads Windows' own records
the way Windows' own tools do, and the fixes are Windows' own screens or one `netsh` line that Windows asks about
first:

1. the remote is switched on;
2. the network and Windows' category of it (Private / Public / Domain) – from Windows' network list in the
   registry (`NetworkList\\Signatures` → the profile whose router (default gateway) has the MAC address this PC
   sees now; `NetworkList\\Profiles` → its name and category). A Public network that is your home is made Private
   in **Windows' own settings** (opened for you), or trusted in this app only (Settings field `lan_trusted`, by the
   network's name – a café's Wi-Fi stays Public);
3. the app is listening on its port (a connection to itself);
4. **Windows Firewall** – its rules as Windows keeps them (`FirewallPolicy\\FirewallRules`): an inbound *Block*
   rule for this program (Windows makes one when its first question is answered with Cancel) is changed in
   **Windows' own list of allowed apps** (opened for you); with no rule, one Allow rule for the remote's port only
   ("Rangvo phone remote", Private networks) is added by `netsh` – Windows asks first (UAC);
5. the address the phone must open – the PC's own address towards the router (a virtual adapter – VirtualBox,
   Hyper-V, WSL, a VPN – has no route to the home router, so it is never offered).

Reading needs no administrator rights and starts no program; nothing here is sent anywhere."""
from __future__ import annotations

import ipaddress
import os
import socket
import struct
import sys

IS_WIN = sys.platform == "win32"
RULE = "Rangvo phone remote"
NETLIST = r"SOFTWARE\Microsoft\Windows NT\CurrentVersion\NetworkList"
FW_RULES = r"SYSTEM\CurrentControlSet\Services\SharedAccess\Parameters\FirewallPolicy\FirewallRules"
CATEGORY = {0: "Public", 1: "Private", 2: "DomainAuthenticated"}
VIRTUAL = ("vethernet", "virtualbox", "vmware", "hyper-v", "wsl", "loopback", "tailscale", "zerotier", "vpn",
           "tap-", "tun", "wireguard", "docker", "bluetooth", "npcap")


# ------------------------------------------------------------------ the registry (tests replace these two)
def _reg_keys(path: str) -> list[str]:
    """Names of the sub-keys of HKEY_LOCAL_MACHINE\\path ([] when it can't be read)."""
    if not IS_WIN:
        return []
    import winreg
    out = []
    try:
        with winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE, path, 0, winreg.KEY_READ | winreg.KEY_WOW64_64KEY) as k:
            i = 0
            while True:
                try:
                    out.append(winreg.EnumKey(k, i))
                except OSError:
                    break
                i += 1
    except OSError:
        return []
    return out


def _reg_values(path: str) -> dict | None:
    """The values of HKEY_LOCAL_MACHINE\\path ({name: data}); None when it can't be read."""
    if not IS_WIN:
        return None
    import winreg
    out = {}
    try:
        with winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE, path, 0, winreg.KEY_READ | winreg.KEY_WOW64_64KEY) as k:
            i = 0
            while True:
                try:
                    name, data, _t = winreg.EnumValue(k, i)
                except OSError:
                    break
                out[name] = data
                i += 1
    except OSError:
        return None
    return out


# ------------------------------------------------------------------ the router (Windows' IP helper, no program)
def gateways() -> list[str]:
    """The default gateways (home routers) of this PC, best route first (Windows' route table)."""
    if not IS_WIN:
        return []
    import ctypes
    try:
        f = ctypes.windll.iphlpapi.GetIpForwardTable
        f.argtypes = [ctypes.c_void_p, ctypes.POINTER(ctypes.c_ulong), ctypes.c_int]
        f.restype = ctypes.c_ulong
    except (AttributeError, OSError):
        return []
    size = ctypes.c_ulong(0)
    f(None, ctypes.byref(size), True)                              # (122: the size it needs)
    if not size.value or size.value > 4 * 1024 * 1024:
        return []
    buf = ctypes.create_string_buffer(size.value)
    if f(buf, ctypes.byref(size), True) != 0:
        return []
    return _default_routes(buf.raw)


def _default_routes(raw: bytes) -> list[str]:
    """MIB_IPFORWARDTABLE → the next hops of the routes to 0.0.0.0/0, lowest metric first."""
    if len(raw) < 4:
        return []
    n = struct.unpack_from("<I", raw, 0)[0]
    rows = []
    for i in range(min(n, (len(raw) - 4) // 56)):
        dest, mask, _pol, hop, _if, _typ, _proto, _age, _as, metric = struct.unpack_from("<10I", raw, 4 + 56 * i)
        if dest == 0 and mask == 0 and hop:
            rows.append((metric, socket.inet_ntoa(struct.pack("<I", hop))))
    seen, out = set(), []
    for _m, ip in sorted(rows):
        if ip not in seen:
            seen.add(ip)
            out.append(ip)
    return out


def mac_of(ip: str) -> str:
    """The MAC address of a device on the local network ("aa-bb-cc-dd-ee-ff"; "" when unknown) – Windows' ARP."""
    if not IS_WIN:
        return ""
    import ctypes
    try:
        dest = struct.unpack("<I", socket.inet_aton(ip))[0]
        mac = (ctypes.c_ubyte * 8)()
        n = ctypes.c_ulong(8)
        f = ctypes.windll.iphlpapi.SendARP
        f.argtypes = [ctypes.c_ulong, ctypes.c_ulong, ctypes.c_void_p, ctypes.POINTER(ctypes.c_ulong)]
        f.restype = ctypes.c_ulong
        if f(dest, 0, ctypes.byref(mac), ctypes.byref(n)) != 0:
            return ""
        return "-".join(f"{b:02x}" for b in bytes(mac)[:min(n.value, 6)])
    except (OSError, AttributeError, ValueError):
        return ""


def _mac_text(data) -> str:
    if isinstance(data, (bytes, bytearray)) and len(data) >= 6:
        return "-".join(f"{b:02x}" for b in bytes(data)[:6])
    return str(data or "").lower().replace(":", "-")


def _when(data) -> tuple:
    """DateLastConnected (a SYSTEMTIME) → a tuple that sorts by time."""
    if isinstance(data, (bytes, bytearray)) and len(data) >= 16:
        y, mo, _dow, d, h, mi, s, _ms = struct.unpack("<8H", bytes(data)[:16])
        return (y, mo, d, h, mi, s)
    return ()


# ------------------------------------------------------------------ what Windows says
def profiles(macs: list[str] | None = None) -> list[dict]:
    """The connected networks: [{"name", "category" (Public / Private / DomainAuthenticated), "alias"}].
    Matched by the router's MAC address (Windows' own network list); when no router answers, the network Windows
    connected to last."""
    if not IS_WIN:
        return []
    if macs is None:
        macs = [m for m in (mac_of(g) for g in gateways()) if m]
    want = {m.lower() for m in macs}
    by_guid = {}
    for kind in ("Unmanaged", "Managed"):
        base = f"{NETLIST}\\Signatures\\{kind}"
        for k in _reg_keys(base):
            v = _reg_values(f"{base}\\{k}") or {}
            g = str(v.get("ProfileGuid") or "")
            if g and _mac_text(v.get("DefaultGatewayMac")) in want:
                by_guid[g.upper()] = g
    found = []
    every = []
    for g in _reg_keys(f"{NETLIST}\\Profiles"):
        v = _reg_values(f"{NETLIST}\\Profiles\\{g}") or {}
        p = {"name": str(v.get("ProfileName") or v.get("Description") or "Network"),
             "category": CATEGORY.get(v.get("Category"), str(v.get("Category", ""))), "alias": "",
             "_when": _when(v.get("DateLastConnected"))}
        every.append(p)
        if g.upper() in by_guid:
            found.append(p)
    if not found and every:
        found = [max(every, key=lambda p: p["_when"])]
    return [{k: p[k] for k in ("name", "category", "alias")} for p in found]


def addresses(gws: list[str] | None = None) -> list[dict]:
    """This PC's own IPv4 address towards each home router: [{"ip", "alias", "virtual", "gateway"}]. (No packet is
    sent – a UDP socket only asks Windows which address it would use.)"""
    got = []
    for gw in (gateways() if gws is None else gws):
        try:
            with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as s:
                s.connect((gw, 9))
                ip = s.getsockname()[0]
        except OSError:
            continue
        try:
            a = ipaddress.ip_address(ip)
        except ValueError:
            continue
        if a.is_loopback or a.is_link_local or a.is_unspecified:
            continue
        got.append({"ip": ip, "alias": "", "virtual": False, "gateway": gw})
    return got


def is_virtual(alias: str) -> bool:
    a = alias.lower()
    return any(v in a for v in VIRTUAL)


def best_address(addrs: list[dict], profs: list[dict], fallback: str = "") -> str:
    """The address a phone on the same Wi-Fi should open: the connected network's own adapter first, then any
    real (not virtual) private address, then `fallback`."""
    connected = {str(p.get("alias") or "").lower() for p in profs} - {""}
    for a in addrs:
        if a["alias"].lower() in connected and not a["virtual"] and ipaddress.ip_address(a["ip"]).is_private:
            return a["ip"]
    for a in addrs:
        if not a["virtual"] and ipaddress.ip_address(a["ip"]).is_private:
            return a["ip"]
    return fallback


def program() -> str:
    """The program Windows Firewall sees: the installed .exe, or python(w).exe when run from the source."""
    return os.path.abspath(sys.executable)


def _rule(text: str) -> dict:
    """"v2.31|Action=Block|Active=TRUE|Dir=In|App=…|Name=…|" → {"action": "block", …} (LPort may repeat)."""
    out: dict = {}
    for part in str(text).split("|"):
        key, eq, val = part.partition("=")
        if not eq:
            continue
        key = key.strip().lower()
        if key in out and key == "lport":
            out[key] += "," + val
        else:
            out[key] = val
    return out


def firewall_state(port: int, prog: str | None = None) -> dict:
    """{"allow": our Allow rule exists for this port, "blocks": names of inbound Block rules for this program,
    "known": the rules could be read}."""
    prog = os.path.normcase(os.path.abspath(prog or program()))
    vals = _reg_values(FW_RULES)
    if vals is None:
        return {"allow": False, "blocks": [], "known": False}
    allow, blocks = False, []
    for text in vals.values():
        r = _rule(text)
        if r.get("dir", "").lower() != "in" or r.get("active", "").upper() != "TRUE":
            continue
        act = r.get("action", "").lower()
        if act == "allow" and r.get("name") == RULE and str(int(port)) in r.get("lport", "").split(","):
            allow = True
        app = r.get("app", "")
        if act == "block" and app and os.path.normcase(os.path.abspath(os.path.expandvars(app))) == prog:
            blocks.append(r.get("name") or os.path.basename(app))
    return {"allow": allow, "blocks": blocks, "known": True}


def listening(port: int, host: str = "127.0.0.1", timeout: float = 2.0) -> bool:
    try:
        with socket.create_connection((host, int(port)), timeout=timeout):
            return True
    except OSError:
        return False


# ------------------------------------------------------------------ fixes – Windows' own screens, or Windows asks
def _start(target: str, args: list[str] | None = None) -> bool:
    if not IS_WIN:
        return False
    try:
        if args is None:
            os.startfile(target)                                    # noqa: S606 – a Windows settings address
        else:
            import subprocess
            subprocess.Popen([target, *args])                       # noqa: S603 – Windows' own control panel
        return True
    except OSError:
        return False


def open_network_settings() -> bool:
    """Windows' own Settings → Network: the connected network → Properties → Private (Windows 10 and 11)."""
    return _start("ms-settings:network-status")


def open_firewall_apps() -> bool:
    """Windows' own list "Allow an app through Windows Firewall" (where a Block rule is undone with a tick)."""
    root = os.environ.get("SystemRoot", r"C:\Windows")
    return _start(os.path.join(root, "System32", "control.exe"),
                  ["/name", "Microsoft.WindowsFirewall", "/page", "pageConfigureApps"])


def netsh_allow_args(port: int, public_too: bool, prog: str) -> str:
    prof = "private,public" if public_too else "private"
    return (f'advfirewall firewall add rule name="{RULE}" dir=in action=allow protocol=TCP localport={int(port)} '
            f'profile={prof} program="{prog}" enable=yes')


def allow_firewall(port: int, public_too: bool = False, prog: str | None = None, wait: float = 30.0) -> bool:
    """One Allow rule for the remote's port only (this program, Private networks; Public too only when a network
    was trusted in the app), added by Windows' own `netsh` – Windows asks first (UAC). True once the rule is there."""
    if not IS_WIN:
        return False
    import ctypes
    import time
    prog = prog or program()
    if '"' in prog:
        return False
    root = os.environ.get("SystemRoot", r"C:\Windows")
    try:
        f = ctypes.windll.shell32.ShellExecuteW
        f.argtypes = [ctypes.c_void_p, ctypes.c_wchar_p, ctypes.c_wchar_p, ctypes.c_wchar_p, ctypes.c_wchar_p,
                      ctypes.c_int]
        f.restype = ctypes.c_void_p
        r = f(None, "runas", os.path.join(root, "System32", "netsh.exe"), netsh_allow_args(port, public_too, prog),
              None, 0) or 0
    except (OSError, AttributeError):
        return False
    if r <= 32:                                                   # (5: the permission was refused)
        return False
    end = time.monotonic() + wait
    while time.monotonic() < end:
        if firewall_state(port, prog)["allow"]:
            return True
        time.sleep(0.5)
    return False


# ------------------------------------------------------------------ the whole check
def diagnose(settings, running: bool) -> list[dict]:
    """[{"ok": True/False/None (None = can't tell), "text", "fix": "" | "private" | "firewall" | "restart" |
    "switch_on"}] – what a person needs to read, in order."""
    port = int(getattr(settings, "remote_port", 47124))
    out: list[dict] = []
    if not getattr(settings, "remote_enabled", False):
        out.append({"ok": False, "text": "The phone remote is switched off.", "fix": "switch_on"})
        return out
    out.append({"ok": True, "text": "The phone remote is switched on.", "fix": ""})
    gws = gateways() if IS_WIN else []
    profs = profiles([m for m in (mac_of(g) for g in gws) if m]) if IS_WIN else []
    trusted = set(getattr(settings, "lan_trusted", []) or [])
    public = [p for p in profs if str(p.get("category", "")).lower() == "public"]
    blocked = [p for p in public if p.get("name") not in trusted and not getattr(settings, "lan_allow_public", False)]
    if not profs and IS_WIN:
        out.append({"ok": None, "text": "Windows didn't say which network this is.", "fix": ""})
    elif blocked:
        names = ", ".join(f"“{p.get('name')}”" for p in blocked)
        out.append({"ok": False, "fix": "private", "net": blocked[0].get("name", ""),
                    "text": f"Windows calls this network {names} <b>Public</b>, so the remote stays off on it. If it "
                            "is your home Wi-Fi, make it your home network."})
    elif profs:
        names = ", ".join(f"“{p.get('name')}” ({_cat(p)})" for p in profs)
        out.append({"ok": True, "text": f"Network: {names}.", "fix": ""})
    up = running and listening(port)
    out.append({"ok": up, "fix": "" if up else "restart",
                "text": f"The app is answering on port {port}." if up else
                        f"The app is not answering on port {port} yet."})
    if IS_WIN:
        fw = firewall_state(port)
        if not fw["known"]:
            out.append({"ok": None, "text": "Windows Firewall's rules couldn't be read.", "fix": "firewall"})
        elif fw["blocks"]:
            out.append({"ok": False, "fix": "firewall", "blocks": True,
                        "text": "Windows Firewall <b>blocks</b> this app (a rule Windows made when its question was "
                                "answered with Cancel)."})
        elif not fw["allow"]:
            out.append({"ok": None, "fix": "firewall",
                        "text": "Windows Firewall has no rule for the remote's port yet – if the phone still can't "
                                "connect, allow it."})
        else:
            out.append({"ok": True, "text": "Windows Firewall lets the phone in (this port only).", "fix": ""})
    ip = best_address(addresses(gws), profs) if IS_WIN else ""
    if ip:
        out.append({"ok": True, "fix": "", "ip": ip,
                    "text": f"On the phone open <b>http://{ip}:{port}/</b> – the phone on the same Wi-Fi as this "
                            "PC (not a guest network, mobile data off)."})
    return out


def public_networks() -> list[str]:
    """Names of the connected networks Windows calls "Public" ([] when none, or when it can't be told)."""
    return [p["name"] or "network" for p in profiles() if str(p.get("category", "")).lower() == "public"]


def _cat(p: dict) -> str:
    c = str(p.get("category", ""))
    return {"Public": "Public", "Private": "home", "DomainAuthenticated": "work"}.get(c, c or "?")
