"""Scanning paper straight into the app (Phase 32) – Windows Image Acquisition (WIA), built into Windows.

Almost every scanner and multi-function printer sold for Windows 10/11 has a WIA driver (it is what "Windows Fax
and Scan" and the Windows Scan app use), so no extra program or paid part is needed. Phase 96: the app talks to
WIA's COM objects itself (wincom.py – comtypes, MIT), on a thread of its own; Windows PowerShell running the
script below is only the fallback for a copy without comtypes:

* "dialog"  – the Windows scan window: choose the scanner, preview, pick the area, colour and resolution, Scan.
              One page per press (flatbed glass).
* "feeder"  – every sheet in the document feeder (ADF), without a window, at the chosen resolution / colour.
* "list"    – the scanners WIA can see.

Each page is saved as a picture in a work folder and comes back to Scan & enhance. Only the script below is run,
handed to PowerShell as an encoded command (no script file, nothing in Windows changed); the folder, resolution,
colour and device travel as environment variables of that one process, never inside the script's text. A scanner that only has a TWAIN driver (some older or professional models) isn't seen by
WIA – install the maker's WIA driver, or scan with its own program and add the pictures. SANE is the Linux
equivalent and doesn't apply to this Windows app.
"""
from __future__ import annotations

import os
import subprocess
import sys
import threading
import time

NO_WINDOW = 0x08000000 if sys.platform == "win32" else 0
TIMEOUT = 900                                         # a long feeder batch can take minutes
INTENTS = {"colour": 1, "gray": 2, "bw": 4}           # WIA image intents
PNG = "{B96B3CAF-0728-11D3-9D7B-0000F81EF32E}"

