"""Phase 96 – the scanner (WIA) and Microsoft Office spoken to directly through Windows' COM, with comtypes (MIT),
instead of through Windows PowerShell.

Why: the owner's antivirus (Quick Heal) stopped Windows PowerShell when the app started it for the scanner – an
app starting PowerShell is what much malware does, so security programs watch it (2.55.1 already stopped every
start-up use). Here nothing else is started at all: the same COM objects PowerShell used (WIA.DeviceManager,
WIA.CommonDialog, Word.Application …) are called from the app itself, on a thread of its own with its own COM
apartment (STA – the Windows scan window needs it), so the window keeps answering.

The scanner part is the Phase 32–95 PowerShell script written in Python, line for line: the same properties, the
same rules (the nearest resolution the scanner can do, the area kept on paper, the feeder until it is empty, passes
with a rest between them), and it answers in the same lines ("PAGE", "DPI", "DEVICE", "CANCELLED", "EMPTY",
"ERROR"), so scanner.py reads it exactly as before. When comtypes isn't there (a developer's copy), scanner.py
and pdf_convert.py use the old PowerShell way."""
from __future__ import annotations

import datetime
import os
import threading
import time

PNG = "{B96B3CAF-0728-11D3-9D7B-0000F81EF32E}"
EMPTY_FEEDER = -2145320957                               # 0x80210003


def available() -> bool:
    try:
        import comtypes.client  # noqa: F401
    except Exception:  # noqa: BLE001 – not Windows, or not installed
        return False
    return True


def _hresult(e) -> int:
    for attr in ("hresult", "errno"):
        v = getattr(e, attr, None)
        if isinstance(v, int):
            return v
    args = getattr(e, "args", ())
    return args[0] if args and isinstance(args[0], int) else 0


def _hex(code: int) -> str:
    return f"{code & 0xFFFFFFFF:08X}"


def in_sta(fn, timeout: float | None = None):
    """Run fn() on a thread of its own in a single-threaded COM apartment; its result (or its exception).
    With `timeout`, TimeoutError after that long (the thread is left to finish by itself – a scan is never cut
    off half-way)."""
    box: dict = {}

    def run():
        import comtypes
        try:
            comtypes.CoInitializeEx(comtypes.COINIT_APARTMENTTHREADED)
        except Exception:  # noqa: BLE001 – already initialised on this thread
            pass
        try:
            box["ok"] = fn()
        except BaseException as e:  # noqa: BLE001 – handed to the caller
            box["err"] = e
        finally:
            try:
                comtypes.CoUninitialize()
            except Exception:  # noqa: BLE001
                pass
    t = threading.Thread(target=run, name="udp-com", daemon=True)
    t.start()
    t.join(timeout)
    if t.is_alive():
        raise TimeoutError("COM call still running")
    if "err" in box:
        raise box["err"]
    return box.get("ok")


def _create(progid: str):
    import comtypes.client
    return comtypes.client.CreateObject(progid, dynamic=True)


