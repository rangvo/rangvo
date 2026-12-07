"""Driverless network scanning – eSCL, also called AirScan / Mopria scan (Phase 33).

Most network scanners and multi-function printers made since about 2013 (HP, Canon, Epson, Brother, Xerox, Kyocera,
Ricoh, Samsung, Lexmark…) understand eSCL: a small, open protocol over HTTP that needs NO driver from the maker –
the way an iPhone or a Mac scans. The app finds them on your network (Bonjour / mDNS, service "_uscan._tcp" and
"_uscans._tcp" – python-zeroconf, already in the app for casting), asks what they can do (ScannerCapabilities),
starts a job (ScanJobs) and fetches page after page (NextDocument) – from the glass or the document feeder.

Safety: it only talks to scanners on YOUR network (private, link-local or loopback addresses – a scanner that
announces itself with a public address is ignored), every answer has a size limit and a timeout, XML from the
scanner is read without DTDs / entities, and the job address the scanner gives back must be on the same scanner.
Printers often use self-made certificates for https (eSCL over TLS), which can't be checked – on your own
network that is no worse than plain http, which is what most scanners use.
"""
from __future__ import annotations

import ipaddress
import os
import re
import threading
import time
from dataclasses import dataclass, field
from urllib.parse import urljoin, urlparse

import httpx

NS = {"scan": "http://schemas.hp.com/imaging/escl/2011/05/03", "pwg": "http://www.pwg.org/schemas/2010/12/sm"}
MAX_PAGE = 2 * 1024 ** 3             # one scanned page (a 2400-dpi colour A4 PNG can be over 1 GB – Phase 60)
MAX_XML = 2 * 1024 * 1024
COLOURS = {"colour": "RGB24", "gray": "Grayscale8", "bw": "BlackAndWhite1"}
FORMATS = {"image/jpeg": ".jpg", "image/png": ".png", "application/pdf": ".pdf", "image/tiff": ".tif"}


class EsclError(Exception):
    pass


@dataclass
class Scanner:
    name: str
    base: str                                     # e.g. http://192.168.1.40:80/eSCL/
    model: str = ""
    sources: list = field(default_factory=list)   # "Platen", "Feeder"
    resolutions: list = field(default_factory=list)
    colours: list = field(default_factory=list)
    formats: list = field(default_factory=list)
    duplex: bool = False


def lan_address(host: str) -> bool:
    """Only scanners on your own network: private, link-local or loopback addresses."""
    try:
        ip = ipaddress.ip_address(host.strip("[]").split("%")[0])
    except ValueError:
        return False
    if ip.version == 6 and ip.ipv4_mapped:
        ip = ip.ipv4_mapped
    return ip.is_private or ip.is_link_local or ip.is_loopback


def _xml(data: bytes):
    import xml.etree.ElementTree as ET
    if len(data) > MAX_XML:
        raise EsclError("the scanner's answer is too big")
    if b"<!DOCTYPE" in data[:4096].upper() or b"<!ENTITY" in data.upper():
        raise EsclError("unexpected answer from the scanner")
    return ET.fromstring(data)


def _client(timeout: float = 30.0) -> httpx.Client:
    return httpx.Client(timeout=httpx.Timeout(timeout, connect=8.0), verify=False, follow_redirects=False,
                        headers={"User-Agent": "Rangvo-eSCL"}, trust_env=False)


def _check(url: str) -> str:
    p = urlparse(url)
    if p.scheme not in ("http", "https") or not p.hostname or not lan_address(p.hostname):
        raise EsclError("refused: a scanner address that isn't on your network")
    return url