SCRIPT = r"""
$Mode = "$env:UDP_SCAN_MODE"; $OutDir = "$env:UDP_SCAN_OUTDIR"; $DeviceId = "$env:UDP_SCAN_DEVICEID"
$Dpi = [int]"$env:UDP_SCAN_DPI"; $Intent = [int]"$env:UDP_SCAN_INTENT"
$Passes = [int]"$env:UDP_SCAN_PASSES"; $Depth = [int]"$env:UDP_SCAN_DEPTH"
$AreaW = [double]"0$env:UDP_SCAN_AREAW"; $AreaH = [double]"0$env:UDP_SCAN_AREAH"; $Duplex = "$env:UDP_SCAN_DUPLEX"
if ($Passes -lt 1) { $Passes = 1 }
$PassPause = [int]"0$env:UDP_SCAN_PASSPAUSE"; if ($PassPause -lt 0) { $PassPause = 0 }
$ErrorActionPreference = "Stop"
[Console]::OutputEncoding = [System.Text.Encoding]::UTF8
$png = "{B96B3CAF-0728-11D3-9D7B-0000F81EF32E}"
function Save($img, [int]$n) {
    $ext = $img.FileExtension
    if (-not $ext) { $ext = "png" }
    $p = Join-Path $OutDir ("scan_{0}_{1:D3}.{2}" -f [DateTime]::Now.ToString("yyyyMMdd_HHmmss"), $n, $ext)
    if (Test-Path $p) { Remove-Item $p }
    $img.SaveFile($p)
    $r = 0
    try { $r = [int]$img.HorizontalResolution } catch { }
    Write-Output ("PAGE`t" + $p + "`t" + $r)
}
function SetProp($props, [string]$id, $value) { try { $props.Item($id).Value = $value } catch { } }
function GetProp($props, [string]$id) { try { return $props.Item($id).Value } catch { return $null } }
function NearestDpi($props, [int]$want) {
    # the resolution the scanner can really do, nearest to the one asked for (a list, or a range with steps)
    try {
        $pr = $props.Item("6147")
        if ($pr.SubType -eq 2) {
            $best = $null
            foreach ($v in $pr.SubTypeValues) { if ($best -eq $null -or [math]::Abs($v - $want) -lt [math]::Abs($best - $want)) { $best = $v } }
            if ($best -ne $null) { return [int]$best }
        } elseif ($pr.SubType -eq 1) {
            $lo = [int]$pr.SubTypeMin; $hi = [int]$pr.SubTypeMax; $st = [int]$pr.SubTypeStep
            if ($st -lt 1) { $st = 1 }
            $v = [math]::Max($lo, [math]::Min($hi, $want))
            return [int]($lo + [math]::Round(($v - $lo) / $st) * $st)
        }
    } catch { }
    return $want
}
function UseDpi($item, [int]$want) {
    $d = NearestDpi $item.Properties $want
    SetProp $item.Properties "6147" $d
    SetProp $item.Properties "6148" $d
    $got = GetProp $item.Properties "6147"
    if ($got -eq $null) { $got = $d }
    # (no Write-Output in here: everything a PowerShell function writes becomes part of what it returns – the
    #  caller prints this line; Phase 61)
    $script:DpiLine = "DPI`t" + $want + "`t" + $got
    return [int]$got
}
try {
    if ($Mode -eq "list") {
        $dm = New-Object -ComObject WIA.DeviceManager
        foreach ($d in $dm.DeviceInfos) {
            if ($d.Type -eq 1) { Write-Output ("DEVICE`t" + $d.DeviceID + "`t" + $d.Properties.Item("Name").Value) }
        }
        exit 0
    }
    $dlg = New-Object -ComObject WIA.CommonDialog
    if ($Mode -eq "dialog") {
        # the Windows scan window (preview, area) – then the resolution chosen in the app is used for the scan,
        # the area kept where it was drawn; a driver without that window part: the plain scan window
        $items = $null; $failed = $false
        try {
            $dev0 = $null
            if ($DeviceId) {
                $dm0 = New-Object -ComObject WIA.DeviceManager
                foreach ($d in $dm0.DeviceInfos) { if ($d.DeviceID -eq $DeviceId) { $dev0 = $d.Connect() } }
            }
            if ($dev0 -eq $null) { $dev0 = $dlg.ShowSelectDevice(1, $false, $false) }
            if ($dev0 -eq $null) { Write-Output "CANCELLED"; exit 0 }
            $items = $dlg.ShowSelectItems($dev0, $Intent, 131072, $true, $true, $false)
        } catch { $items = $null; $failed = $true }
        if ($items -ne $null -and $items.Count -ge 1) {
            $item = $items.Item(1)
            $old = [double](GetProp $item.Properties "6147")
            $x = GetProp $item.Properties "6149"; $y = GetProp $item.Properties "6150"
            $w = GetProp $item.Properties "6151"; $h = GetProp $item.Properties "6152"
            $new = UseDpi $item $Dpi
            Write-Output $script:DpiLine
            if ($old -gt 0 -and $new -gt 0 -and [math]::Abs($new - $old) -gt 0.5 -and $w -gt 0 -and $h -gt 0) {
                $k = $new / $old                                       # (the area drawn stays the same on paper)
                SetProp $item.Properties "6149" ([int]($x * $k)); SetProp $item.Properties "6150" ([int]($y * $k))
                SetProp $item.Properties "6151" ([int]($w * $k)); SetProp $item.Properties "6152" ([int]($h * $k))
            }
            if ($Depth -gt 0) { SetProp $item.Properties "4104" $Depth }
            $img = $item.Transfer($png)
            Save $img 1
            exit 0
        }
        if (-not $failed) { Write-Output "CANCELLED"; exit 0 }
        $img = $dlg.ShowAcquireImage(1, $Intent, 131072, $png, $false, $true, $false)
        if ($img -eq $null) { Write-Output "CANCELLED"; exit 0 }
        Save $img 1
        exit 0
    }
    $dev = $null
    if ($DeviceId) {
        $dm = New-Object -ComObject WIA.DeviceManager
        foreach ($d in $dm.DeviceInfos) { if ($d.DeviceID -eq $DeviceId) { $dev = $d.Connect() } }
    }
    if ($dev -eq $null) { $dev = $dlg.ShowSelectDevice(1, $false, $false) }
    if ($dev -eq $null) { Write-Output "CANCELLED"; exit 0 }
    if ($Mode -eq "flatbed") { SetProp $dev.Properties "3088" 2 }   # document handling: the glass
    elseif ($Duplex -eq "1") { SetProp $dev.Properties "3088" 5; SetProp $dev.Properties "3096" 1 }   # feeder, both sides
    else { SetProp $dev.Properties "3088" 1; SetProp $dev.Properties "3096" 1 }   # the feeder, one at a time
    $item = $dev.Items.Item(1)
    SetProp $item.Properties "6146" $Intent              # colour / grayscale / text
    $Dpi = UseDpi $item $Dpi                             # resolution: the nearest the scanner can do (Phase 60)
    Write-Output $script:DpiLine
    if ($Depth -gt 0) { SetProp $item.Properties "4104" $Depth }    # 48 = 16 bits per colour (if it can)
    if (-not ($AreaW -gt 0 -and $AreaH -gt 0)) {
        # the whole glass (or sheet): the scanner's own size in 1/1000 inch, so the area is the same on paper at
        # any resolution – left as it was, a 1200-dpi scan would keep a 300-dpi area in pixels (a quarter of the
        # glass) on some drivers (Phase 61)
        $bw = GetProp $dev.Properties $(if ($Mode -eq "flatbed") { "3074" } else { "3076" })
        $bh = GetProp $dev.Properties $(if ($Mode -eq "flatbed") { "3075" } else { "3077" })
        if ($bw -gt 0 -and $bh -gt 0) { $AreaW = [double]$bw / 1000.0 * 25.4; $AreaH = [double]$bh / 1000.0 * 25.4 }
    }
    if ($AreaW -gt 0 -and $AreaH -gt 0) {                # the scan area (A4, Letter …) from the corner, in pixels
        $pw = [int]($AreaW / 25.4 * $Dpi); $ph = [int]($AreaH / 25.4 * $Dpi)
        try { $mx = $item.Properties.Item("6151").SubTypeMax; if ($mx -gt 0 -and $pw -gt $mx) { $pw = $mx } } catch { }
        try { $my = $item.Properties.Item("6152").SubTypeMax; if ($my -gt 0 -and $ph -gt $my) { $ph = $my } } catch { }
        SetProp $item.Properties "6149" 0; SetProp $item.Properties "6150" 0
        SetProp $item.Properties "6151" $pw; SetProp $item.Properties "6152" $ph
    }
    if ($Mode -eq "flatbed") {
        for ($i = 1; $i -le $Passes; $i++) {                                               # the same page N times
            if ($i -gt 1) { Start-Sleep -Milliseconds $PassPause }      # (Phase 95: the lamp and motor rest)
            $img = $item.Transfer($png); Save $img $i
        }
        exit 0
    }
    $n = 0
    while ($n -lt 500) {
        try { $img = $item.Transfer($png) }
        catch {
            if ($n -gt 0 -or $_.Exception.HResult -eq -2145320957) { break }   # 0x80210003: the feeder is empty
            throw
        }
        $n++
        Save $img $n
    }
    if ($n -eq 0) { Write-Output "EMPTY" }
    exit 0
} catch {
    Write-Output ("ERROR`t" + ('{0:X8}' -f $_.Exception.HResult) + "`t" + $_.Exception.Message)
    exit 1
}
"""

