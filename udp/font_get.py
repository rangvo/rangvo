"""Download a free font the PDF uses, so edited text is written in it (Phase 68).

When the font a PDF's text is written in isn't on this PC (and the PDF holds only some of its letters), the
editor has to use the closest installed font, and the edited words look different. Many fonts in PDFs are free
fonts (Roboto, Open Sans, Lato, Montserrat, Noto, Hind Siliguri …) – those can be fetched with one click.
Others are paid fonts (Calibri, Cambria, Arial, Times New Roman, Helvetica, Myriad …) that can't be handed out
legally; for the common ones there are free fonts made with exactly the same letter widths ("metric-
compatible"), so an edited line has the same length and wraps the same way:

    Calibri → Carlito · Cambria → Caladea · Arial / Helvetica → Arimo · Times New Roman / Times → Tinos ·
    Courier New / Courier → Cousine · Georgia → Gelasio (close, not exact)

Where the fonts come from: Google Fonts' own repository on GitHub (github.com/google/fonts) – every font in it
is under a free licence (SIL Open Font License, Apache 2.0 or the Ubuntu Font Licence), so the app may download
and use them, also inside the PDFs it writes. Only `raw.githubusercontent.com` is contacted, over HTTPS, and only
when the user presses the button; nothing is sent but the font's name in the address.

Every file is checked before it is used: its size (at most 30 MB), that it is a TrueType / OpenType font, and that
it opens. A "variable" font (one file with every weight) is turned into the plain Regular / Bold / Italic /
Bold Italic files the editor needs, on this PC, with fontTools. The files go into the app's own folder
(<data>/fonts) – no administrator rights, nothing is installed into Windows, and they can be removed any time.
"""
from __future__ import annotations

import io
import os
import re
import tempfile
from pathlib import Path

from . import paths
from . import __version__ as _V
_UA = f"Rangvo/{_V}"          # (106.1: the name the app gives servers – was the old name)

RAW = "https://raw.githubusercontent.com/google/fonts/main/{lic}/{folder}/{file}"
HOST = "raw.githubusercontent.com"
LICENCES = ("ofl", "apache", "ufl")
MAX_BYTES = 30 * 1024 * 1024
TIMEOUT = 30.0

# paid fonts → the free font with the same letter widths
LOOKALIKES = {
    "calibri": "Carlito", "cambria": "Caladea", "arial": "Arimo", "helvetica": "Arimo", "helveticaneue": "Arimo",
    "arialnarrow": "Arimo", "timesnewroman": "Tinos", "times": "Tinos", "timesroman": "Tinos",
    "couriernew": "Cousine", "courier": "Cousine", "georgia": "Gelasio",
}
# fonts that are paid and have no free twin: the app says so instead of trying
PAID = {"myriad", "myriadpro", "minionpro", "frutiger", "futura", "gillsans", "optima", "palatino",
        "bookantiqua", "garamond", "segoeui", "tahoma", "verdana", "trebuchetms", "century", "centurygothic",
        "franklingothic", "symbol", "zapfdingbats", "wingdings", "mangal", "nirmalaui", "vrinda", "shonar",
        "shonarbangla", "kokila", "aparajita", "utsaah"}
STYLES = {"regular": (400, "normal"), "bold": (700, "normal"), "italic": (400, "italic"),
          "bolditalic": (700, "italic")}
STYLE_NAMES = {"regular": "Regular", "bold": "Bold", "italic": "Italic", "bolditalic": "Bold Italic"}


class FontError(Exception):
    pass


def own_dir() -> Path:
    """The app's own font folder (read by the editor together with the PC's fonts)."""
    d = paths.data_dir() / "fonts"
    d.mkdir(parents=True, exist_ok=True)
    return d


def family_name(pdf_font: str) -> str:
    """The family a PDF's font name stands for: 'ABCDEF+OpenSans-BoldItalic' → 'Open Sans',
    'HindSiliguri-Regular' → 'Hind Siliguri', 'Roboto,Bold' → 'Roboto'."""
    n = re.sub(r"^[A-Z]{6}\+", "", pdf_font or "").strip()
    n = re.split(r"[-,]", n)[0]
    n = re.sub(r"(PSMT|PS|MT)$", "", n)
    n = re.sub(r"(?i)(regular|bold|italic|oblique|semibold|medium|light|black|thin)+$", "", n) or n
    n = re.sub(r"(?<=[a-z0-9])(?=[A-Z])", " ", n)              # CamelCase → words
    return " ".join(n.split())