# ------------------------------------------------------------------ the scanner (WIA)
class _Wia:
    def __init__(self, env: dict):
        self.mode = env.get("UDP_SCAN_MODE", "")
        self.out_dir = env.get("UDP_SCAN_OUTDIR", "")
        self.device_id = env.get("UDP_SCAN_DEVICE", "") or env.get("UDP_SCAN_DEVICEID", "")
        self.dpi = int(env.get("UDP_SCAN_DPI") or 300)
        self.intent = int(env.get("UDP_SCAN_INTENT") or 1)
        self.passes = max(1, int(env.get("UDP_SCAN_PASSES") or 1))
        self.depth = int(env.get("UDP_SCAN_DEPTH") or 0)
        self.area_w = float(env.get("UDP_SCAN_AREAW") or 0)
        self.area_h = float(env.get("UDP_SCAN_AREAH") or 0)
        self.duplex = env.get("UDP_SCAN_DUPLEX", "") == "1"
        self.pause_ms = max(0, int(env.get("UDP_SCAN_PASSPAUSE") or 0))
        self.lines: list[str] = []

    def say(self, *parts) -> None:
        self.lines.append("\t".join(str(p) for p in parts))

    @staticmethod
    def set_prop(props, pid: str, value) -> None:
        try:
            props.Item(pid).Value = value
        except Exception:  # noqa: BLE001 – a scanner without that setting
            pass

    @staticmethod
    def get_prop(props, pid: str):
        try:
            return props.Item(pid).Value
        except Exception:  # noqa: BLE001
            return None

    def nearest_dpi(self, props, want: int) -> int:
        """The resolution the scanner can really do, nearest to the one asked for (a list, or a range)."""
        try:
            pr = props.Item("6147")
            if pr.SubType == 2:
                vals = [int(v) for v in pr.SubTypeValues]
                if vals:
                    return min(vals, key=lambda v: abs(v - want))
            elif pr.SubType == 1:
                lo, hi, st = int(pr.SubTypeMin), int(pr.SubTypeMax), max(1, int(pr.SubTypeStep))
                v = max(lo, min(hi, want))
                return int(lo + round((v - lo) / st) * st)
        except Exception:  # noqa: BLE001
            pass
        return want

    def use_dpi(self, item, want: int) -> int:
        d = self.nearest_dpi(item.Properties, want)
        self.set_prop(item.Properties, "6147", d)
        self.set_prop(item.Properties, "6148", d)
        got = self.get_prop(item.Properties, "6147")
        got = int(got) if got is not None else d
        self.say("DPI", want, got)
        return got

    def save(self, img, n: int) -> None:
        ext = ""
        try:
            ext = img.FileExtension or ""
        except Exception:  # noqa: BLE001
            pass
        stamp = datetime.datetime.now().strftime("%Y%m%d_%H%M%S")
        p = os.path.join(self.out_dir, f"scan_{stamp}_{n:03d}.{ext or 'png'}")
        if os.path.exists(p):
            os.remove(p)
        img.SaveFile(p)
        r = 0
        try:
            r = int(img.HorizontalResolution)
        except Exception:  # noqa: BLE001
            pass
        self.say("PAGE", p, r)

    def connect(self, dlg):
        if self.device_id:
            dm = _create("WIA.DeviceManager")
            infos = dm.DeviceInfos
            for i in range(1, int(infos.Count) + 1):
                d = infos.Item(i)
                if d.DeviceID == self.device_id:
                    return d.Connect()
        return dlg.ShowSelectDevice(1, False, False)

    def run(self) -> str:
        try:
            self._run()
        except Exception as e:  # noqa: BLE001 – told as the script told it
            self.say("ERROR", _hex(_hresult(e)), str(e).replace("\t", " ").replace("\n", " ")[:300])
        return "\n".join(self.lines)

    def _run(self) -> None:
        if self.mode == "list":
            dm = _create("WIA.DeviceManager")
            infos = dm.DeviceInfos
            for i in range(1, int(infos.Count) + 1):
                d = infos.Item(i)
                if int(d.Type) == 1:
                    self.say("DEVICE", d.DeviceID, d.Properties.Item("Name").Value)
            return
        dlg = _create("WIA.CommonDialog")
        if self.mode == "dialog":
            self._dialog(dlg)
            return
        dev = self.connect(dlg)
        if dev is None:
            self.say("CANCELLED")
            return
        if self.mode == "flatbed":
            self.set_prop(dev.Properties, "3088", 2)                 # document handling: the glass
        elif self.duplex:
            self.set_prop(dev.Properties, "3088", 5)                 # the feeder, both sides
            self.set_prop(dev.Properties, "3096", 1)
        else:
            self.set_prop(dev.Properties, "3088", 1)                 # the feeder, one at a time
            self.set_prop(dev.Properties, "3096", 1)
        item = dev.Items.Item(1)
        self.set_prop(item.Properties, "6146", self.intent)          # colour / grayscale / text
        dpi = self.use_dpi(item, self.dpi)
        if self.depth > 0:
            self.set_prop(item.Properties, "4104", self.depth)
        aw, ah = self.area_w, self.area_h
        if not (aw > 0 and ah > 0):                                  # the whole glass, in 1/1000 inch (Phase 61)
            bw = self.get_prop(dev.Properties, "3074" if self.mode == "flatbed" else "3076")
            bh = self.get_prop(dev.Properties, "3075" if self.mode == "flatbed" else "3077")
            if bw and bh and float(bw) > 0 and float(bh) > 0:
                aw, ah = float(bw) / 1000 * 25.4, float(bh) / 1000 * 25.4
        if aw > 0 and ah > 0:
            pw, ph = int(aw / 25.4 * dpi), int(ah / 25.4 * dpi)
            for pid, val in (("6151", pw), ("6152", ph)):
                try:
                    mx = int(item.Properties.Item(pid).SubTypeMax)
                    if mx > 0 and val > mx:
                        val = mx
                except Exception:  # noqa: BLE001
                    pass
                if pid == "6151":
                    pw = val
                else:
                    ph = val
            self.set_prop(item.Properties, "6149", 0)
            self.set_prop(item.Properties, "6150", 0)
            self.set_prop(item.Properties, "6151", pw)
            self.set_prop(item.Properties, "6152", ph)
        if self.mode == "flatbed":
            for i in range(1, self.passes + 1):                      # the same page N times
                if i > 1:
                    time.sleep(self.pause_ms / 1000)                 # (Phase 95: the lamp and motor rest)
                self.save(item.Transfer(PNG), i)
            return
        n = 0
        while n < 500:
            try:
                img = item.Transfer(PNG)
            except Exception as e:  # noqa: BLE001
                if n > 0 or _hresult(e) == EMPTY_FEEDER:
                    break
                raise
            n += 1
            self.save(img, n)
        if n == 0:
            self.say("EMPTY")

    def _dialog(self, dlg) -> None:
        """The Windows scan window (preview, area) – then the app's resolution, the area kept on paper."""
        items, failed = None, False
        try:
            dev0 = self.connect(dlg)
            if dev0 is None:
                self.say("CANCELLED")
                return
            items = dlg.ShowSelectItems(dev0, self.intent, 131072, True, True, False)
        except Exception:  # noqa: BLE001 – a driver without that window part: the plain scan window
            items, failed = None, True
        if items is not None and int(items.Count) >= 1:
            item = items.Item(1)
            old = float(self.get_prop(item.Properties, "6147") or 0)
            x, y = self.get_prop(item.Properties, "6149"), self.get_prop(item.Properties, "6150")
            w, h = self.get_prop(item.Properties, "6151"), self.get_prop(item.Properties, "6152")
            new = self.use_dpi(item, self.dpi)
            if old > 0 and new > 0 and abs(new - old) > 0.5 and w and h and float(w) > 0 and float(h) > 0:
                k = new / old                                        # (the area drawn stays the same on paper)
                for pid, v in (("6149", x), ("6150", y), ("6151", w), ("6152", h)):
                    self.set_prop(item.Properties, pid, int(float(v or 0) * k))
            if self.depth > 0:
                self.set_prop(item.Properties, "4104", self.depth)
            self.save(item.Transfer(PNG), 1)
            return
        if not failed:
            self.say("CANCELLED")
            return
        img = dlg.ShowAcquireImage(1, self.intent, 131072, PNG, False, True, False)
        if img is None:
            self.say("CANCELLED")
            return
        self.save(img, 1)