# WIA error codes → plain words
_ERRORS = {"80210015": "No scanner was found – is it switched on and connected (USB cable or the same Wi-Fi)?",
           "80210003": "The document feeder is empty – put the pages in and try again.",
           "80210002": "The paper is jammed in the scanner.",
           "80210006": "The scanner is busy (printing, copying or another program) – wait until it is finished, "
                       "then try again.",
           "80210007": "The scanner is warming up – try again in a few seconds.",
           "80210005": "The scanner is offline – switch it on and try again.",
           "80210001": "The scanner reported a general error – switch it off and on again.",
           "80210064": "The scanner needs its cover closed (or paper) – check it and try again.",
           "80040154": "Windows Image Acquisition (WIA) isn't available on this PC."}


class ScanError(Exception):
    pass


def available() -> bool:
    return sys.platform == "win32"


def _powershell() -> str:
    root = os.environ.get("SystemRoot", r"C:\Windows")
    exe = os.path.join(root, "System32", "WindowsPowerShell", "v1.0", "powershell.exe")
    return exe if os.path.exists(exe) else "powershell.exe"


def script_input() -> bytes:
    """The script as PowerShell reads it from its input: one block (so every line of it is read before any runs),
    then an empty line that runs it; plain ASCII (the input is read in the PC's own code page)."""
    text = SCRIPT.replace("\u2013", "-").replace("\u2026", "...")
    return ("& {\r\n" + text.replace("\r\n", "\n").replace("\n", "\r\n") + "\r\n}\r\n\r\n").encode("ascii", "replace")