# ------------------------------------------------------------------ finding scanners
def discover(timeout: float = 4.0) -> list[Scanner]:
    """Scanners that announce eSCL on your network (takes a few seconds)."""
    from zeroconf import ServiceBrowser, ServiceListener, Zeroconf
    found: dict[str, Scanner] = {}
    lock = threading.Lock()

    class L(ServiceListener):
        def add_service(self, zc, type_, name):
            info = zc.get_service_info(type_, name, timeout=2000)
            if not info:
                return
            addrs = [a for a in info.parsed_addresses() if lan_address(a)]
            if not addrs:
                return
            props = {k.decode(errors="ignore").lower(): (v or b"").decode(errors="ignore")
                     for k, v in (info.properties or {}).items() if isinstance(k, bytes)}
            rs = re.sub(r"[^A-Za-z0-9_/-]", "", props.get("rs", "eSCL")).strip("/") or "eSCL"
            scheme = "https" if type_.startswith("_uscans") else "http"
            host = addrs[0] if ":" not in addrs[0] else f"[{addrs[0]}]"
            base = f"{scheme}://{host}:{info.port}/{rs}/"
            label = re.sub(r"\._uscans?\._tcp\.local\.$", "", name)[:80]
            with lock:
                if label not in found or scheme == "http":            # (plain http: no certificate trouble)
                    found[label] = Scanner(name=label, base=base, model=props.get("ty", "")[:80])

        def update_service(self, *a):
            pass

        def remove_service(self, *a):
            pass

    zc = Zeroconf()
    try:
        ServiceBrowser(zc, ["_uscan._tcp.local.", "_uscans._tcp.local."], L())
        time.sleep(timeout)
    finally:
        zc.close()
    return list(found.values())


def capabilities(sc: Scanner) -> Scanner:
    """What the scanner can do (glass / feeder, resolutions, colour modes, file formats)."""
    with _client(15) as c:
        r = c.get(_check(urljoin(sc.base, "ScannerCapabilities")))
        if r.status_code != 200:
            raise EsclError(f"the scanner answered {r.status_code}")
        root = _xml(r.content)
    sc.model = sc.model or (root.findtext(".//pwg:MakeAndModel", "", NS) or "")[:80]
    sc.sources = [s for s, tag in (("Platen", "scan:Platen"), ("Feeder", "scan:Adf")) if root.find(f".//{tag}", NS)
                  is not None]
    sc.duplex = root.find(".//scan:AdfDuplexInputCaps", NS) is not None
    res = {int(x.text) for x in root.findall(".//scan:XResolution", NS) if (x.text or "").isdigit()}
    sc.resolutions = sorted(r for r in res if 50 <= r <= 4800)
    sc.colours = sorted({x.text for x in root.findall(".//scan:ColorMode", NS) if x.text})
    sc.formats = sorted({x.text for x in root.findall(".//pwg:DocumentFormat", NS) if x.text} |
                        {x.text for x in root.findall(".//scan:DocumentFormatExt", NS) if x.text})
    return sc


def _settings_xml(source: str, dpi: int, colour: str, fmt: str, duplex: bool, area: tuple | None = None) -> bytes:
    # `area` in mm (Phase 35); none = A4, which the scanner trims to its glass
    a4 = (round(area[0] / 25.4 * 300), round(area[1] / 25.4 * 300)) if area else (2480, 3508)
    return f"""<?xml version="1.0" encoding="UTF-8"?>
<scan:ScanSettings xmlns:scan="{NS['scan']}" xmlns:pwg="{NS['pwg']}">
  <pwg:Version>2.0</pwg:Version>
  <pwg:ScanRegions><pwg:ScanRegion>
    <pwg:XOffset>0</pwg:XOffset><pwg:YOffset>0</pwg:YOffset>
    <pwg:Width>{a4[0]}</pwg:Width><pwg:Height>{a4[1]}</pwg:Height>
    <pwg:ContentRegionUnits>escl:ThreeHundredthsOfInches</pwg:ContentRegionUnits>
  </pwg:ScanRegion></pwg:ScanRegions>
  <pwg:InputSource>{source}</pwg:InputSource>
  <scan:ColorMode>{colour}</scan:ColorMode>
  <scan:XResolution>{dpi}</scan:XResolution><scan:YResolution>{dpi}</scan:YResolution>
  <pwg:DocumentFormat>{fmt}</pwg:DocumentFormat>
  <scan:DocumentFormatExt>{fmt}</scan:DocumentFormatExt>
  {"<scan:Duplex>true</scan:Duplex>" if duplex else ""}
</scan:ScanSettings>""".encode()