def scan(env: dict, timeout: float) -> str:
    """The scanner's work (see the module's text) – its answer lines."""
    return in_sta(lambda: _Wia(env).run(), timeout)


# ------------------------------------------------------------------ Microsoft Office → PDF
def office_to_pdf(kind: str, src: str, out: str, timeout: float) -> None:
    """Word / Excel / PowerPoint save the file as a PDF (macros off – AutomationSecurity 3; a dummy password so a
    protected file fails at once instead of waiting on a hidden window)."""
    def work():
        if kind == "word":
            a = _create("Word.Application")
            try:
                a.Visible = False
                a.DisplayAlerts = 0
                a.AutomationSecurity = 3
                d = a.Documents.Open(src, False, True, False, "udp-none", "udp-none")
                d.ExportAsFixedFormat(out, 17)
                d.Close(0)
            finally:
                a.Quit()
        elif kind == "excel":
            a = _create("Excel.Application")
            try:
                a.Visible = False
                a.DisplayAlerts = False
                a.AutomationSecurity = 3
                w = a.Workbooks.Open(src, 0, True, 5, "udp-none")
                w.ExportAsFixedFormat(0, out)
                w.Close(False)
            finally:
                a.Quit()
        elif kind == "powerpoint":
            a = _create("PowerPoint.Application")
            try:
                a.AutomationSecurity = 3
                p = a.Presentations.Open(src, True, False, False)
                p.SaveAs(out, 32)
                p.Close()
            finally:
                a.Quit()
        else:
            raise ValueError(kind)
    in_sta(work, timeout)