def _run_script(args: list[str], timeout: float = TIMEOUT) -> str:
    """Run the WIA script (tests replace this). Returns what it printed. The script goes to PowerShell through its
    input (`-Command -`; no script file anywhere that something else could change); the values – "-Mode feeder"
    etc. – travel as environment variables of that one process, never inside the script's text. Phase 95.1: no
    longer an encoded command line – antivirus programs take an encoded PowerShell command for a virus's
    behaviour (the owner's Quick Heal stopped Windows PowerShell)."""
    env = dict(os.environ)
    for i in range(0, len(args) - 1, 2):
        env["UDP_SCAN_" + args[i].lstrip("-").upper()] = str(args[i + 1])
    env.setdefault("UDP_SCAN_DPI", "300")
    env.setdefault("UDP_SCAN_INTENT", "1")
    from . import wincom
    if wincom.available():                        # Phase 96: Windows' COM directly – no PowerShell started
        try:
            return wincom.scan(env, timeout)
        except TimeoutError:
            raise ScanError("The scanner hasn't finished – it is left to finish by itself. Wait until it is quiet, "
                            "then scan again.") from None
    cmd = [_powershell(), "-NoLogo", "-NoProfile", "-NonInteractive", "-STA", "-Command", "-"]
    try:
        p = subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE, creationflags=NO_WINDOW,
                             stdin=subprocess.PIPE, env=env)
    except OSError as e:
        raise ScanError(f"Windows PowerShell couldn't be started ({e.__class__.__name__}).") from None
    try:
        out, err = p.communicate(input=script_input(), timeout=timeout)
    except subprocess.TimeoutExpired:
        # Phase 95: never cut a scan off half-way (a scanner stopped mid-pass can leave its head out of its resting
        # place until it is switched off) – the scan is left to finish by itself; its pictures are not used
        raise ScanError("The scanner hasn't finished – it is left to finish by itself. Wait until it is quiet, "
                        "then scan again.") from None
    return (out or b"").decode("utf-8", "replace") + (err or b"").decode("utf-8", "replace")


def _parse(out: str) -> tuple[list[str], list[tuple[str, str]], str]:
    pages, devices, state = [], [], ""
    _parse.dpi = {}
    for line in out.splitlines():
        parts = line.rstrip("\r").split("\t")
        if parts[0] == "PAGE" and len(parts) > 1 and parts[1]:
            pages.append(parts[1])
            if len(parts) > 2 and parts[2].strip().isdigit() and int(parts[2]) > 0:
                _parse.dpi[parts[1]] = int(parts[2])
        elif parts[0] == "DPI" and len(parts) > 2 and parts[2].strip().isdigit():
            _parse.dpi["asked"], _parse.dpi["set"] = int(parts[1] or 0), int(parts[2])
        elif parts[0] == "DEVICE" and len(parts) > 2:
            devices.append((parts[1], parts[2]))
        elif parts[0] in ("CANCELLED", "EMPTY"):
            state = parts[0]
        elif parts[0] == "ERROR":
            code = (parts[1] if len(parts) > 1 else "").upper()
            msg = parts[2] if len(parts) > 2 else ""
            raise ScanError(_ERRORS.get(code, f"The scanner reported a problem ({code}): {msg[:160]}"))
    return pages, devices, state


def scanners() -> list[tuple[str, str]]:
    """[(device id, name)] of the scanners Windows can see."""
    if not available():
        return []
    return _parse(_run_script(["-Mode", "list"], timeout=60))[1]


AREAS = {"glass": None, "a4": (210.0, 297.0), "letter": (215.9, 279.4), "legal": (215.9, 355.6),
         "a5": (148.0, 210.0),                        # Phase 35: what part of the glass is scanned (mm)
         "photo6x4": (152.4, 101.6), "photo7x5": (177.8, 127.0), "photo10x8": (254.0, 203.2),   # Phase 60
         "a6": (105.0, 148.0), "card": (85.6, 54.0)}
AREA_LABELS = {"glass": "Whole glass", "a4": "A4", "letter": "Letter", "legal": "Legal", "a5": "A5", "a6": "A6",
               "photo6x4": "Photo 6×4 in (15×10 cm)", "photo7x5": "Photo 7×5 in (18×13 cm)",
               "photo10x8": "Photo 10×8 in (25×20 cm)", "card": "Card (ID / visiting card)"}
DPIS = [150, 200, 300, 600, 1200, 2400, 4800]


def megapixels(dpi: int, area: str = "a4", custom: tuple | None = None) -> float:
    """About how big a scan will be (millions of pixels) – a whole glass counted as A4."""
    w, h = custom or AREAS.get(area) or AREAS["a4"]
    return (w / 25.4 * dpi) * (h / 25.4 * dpi) / 1e6


# ------------------------------------------------------------------ Phase 95: kind to the hardware
# (the owner: "while scanning please check it does not harm the hardware – tested on a Canon LiDE 110 only, not on
# all-in-one printers"). The app speaks to the scanner only through Windows' own driver (WIA), which moves the
# motor; on top of that:
ONE_AT_A_TIME = threading.Lock()  # never two scans at once (also from a second window or the phone)
REST_S = float(os.environ.get("UDP_SCAN_REST", "3"))   # at least this long between one scan's end and the next
PASS_PAUSE_MS = 1500              # between the passes of a "scan several times and average" scan
MAX_PASSES = 4                    # (was 8: more passes add little and run the lamp and motor long)
WARMING_WAIT_S = 8.0              # "warming up": one more try after this – never a loop
_last_end = 0.0