def _norm(name: str) -> str:
    return re.sub(r"[^a-z0-9]", "", (name or "").lower())


def suggestion(pdf_font: str) -> tuple[str, str]:
    """What can be downloaded for a font of the PDF: (family, how) – how is "same" (the very font, free),
    "twin" (a free font with the same letter widths), or "paid" (nothing free to fetch: family is "")."""
    fam = family_name(pdf_font)
    key = _norm(fam)
    for k in (key, re.sub(r"(psmt|ps|mt)$", "", key)):
        if k in LOOKALIKES:
            return LOOKALIKES[k], "twin"
    if not key or key in PAID or any(key.startswith(p) for p in ("myriad", "minion", "segoe", "nirmala")):
        return "", "paid"
    return fam, "same"


def is_installed(family: str) -> bool:
    from . import pdf_edit as pe
    e = pe.font_index().get(pe._norm(family))
    return bool(e and e.get("regular"))


def folder_of(family: str) -> str:
    return re.sub(r"[^a-z0-9]", "", family.lower())


def parse_metadata(text: str) -> tuple[str, list[dict]]:
    """Google Fonts' METADATA.pb (text format): (family name, [{style, weight, filename}])."""
    name = re.search(r'^name:\s*"([^"]+)"', text, re.M)
    fonts = []
    for block in re.findall(r"fonts\s*\{(.*?)\n\}", text, re.S):
        st = re.search(r'style:\s*"([^"]+)"', block)
        wt = re.search(r"weight:\s*(\d+)", block)
        fn = re.search(r'filename:\s*"([^"]+)"', block)
        if st and wt and fn:
            fonts.append({"style": st.group(1), "weight": int(wt.group(1)), "filename": fn.group(1)})
    return (name.group(1) if name else ""), fonts


def _client():
    import httpx
    return httpx.Client(timeout=TIMEOUT, follow_redirects=False, headers={"User-Agent": _UA})


def _get(client, url: str, limit: int | None = None) -> bytes:
    from urllib.parse import urlparse
    limit = MAX_BYTES if limit is None else limit
    u = urlparse(url)
    if u.scheme != "https" or u.hostname != HOST:
        raise FontError("refused: not Google Fonts' repository")
    with client.stream("GET", url) as r:
        if r.status_code == 404:
            return b""
        if r.status_code != 200:
            raise FontError(f"the font server answered {r.status_code}")
        size = int(r.headers.get("content-length") or 0)
        if size > limit:
            raise FontError("the file is too big for a font")
        buf = bytearray()
        for chunk in r.iter_bytes():
            buf += chunk
            if len(buf) > limit:
                raise FontError("the file is too big for a font")
        return bytes(buf)


def _pick(fonts: list[dict], weight: int, style: str) -> dict | None:
    """The file for one cut: the exact weight, else the nearest (a variable file covers every weight)."""
    same = [f for f in fonts if f["style"] == style]
    if not same:
        return None
    var = [f for f in same if "[" in f["filename"]]
    if var:
        return var[0]
    return min(same, key=lambda f: (abs(f["weight"] - weight), f["weight"]))


def _check(data: bytes):
    from fontTools.ttLib import TTFont
    if data[:4] not in (b"\x00\x01\x00\x00", b"true", b"OTTO"):
        raise FontError("that file isn't a font")
    try:
        return TTFont(io.BytesIO(data))
    except Exception as e:  # noqa: BLE001
        raise FontError(f"that font file is damaged ({e})") from None


def _static(font, family: str, cut: str):
    """A plain Regular / Bold / Italic / Bold Italic font from a variable one (the other axes at their default)."""
    from fontTools.varLib import instancer
    weight = STYLES[cut][0]
    loc = {}
    for ax in font["fvar"].axes:
        v = ax.defaultValue
        if ax.axisTag == "wght":
            v = max(ax.minValue, min(ax.maxValue, weight))
        loc[ax.axisTag] = v
    st = instancer.instantiateVariableFont(font, loc, inplace=False)
    _rename(st, family, cut)
    return st