def scan(sc: Scanner, out_dir: str, source: str = "Platen", dpi: int = 300, colour: str = "colour",
         duplex: bool = False, stop: threading.Event | None = None, area: tuple | None = None,
         info: dict | None = None) -> list[str]:
    """Scan from the glass ("Platen") or the document feeder ("Feeder"); returns the pictures saved in out_dir.
    The resolution is the nearest the scanner offers; `info` gets {"asked", "dpi"} (Phase 60)."""
    if source not in ("Platen", "Feeder"):
        raise ValueError("source")
    if not sc.resolutions:
        capabilities(sc)
    asked = int(dpi)
    dpi = min(sc.resolutions, key=lambda r: abs(r - dpi)) if sc.resolutions else int(dpi)
    if info is not None:
        info["asked"], info["dpi"] = asked, dpi
    mode = COLOURS.get(colour, "RGB24")
    if sc.colours and mode not in sc.colours:
        mode = "RGB24" if "RGB24" in sc.colours else sc.colours[0]
    fmt = next((f for f in ("image/png", "image/jpeg") if f in sc.formats), "image/jpeg")
    os.makedirs(out_dir, exist_ok=True)
    pages: list[str] = []
    with _client(120) as c:
        r = c.post(_check(urljoin(sc.base, "ScanJobs")), content=_settings_xml(source, dpi, mode, fmt, duplex and source == "Feeder", area),
                   headers={"Content-Type": "text/xml"})
        if r.status_code == 503:
            raise EsclError("the scanner is busy – try again in a moment")
        if r.status_code == 409:
            raise EsclError("the scanner can't scan like that (no paper in the feeder?)")
        if r.status_code not in (200, 201):
            raise EsclError(f"the scanner refused the job ({r.status_code})")
        job = r.headers.get("Location", "")
        job_url = _check(urljoin(sc.base, job))
        if urlparse(job_url).netloc != urlparse(sc.base).netloc or "/ScanJobs/" not in urlparse(job_url).path:
            raise EsclError("the scanner gave back a job address elsewhere – refused")
        tries = 0
        while len(pages) < 500:
            if stop is not None and stop.is_set():
                c.delete(job_url)
                raise InterruptedError("Stopped")
            with c.stream("GET", job_url.rstrip("/") + "/NextDocument") as d:
                if d.status_code == 404:
                    break                                   # no more pages
                if d.status_code == 503 and tries < 60:     # still warming up / moving the paper
                    tries += 1
                    time.sleep(1.0)
                    continue
                if d.status_code != 200:
                    raise EsclError(f"the scanner answered {d.status_code} while sending a page")
                ext = FORMATS.get(d.headers.get("Content-Type", "").split(";")[0].strip(), FORMATS[fmt])
                target = os.path.join(out_dir, f"escl_{time.strftime('%Y%m%d_%H%M%S')}_{len(pages) + 1:03d}{ext}")
                size = 0
                with open(target, "wb") as fh:
                    for chunk in d.iter_bytes():
                        size += len(chunk)
                        if size > MAX_PAGE:
                            raise EsclError("a page from the scanner is too big")
                        fh.write(chunk)
                pages.append(target)
                tries = 0
            if source == "Platen":
                break                                       # the glass: one page per job
    return pages


def describe(sc: Scanner) -> str:
    bits = [sc.model or sc.name]
    if sc.sources:
        bits.append(" + ".join({"Platen": "glass", "Feeder": "feeder"}[s] for s in sc.sources))
    if sc.resolutions:
        bits.append(f"up to {max(sc.resolutions)} dpi")
    return " · ".join(bits)