def scan(out_dir: str, mode: str = "dialog", dpi: int = 300, colour: str = "colour", device: str = "",
         passes: int = 1, depth: int = 0, area: str = "glass", duplex: bool = False, custom: tuple | None = None,
         info: dict | None = None) -> list[str]:
    """One scan at a time, a rest between scans, one patient retry while the scanner warms up (see above); the
    scan itself: `_scan`."""
    global _last_end
    if not ONE_AT_A_TIME.acquire(blocking=False):
        raise ScanError("A scan is already running – wait until it is finished.")
    try:
        wait = REST_S - (time.monotonic() - _last_end)
        if wait > 0:
            time.sleep(wait)
        try:
            return _scan(out_dir, mode, dpi, colour, device, passes, depth, area, duplex, custom, info)
        except ScanError as e:
            if str(e) != _ERRORS["80210007"]:
                raise
            time.sleep(WARMING_WAIT_S)                   # (warming up: once more, then the message)
            return _scan(out_dir, mode, dpi, colour, device, passes, depth, area, duplex, custom, info)
    finally:
        _last_end = time.monotonic()
        ONE_AT_A_TIME.release()


def _scan(out_dir: str, mode: str = "dialog", dpi: int = 300, colour: str = "colour", device: str = "",
         passes: int = 1, depth: int = 0, area: str = "glass", duplex: bool = False, custom: tuple | None = None,
         info: dict | None = None) -> list[str]:
    """Scan into out_dir; returns the pictures (empty if you pressed Cancel).
    mode: "dialog" (the Windows scan window), "feeder" (every sheet), "flatbed" (the glass, no window – Phase 33:
    `passes` > 1 scans the page that many times and averages them, less noise; depth 48 asks for 16 bits per
    colour, kept in the original picture). Phase 35: `area` – the whole glass or a paper size from the corner
    (no strip of lid beside the sheet); `duplex` – the feeder scans both sides (if the scanner can).
    Phase 60: the resolution is the nearest the scanner can really do (also in the Windows scan window, whose own
    resolution setting is replaced by this one); `info` gets {"asked", "dpi"} – the resolution the pictures really
    have; `custom` = (width, height) mm from the corner for area "custom"."""
    if not available():
        raise ScanError("Scanning needs Windows (Windows Image Acquisition).")
    if mode not in ("dialog", "feeder", "flatbed"):
        raise ValueError("mode")
    os.makedirs(out_dir, exist_ok=True)
    passes = max(1, min(MAX_PASSES, int(passes))) if mode == "flatbed" else 1
    args = ["-Mode", mode, "-OutDir", os.path.abspath(out_dir), "-Dpi", str(max(75, min(9600, int(dpi)))),
            "-Intent", str(INTENTS.get(colour, 1)), "-Passes", str(passes), "-Depth", str(48 if depth == 48 else 0),
            "-PassPause", str(PASS_PAUSE_MS)]
    size = tuple(custom) if area == "custom" and custom else AREAS.get(area)
    if size and mode != "dialog":                       # (the scan window has its own area choice)
        args += ["-AreaW", f"{size[0]:.1f}", "-AreaH", f"{size[1]:.1f}"]
    if duplex and mode == "feeder":
        args += ["-Duplex", "1"]
    if device:
        args += ["-DeviceId", device]
    pages, _d, state = _parse(_run_script(args))
    got = dict(getattr(_parse, "dpi", {}) or {})
    if info is not None:
        real = [got[p] for p in pages if p in got]
        info["asked"] = int(dpi)
        info["dpi"] = real[0] if real else int(got.get("set") or dpi)
    out_abs = os.path.normcase(os.path.abspath(out_dir))
    pages = [p for p in pages if os.path.normcase(os.path.dirname(os.path.abspath(p))) == out_abs
             and os.path.isfile(p)]                         # only pictures in the folder the app chose
    if not pages and state == "EMPTY":
        raise ScanError(_ERRORS["80210003"])
    if mode == "flatbed" and len(pages) > 1:
        from .docscan import average_passes
        root, _ext = os.path.splitext(pages[0])
        combined = average_passes(pages, root + f"_x{len(pages)}.png")
        return [combined]
    return pages