def _rename(font, family: str, cut: str) -> None:
    """Family and style in the font's own names, the way the editor's font list reads them."""
    style = STYLE_NAMES[cut]
    name = font["name"]
    ps = re.sub(r"[^A-Za-z0-9]", "", family) + "-" + style.replace(" ", "")
    for nid in (16, 17, 21, 22, 25):
        name.removeNames(nameID=nid)
    for nid, val in ((1, family), (2, style), (4, f"{family} {style}"), (6, ps)):
        name.setName(val, nid, 3, 1, 0x409)
        name.setName(val, nid, 1, 0, 0)
    if "OS/2" in font:
        font["OS/2"].usWeightClass = STYLES[cut][0]
        sel = font["OS/2"].fsSelection & ~0b1100001
        font["OS/2"].fsSelection = sel | (0b1 if "italic" in cut else 0) | (0b100000 if cut in ("bold", "bolditalic")
                                                                            else 0) | (0b1000000 if cut == "regular"
                                                                                       else 0)
    if "head" in font:
        font["head"].macStyle = (1 if cut in ("bold", "bolditalic") else 0) | (2 if "italic" in cut else 0)


def _save(font_or_bytes, folder: Path, filename: str) -> str:
    safe = re.sub(r"[^A-Za-z0-9._-]", "", filename) or "font.ttf"
    if not safe.lower().endswith((".ttf", ".otf")):
        safe += ".ttf"
    out = folder / safe
    fd, tmp = tempfile.mkstemp(suffix=".tmp", dir=str(folder))
    os.close(fd)
    try:
        if isinstance(font_or_bytes, (bytes, bytearray)):
            Path(tmp).write_bytes(font_or_bytes)
        else:
            font_or_bytes.save(tmp)
        os.replace(tmp, out)
    except Exception:
        try:
            os.remove(tmp)
        except OSError:
            pass
        raise
    return str(out)


def download(family: str, progress=None, client=None, folder: Path | None = None) -> list[str]:
    """Fetch the Regular, Bold, Italic and Bold Italic of a Google Fonts family into the app's font folder.
    Returns the files written. FontError when there is no such free font or the download failed."""
    family = " ".join((family or "").split())
    if not family or len(family) > 80 or not re.fullmatch(r"[A-Za-z0-9 ]+", family):
        raise FontError("not a font name that can be looked up")
    folder = folder or own_dir()
    own = client is None
    client = client or _client()
    try:
        meta, lic = "", ""
        for lic in LICENCES:
            raw = _get(client, RAW.format(lic=lic, folder=folder_of(family), file="METADATA.pb"), 1024 * 1024)
            if raw:
                meta = raw.decode("utf-8", "replace")
                break
        if not meta:
            raise FontError(f"“{family}” isn't one of the free Google Fonts")
        real, fonts = parse_metadata(meta)
        if not fonts:
            raise FontError(f"no font files are listed for “{family}”")
        real = real or family
        written: list[str] = []
        loaded: dict[str, object] = {}
        cuts = list(STYLES)
        for i, cut in enumerate(cuts):
            weight, style = STYLES[cut]
            f = _pick(fonts, weight, style)
            if f is None:
                continue                                  # (many families have no italic)
            if progress:
                progress(i / len(cuts))
            if f["filename"] not in loaded:
                data = _get(client, RAW.format(lic=lic, folder=folder_of(family), file=f["filename"]))
                if not data:
                    raise FontError(f"{f['filename']} is missing on the font server")
                loaded[f["filename"]] = (data, _check(data))
            data, font = loaded[f["filename"]]
            base = re.sub(r"[^A-Za-z0-9]", "", real)
            if "fvar" in font:
                written.append(_save(_static(font, real, cut), folder, f"{base}-{STYLE_NAMES[cut].replace(' ', '')}.ttf"))
            elif f["weight"] == weight or cut in ("regular", "italic"):
                one = _check(data)                        # (its names say exactly this cut, e.g. a 300 "Light"
                _rename(one, real, cut)                   # that stands in for the missing Regular)
                written.append(_save(one, folder, f"{base}-{STYLE_NAMES[cut].replace(' ', '')}.ttf"))
        if not written:
            raise FontError(f"“{family}” has no regular font to download")
        if progress:
            progress(1.0)
    finally:
        if own:
            client.close()
    refresh()
    return written


def refresh() -> None:
    """The editor reads the font folders again (a new font is listed and used at once)."""
    from . import pdf_edit as pe
    pe._index = None
    try:
        (paths.data_dir() / "font_index.json").unlink()
    except OSError:
        pass
