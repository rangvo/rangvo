"""Phase 65: digital signatures – sign a PDF with a certificate, and check the signatures in a PDF.

A digital signature (PAdES / PKCS#7, as Adobe Reader shows it) proves *who* signed and that the file has **not
changed since** – unlike a picture of a handwritten signature. The signer's certificate can be:

* a **.pfx / .p12 file** (exported from Windows, or bought from a certifying authority),
* **one made here** (`make_certificate`: a self-made certificate – fine between people who know each other: send
  them your `.cer` so their reader can trust it; a government portal needs one from a certifying authority),
* a **USB token** (Indian Class 3 DSC tokens – ePass2003, eToken, ProxKey…) through its own PKCS#11 driver (.dll);
  the PIN is typed each time and goes only to the token.

The signing itself is done by **pyHanko** (MIT licence) as an incremental update – the original bytes stay exactly as
they were, which is what the signature covers. The visible stamp (optional) is drawn with PyMuPDF – any script,
and a picture of your handwritten signature if you like. Checking (`verify`) works offline: whether the file is
unchanged, who signed and when, whether the certificate is trusted (Windows' trusted authorities, plus your own
certificates and the ones you chose to trust in `<data>/certificates/trusted/`); nothing is fetched online.

Passwords and PINs are never stored.
"""
from __future__ import annotations

import datetime
import glob
import logging
import os
import re
import shutil
import tempfile
from dataclasses import dataclass, field

import pymupdf as fitz

from .pdf_tools import PdfError

log = logging.getLogger(__name__)

TIMESTAMP_SERVERS = ["http://timestamp.digicert.com", "http://timestamp.sectigo.com", "http://ts.ssl.com"]
KNOWN_TOKEN_DRIVERS = [  # (shown name, file) – Windows; Browse… finds any other
    ("ePass2003 (Longmai)", "eps2003csp11v2.dll"),
    ("ePass2003 (Longmai, older)", "eps2003csp11.dll"),
    ("SafeNet / eToken", "eTPKCS11.dll"),
    ("Watchdata ProxKey", "SignatureP11.dll"),
    ("OpenSC", "opensc-pkcs11.dll"),
]


def _quiet():
    """pyHanko logs every failed trust check with a full traceback – the app shows its own message instead."""
    for name in ("pyhanko", "pyhanko_certvalidator"):
        logging.getLogger(name).setLevel(logging.CRITICAL)


def available() -> bool:
    try:
        import pyhanko  # noqa: F401
        import cryptography  # noqa: F401
        return True
    except ImportError:
        return False


def _need():
    if not available():
        raise PdfError("Digital signatures need the pyHanko package – run setup.bat again")
    _quiet()


# ------------------------------------------------------------------------------------------------ certificates
def certs_dir() -> str:
    from . import paths
    d = os.path.join(str(paths.data_dir()), "certificates")
    os.makedirs(os.path.join(d, "trusted"), exist_ok=True)
    return d


@dataclass
class CertInfo:
    name: str
    email: str = ""
    org: str = ""
    issuer: str = ""
    valid_from: datetime.datetime | None = None
    valid_to: datetime.datetime | None = None
    self_signed: bool = False
    fingerprint: str = ""                  # SHA-256, hex
    path: str = ""                         # the .pfx (own) or .cer
    extra: dict = field(default_factory=dict)

    @property
    def expired(self) -> bool:
        return bool(self.valid_to and self.valid_to < datetime.datetime.now(datetime.timezone.utc))

    def line(self) -> str:
        who = self.name + (f" <{self.email}>" if self.email else "") + (f", {self.org}" if self.org else "")
        until = f"valid until {self.valid_to:%d %b %Y}" if self.valid_to else ""
        by = "self-made" if self.self_signed else (f"from {self.issuer}" if self.issuer else "")
        return " · ".join(x for x in (who, by, ("EXPIRED – " + until) if self.expired else until) if x)


def _attr(name, oid) -> str:
    try:
        vals = name.get_attributes_for_oid(oid)
        return vals[0].value if vals else ""
    except Exception:  # noqa: BLE001
        return ""


def info_from_cert(cert, path: str = "") -> CertInfo:
    """cert: a cryptography x509.Certificate (or DER bytes)."""
    from cryptography import x509
    from cryptography.hazmat.primitives import hashes
    from cryptography.x509.oid import NameOID
    if isinstance(cert, (bytes, bytearray)):
        cert = x509.load_der_x509_certificate(bytes(cert))
    s, i = cert.subject, cert.issuer
    name = _attr(s, NameOID.COMMON_NAME) or s.rfc4514_string()
    email = _attr(s, NameOID.EMAIL_ADDRESS)
    if not email:
        try:
            san = cert.extensions.get_extension_for_class(x509.SubjectAlternativeName).value
            email = (san.get_values_for_type(x509.RFC822Name) or [""])[0]
        except Exception:  # noqa: BLE001
            pass
    return CertInfo(name=name, email=email, org=_attr(s, NameOID.ORGANIZATION_NAME),
                    issuer=_attr(i, NameOID.ORGANIZATION_NAME) or _attr(i, NameOID.COMMON_NAME),
                    valid_from=cert.not_valid_before_utc, valid_to=cert.not_valid_after_utc,
                    self_signed=s == i, fingerprint=cert.fingerprint(hashes.SHA256()).hex(), path=path)


def make_certificate(name: str, password: str, email: str = "", org: str = "", country: str = "IN",
                     years: int = 5, folder: str = "") -> str:
    """A self-made signing certificate: RSA 2048, SHA-256, for signing documents. Saved as `<name>.pfx`
    (protected by `password`) and `<name>.cer` (the public part – send it to people who should trust your
    signatures). Returns the .pfx path."""
    _need()
    from cryptography import x509
    from cryptography.hazmat.primitives import hashes, serialization
    from cryptography.hazmat.primitives.asymmetric import rsa
    from cryptography.hazmat.primitives.serialization import pkcs12
    from cryptography.x509.oid import ExtendedKeyUsageOID, NameOID, ObjectIdentifier
    name = (name or "").strip()
    if not name:
        raise PdfError("Type your name – it is what people see as the signer")
    if len(password or "") < 6:
        raise PdfError("Choose a password of at least 6 characters – it protects the certificate")
    if country and not re.fullmatch(r"[A-Za-z]{2}", country):
        raise PdfError("Country: two letters, like IN")
    attrs = [x509.NameAttribute(NameOID.COMMON_NAME, name[:64])]
    if org.strip():
        attrs.append(x509.NameAttribute(NameOID.ORGANIZATION_NAME, org.strip()[:64]))
    if country:
        attrs.append(x509.NameAttribute(NameOID.COUNTRY_NAME, country.upper()))
    if email.strip():
        attrs.append(x509.NameAttribute(NameOID.EMAIL_ADDRESS, email.strip()[:128]))
    subject = x509.Name(attrs)
    key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    now = datetime.datetime.now(datetime.timezone.utc)
    b = (x509.CertificateBuilder().subject_name(subject).issuer_name(subject).public_key(key.public_key())
         .serial_number(x509.random_serial_number()).not_valid_before(now - datetime.timedelta(minutes=5))
         .not_valid_after(now + datetime.timedelta(days=365 * max(1, min(20, years))))
         .add_extension(x509.BasicConstraints(ca=False, path_length=None), critical=True)
         .add_extension(x509.KeyUsage(digital_signature=True, content_commitment=True, key_encipherment=False,
                                      data_encipherment=False, key_agreement=False, key_cert_sign=False,
                                      crl_sign=False, encipher_only=False, decipher_only=False), critical=True)
         .add_extension(x509.ExtendedKeyUsage([ExtendedKeyUsageOID.EMAIL_PROTECTION,
                                               ObjectIdentifier("1.3.6.1.4.1.311.10.3.12")]),  # document signing
                        critical=False)
         .add_extension(x509.SubjectKeyIdentifier.from_public_key(key.public_key()), critical=False))
    if email.strip():
        b = b.add_extension(x509.SubjectAlternativeName([x509.RFC822Name(email.strip())]), critical=False)
    cert = b.sign(key, hashes.SHA256())
    folder = folder or certs_dir()
    os.makedirs(folder, exist_ok=True)
    base = re.sub(r'[<>:"/\\|?*\x00-\x1f]+', " ", name).strip(" .")[:60] or "certificate"
    pfx = os.path.join(folder, f"{base}.pfx")
    n = 2
    while os.path.exists(pfx):
        pfx = os.path.join(folder, f"{base} ({n}).pfx")
        n += 1
    data = pkcs12.serialize_key_and_certificates(name.encode("utf-8")[:64], key, cert, None,
                                                 serialization.BestAvailableEncryption(password.encode("utf-8")))
    with open(pfx + ".part", "wb") as f:
        f.write(data)
    os.replace(pfx + ".part", pfx)
    with open(os.path.splitext(pfx)[0] + ".cer", "wb") as f:
        f.write(cert.public_bytes(serialization.Encoding.DER))
    return pfx


def my_certificates(folder: str = "") -> list[CertInfo]:
    """The .pfx files made or added here (their names from the .cer next to them – no password needed)."""
    folder = folder or certs_dir()
    out = []
    for pfx in sorted(glob.glob(os.path.join(folder, "*.pfx")) + glob.glob(os.path.join(folder, "*.p12"))):
        cer = os.path.splitext(pfx)[0] + ".cer"
        try:
            info = info_from_cert(open(cer, "rb").read(), pfx) if os.path.exists(cer) else \
                CertInfo(name=os.path.splitext(os.path.basename(pfx))[0], path=pfx)
        except Exception:  # noqa: BLE001
            info = CertInfo(name=os.path.splitext(os.path.basename(pfx))[0], path=pfx)
        out.append(info)
    return out


def open_pfx(path: str, password: str):
    """(private key, certificate, other certificates) – PdfError for a wrong password or a damaged file."""
    _need()
    from cryptography.hazmat.primitives.serialization import pkcs12
    try:
        data = open(path, "rb").read()
    except OSError as e:
        raise PdfError(f"Can't read {os.path.basename(path)}: {e.strerror or e}") from None
    try:
        key, cert, more = pkcs12.load_key_and_certificates(data, (password or "").encode("utf-8") or None)
    except ValueError:
        raise PdfError("Wrong password for this certificate (or it isn't a .pfx / .p12 file)") from None
    if key is None or cert is None:
        raise PdfError("This file has no private key – it can check signatures but not sign")
    return key, cert, more or []


def add_certificate(path: str, password: str, folder: str = "") -> str:
    """Copy a .pfx into the app's certificates (after checking its password) – with its .cer for the name."""
    from cryptography.hazmat.primitives import serialization
    _key, cert, _more = open_pfx(path, password)
    folder = folder or certs_dir()
    dest = os.path.join(folder, os.path.basename(path))
    if os.path.abspath(dest) != os.path.abspath(path):
        base, ext = os.path.splitext(dest)
        n = 2
        while os.path.exists(dest):
            dest = f"{base} ({n}){ext}"
            n += 1
        shutil.copyfile(path, dest)
    with open(os.path.splitext(dest)[0] + ".cer", "wb") as f:
        f.write(cert.public_bytes(serialization.Encoding.DER))
    return dest


def trust_certificate(cer_path: str, folder: str = "") -> CertInfo:
    """Trust someone's certificate (their .cer / .crt / .pem): signatures made with it show as trusted here."""
    from cryptography import x509
    from cryptography.hazmat.primitives import serialization
    data = open(cer_path, "rb").read()
    try:
        cert = x509.load_pem_x509_certificate(data) if b"-----BEGIN" in data else x509.load_der_x509_certificate(data)
    except ValueError:
        raise PdfError("That isn't a certificate file (.cer, .crt or .pem)") from None
    info = info_from_cert(cert)
    d = os.path.join(folder or certs_dir(), "trusted")
    os.makedirs(d, exist_ok=True)
    dest = os.path.join(d, info.fingerprint[:16] + ".cer")
    with open(dest, "wb") as f:
        f.write(cert.public_bytes(serialization.Encoding.DER))
    info.path = dest
    return info


def trusted_extra(folder: str = "") -> list:
    """asn1crypto certificates trusted here: your own (.cer next to your .pfx) and the ones you added."""
    from asn1crypto import pem, x509 as ax
    folder = folder or certs_dir()
    out = []
    for p in glob.glob(os.path.join(folder, "*.cer")) + glob.glob(os.path.join(folder, "trusted", "*.cer")):
        try:
            data = open(p, "rb").read()
            if pem.detect(data):
                _t, _h, data = pem.unarmor(data)
            out.append(ax.Certificate.load(data))
        except Exception:  # noqa: BLE001
            continue
    return out


# ------------------------------------------------------------------------------------------------- USB tokens
def find_token_drivers() -> list[tuple[str, str]]:
    """Token drivers installed on this PC: [(name, path)]."""
    out = []
    roots = [os.environ.get("SystemRoot", r"C:\Windows") + r"\System32", os.environ.get("SystemRoot", r"C:\Windows")
             + r"\SysWOW64"] if os.name == "nt" else ["/usr/lib", "/usr/lib/x86_64-linux-gnu", "/usr/local/lib"]
    for label, fname in KNOWN_TOKEN_DRIVERS:
        for r in roots:
            p = os.path.join(r, fname)
            if os.path.isfile(p):
                out.append((label, p))
                break
    extra = os.environ.get("UDP_PKCS11_LIB", "")
    if extra and os.path.isfile(extra):
        out.insert(0, ("PKCS#11 driver", extra))
    return out


@dataclass
class TokenCert:
    token: str
    label: str
    cert_id: str                  # hex
    info: CertInfo


def token_certificates(lib: str) -> list[TokenCert]:
    """The certificates on the tokens that are plugged in (readable without the PIN)."""
    _need()
    try:
        import pkcs11
        from pkcs11 import Attribute, ObjectClass
    except ImportError:
        raise PdfError("USB tokens need the python-pkcs11 package – run setup.bat again") from None
    try:
        lp = pkcs11.lib(lib)
        slots = lp.get_slots(token_present=True)
    except Exception as e:  # noqa: BLE001
        raise PdfError(f"The token driver didn't start ({os.path.basename(lib)}): {e}") from None
    if not slots:
        raise PdfError("No token found – plug it in (and wait until Windows has set it up)")
    out = []
    for slot in slots:
        try:
            tok = slot.get_token()
            with tok.open() as s:
                for obj in s.get_objects({Attribute.CLASS: ObjectClass.CERTIFICATE}):
                    try:
                        der = obj[Attribute.VALUE]
                        cid = bytes(obj[Attribute.ID] or b"").hex()
                        label = obj[Attribute.LABEL] or ""
                    except Exception:  # noqa: BLE001
                        continue
                    info = info_from_cert(der)
                    out.append(TokenCert(tok.label.strip(), label, cid, info))
        except Exception as e:  # noqa: BLE001
            log.info("token slot unreadable: %s", e)
    return out


# --------------------------------------------------------------------------------------------------- the look
def signature_look(path: str, size: tuple[float, float], name: str, when: datetime.datetime, reason: str = "",
                   location: str = "", picture: str = "", org: str = "") -> str:
    """The visible part of the signature as a one-page PDF (PyMuPDF – any script): a picture of a handwritten
    signature on the left (if given), and "Digitally signed by …" with the date, reason and place."""
    w, h = size
    doc = fitz.open()
    page = doc.new_page(width=w, height=h)
    page.draw_rect(page.rect + (0.5, 0.5, -0.5, -0.5), color=(0.25, 0.42, 0.75), width=0.8)
    text_box = fitz.Rect(4, 3, w - 4, h - 3)
    if picture and os.path.isfile(picture):
        pic = fitz.Rect(4, 3, min(w * 0.45, 4 + h * 2.6), h - 3)
        try:
            page.insert_image(pic, filename=picture, keep_proportion=True)
            text_box.x0 = pic.x1 + 4
        except Exception:  # noqa: BLE001
            pass
    import html
    lines = [f"<b>{html.escape(name)}</b>"]
    if org:
        lines.append(html.escape(org))
    lines.append("Digitally signed " + html.escape(when.strftime("%d %b %Y, %H:%M")))
    if reason:
        lines.append("Reason: " + html.escape(reason))
    if location:
        lines.append("Place: " + html.escape(location))
    size_px = max(5.0, min(11.0, h / (len(lines) * 1.35)))
    page.insert_htmlbox(text_box, f"<div style='font-family:sans-serif;font-size:{size_px}px;line-height:1.25;"
                                  f"color:#1d2b4f'>{'<br>'.join(lines)}</div>", scale_low=0.4)
    doc.save(path)
    doc.close()
    return path


# ------------------------------------------------------------------------------------------------------ signing
def signed_count(path: str, password: str = "") -> int:
    """How many signatures the file has (0 if none) – without checking them."""
    try:
        doc = fitz.open(path)
        if doc.needs_pass:
            doc.authenticate(password)
        n = sum(1 for p in doc for w in p.widgets() if w.field_type == fitz.PDF_WIDGET_TYPE_SIGNATURE
                and doc.xref_get_key(w.xref, "V")[0] != "null")
        doc.close()
        return n
    except Exception:  # noqa: BLE001
        return 0


def empty_signature_fields(path: str, password: str = "") -> list[tuple[str, int, tuple]]:
    """Places to sign the form already has: [(name, page, rect)]."""
    doc = fitz.open(path)
    try:
        if doc.needs_pass:
            doc.authenticate(password)
        out = []
        for p in doc:
            for w in p.widgets():
                if w.field_type == fitz.PDF_WIDGET_TYPE_SIGNATURE and doc.xref_get_key(w.xref, "V")[0] == "null":
                    out.append((w.field_name, p.number, tuple(w.rect)))
        return out
    finally:
        doc.close()


def _signer(spec: dict):
    """spec: {"kind": "pfx", "path", "password"} or {"kind": "pkcs11", "lib", "token", "cert_id", "pin"}.
    Returns (signer, cleanup, CertInfo)."""
    from pyhanko.sign import signers
    if spec.get("kind") == "pkcs11":
        from pyhanko.config.pkcs11 import TokenCriteria
        from pyhanko.sign import pkcs11 as p11
        try:
            sess = p11.open_pkcs11_session(spec["lib"], token_criteria=TokenCriteria(label=spec.get("token") or None),
                                           user_pin=spec.get("pin") or "")
        except Exception as e:  # noqa: BLE001
            msg = str(e) or e.__class__.__name__
            if "PinIncorrect" in e.__class__.__name__ or "PIN" in msg.upper():
                raise PdfError("Wrong PIN for the token (careful – too many wrong PINs lock it)") from None
            raise PdfError(f"The token didn't open: {msg}") from None
        cid = bytes.fromhex(spec["cert_id"]) if spec.get("cert_id") else None
        s = p11.PKCS11Signer(sess, cert_id=cid, key_id=cid, cert_label=None if cid else spec.get("label"),
                             key_label=None if cid else spec.get("label"))
        return s, sess.close, None
    key, cert, more = open_pfx(spec["path"], spec.get("password", ""))
    from asn1crypto import keys as akeys, x509 as ax
    from cryptography.hazmat.primitives import serialization
    from pyhanko_certvalidator.registry import SimpleCertificateStore
    der_key = key.private_bytes(serialization.Encoding.DER, serialization.PrivateFormat.PKCS8,
                                serialization.NoEncryption())
    acert = ax.Certificate.load(cert.public_bytes(serialization.Encoding.DER))
    chain = [ax.Certificate.load(c.public_bytes(serialization.Encoding.DER)) for c in more]
    s = signers.SimpleSigner(signing_cert=acert, signing_key=akeys.PrivateKeyInfo.load(der_key),
                             cert_registry=SimpleCertificateStore.from_certs([acert, *chain]))
    return s, (lambda: None), info_from_cert(cert)


def _pdf_box(path: str, pno: int, rect, password: str = "") -> tuple[tuple, tuple[float, float]]:
    """A box on the page as seen (PyMuPDF coordinates) → PDF user space (x0, y0, x1, y1) for pyHanko, and its size."""
    doc = fitz.open(path)
    try:
        if doc.needs_pass:
            doc.authenticate(password)
        page = doc[pno]
        r = fitz.Rect(rect)
        if page.rotation:
            r = (r * page.derotation_matrix).normalize()
        pr = (r * page.transformation_matrix).normalize()
        return (pr.x0, pr.y0, pr.x1, pr.y1), (r.width, r.height)
    finally:
        doc.close()


def sign(path: str, out: str, signer: dict, page: int = 0, rect=None, field_name: str = "", reason: str = "",
         location: str = "", contact: str = "", picture: str = "", visible: bool = True, lock: str = "",
         timestamp_url: str = "", password: str = "", shown_name: str = "") -> dict:
    """Sign `path` into `out`. `rect` = where the stamp goes (as seen on the page), or `field_name` = an empty
    signature place the form already has. lock: "" | "forms" (only filling in allowed afterwards) | "all".
    Returns {"out", "signer", "time"}."""
    _need()
    from pyhanko import stamp
    from pyhanko.pdf_utils.incremental_writer import IncrementalPdfFileWriter
    from pyhanko.sign import fields, signers
    if os.path.abspath(path) == os.path.abspath(out):
        raise PdfError("Save the signed copy under a new name")
    if lock and signed_count(path, password):
        raise PdfError("This PDF is already signed – only the first signature can lock it. Sign without locking.")
    try:
        import tzlocal
        tzlocal.get_localzone()
    except Exception:  # noqa: BLE001  (a PC without time-zone data: sign in UTC rather than fail)
        os.environ["TZ"] = "UTC"
    s, cleanup, info = _signer(signer)
    tmp = tempfile.mkdtemp(prefix="udp_sign_")
    unlocked = False
    try:
        path, unlocked = _unlocked_copy(path, password, tmp)
        if info is None:                                     # (a token: the certificate it signs with)
            try:
                info = info_from_cert(s.signing_cert.dump())
            except Exception:  # noqa: BLE001
                info = CertInfo(name="")
        if info.expired:
            raise PdfError(f"This certificate expired on {info.valid_to:%d %b %Y} – signatures made with it "
                           "aren't valid")
        if unlocked:
            password = ""
        existing = {n: (p, r) for n, p, r in empty_signature_fields(path, password)}
        name = field_name or _new_field_name(path, password)
        spec = None
        style = None
        when = datetime.datetime.now().astimezone()
        if field_name and field_name in existing:
            pno, r = existing[field_name]
            box, size = _pdf_box(path, pno, r, password)
        elif visible and rect is not None:
            if is_locked(path, password):
                raise PdfError("The first signer locked this PDF: a new stamp on the page would count as a change. "
                               "Use one of its own signature places, or sign without a visible stamp.")
            box, size = _pdf_box(path, page, rect, password)
            spec = fields.SigFieldSpec(name, on_page=page, box=box)
        else:
            size = None
            spec = fields.SigFieldSpec(name, on_page=page)          # (invisible: no box)
        if visible and size:
            look = signature_look(os.path.join(tmp, "look.pdf"), size, shown_name or info.name, when, reason,
                                  location, picture, info.org)
            style = stamp.StaticStampStyle.from_pdf_file(look, border_width=0)
        meta_kw = dict(field_name=name, reason=reason or None, location=location or None,
                       contact_info=contact or None, name=shown_name or None)
        if lock:
            meta_kw.update(certify=True, docmdp_permissions=fields.MDPPerm.NO_CHANGES if lock == "all"
                           else fields.MDPPerm.FILL_FORMS)
        meta = signers.PdfSignatureMetadata(**meta_kw)
        stamper = None
        if timestamp_url:
            from pyhanko.sign.timestamps import HTTPTimeStamper
            stamper = HTTPTimeStamper(timestamp_url, timeout=20)
        part = out + ".part"
        try:
            with open(path, "rb") as inf:
                w = IncrementalPdfFileWriter(inf, strict=False)
                if w.security_handler is not None:
                    try:
                        w.encrypt(password or "")
                    except Exception:  # noqa: BLE001
                        raise PdfError("This PDF is password-protected – type its password") from None
                ps = signers.PdfSigner(meta, signer=s, timestamper=stamper, stamp_style=style, new_field_spec=spec)
                with open(part, "wb") as outf:
                    ps.sign_pdf(w, output=outf, existing_fields_only=bool(field_name and field_name in existing))
            os.replace(part, out)
        except PdfError:
            raise
        except Exception as e:  # noqa: BLE001
            msg = str(e) or e.__class__.__name__
            if "timestamp" in msg.lower() or "aiohttp" in msg.lower() or "Timeout" in e.__class__.__name__:
                raise PdfError(f"The time-stamp server didn't answer ({timestamp_url}) – try again, or sign "
                               "without a time stamp") from None
            raise PdfError(f"Signing didn't work: {msg}") from None
        finally:
            if os.path.exists(part):
                os.remove(part)
        return {"out": out, "signer": info.name, "time": when.isoformat(timespec="seconds"),
                "protection_removed": unlocked}
    finally:
        try:
            cleanup()
        except Exception:  # noqa: BLE001
            pass
        shutil.rmtree(tmp, ignore_errors=True)


def is_locked(path: str, password: str = "") -> bool:
    """The first signature certified the document (only filling in / further signatures allowed)."""
    try:
        doc = fitz.open(path)
        if doc.needs_pass:
            doc.authenticate(password)
        kind, val = doc.xref_get_key(doc.pdf_catalog(), "Perms/DocMDP")
        doc.close()
        return kind not in ("null", "")
    except Exception:  # noqa: BLE001
        return False


def _unlocked_copy(path: str, password: str, tmp: str) -> tuple[str, bool]:
    """A password-protected PDF is signed as an unprotected copy: the signature covers the file's exact bytes, so it
    can't be protected afterwards, and pyHanko can't add to the way MuPDF and some programs write the protection.
    Removing it needs the right to change the file (the owner password when the author restricted that)."""
    doc = fitz.open(path)
    try:
        enc = bool(doc.needs_pass or (doc.metadata or {}).get("encryption"))
    finally:
        doc.close()
    if not enc:
        return path, False
    if signed_count(path, password):
        raise PdfError("This PDF is password-protected and already signed – another signature can't be added "
                       "without breaking the first one here")
    from .pdf_tools import open_pdf
    d = open_pdf(path, password, need="modify")
    try:
        p = os.path.join(tmp, "unlocked.pdf")
        d.save(p, encryption=fitz.PDF_ENCRYPT_NONE, garbage=3, deflate=True)
        return p, True
    finally:
        d.close()


def _new_field_name(path: str, password: str = "") -> str:
    try:
        doc = fitz.open(path)
        if doc.needs_pass:
            doc.authenticate(password)
        have = {w.field_name for p in doc for w in p.widgets()}
        doc.close()
    except Exception:  # noqa: BLE001
        have = set()
    n = 1
    while f"Signature{n}" in have:
        n += 1
    return f"Signature{n}"


# ----------------------------------------------------------------------------------------------------- checking
@dataclass
class SigCheck:
    field: str
    signer: str
    email: str = ""
    org: str = ""
    issuer: str = ""
    when: str = ""                 # as the signer's PC said (or the time stamp)
    timestamped: bool = False
    intact: bool = False           # the signed bytes weren't changed
    whole: bool = False            # nothing at all was added after signing
    changes: str = ""              # what was added after it, in words
    trusted: bool = False
    self_signed: bool = False
    expired_now: bool = False
    reason: str = ""
    location: str = ""
    page: int = -1

    @property
    def verdict(self) -> str:
        if not self.intact:
            return "bad"
        if self.changes == "other":
            return "changed"
        return "ok" if self.trusted else "unknown"

    def summary(self) -> str:
        who = self.signer + (f" ({self.org})" if self.org else "")
        if not self.intact:
            return f"✗ Signed by {who} – the document was CHANGED after signing; this signature isn't valid."
        what = {"": "", "none": "", "forms": " Later, it was signed again or form fields were filled in (allowed).",
                "annotations": " Later, comments were added (allowed).",
                "signatures": " Later, it was signed again.",
                "other": " ⚠ Later, the content was changed – check the earlier version."}.get(self.changes, "")
        trust = ("the certificate is trusted" if self.trusted else
                 "the certificate is self-made – trust it only if you know it is theirs" if self.self_signed else
                 "the certificate isn't from an authority this PC trusts")
        return f"✓ Signed by {who} on {self.when} – unchanged since; {trust}.{what}"


def verify(path: str, password: str = "") -> list[SigCheck]:
    """Every signature in the file, checked offline."""
    _need()
    from pyhanko.pdf_utils.reader import PdfFileReader
    from pyhanko.sign.diff_analysis import ModificationLevel
    from pyhanko.sign.validation import validate_pdf_signature
    from pyhanko_certvalidator import ValidationContext
    out = []
    try:
        f = open(path, "rb")
    except OSError as e:
        raise PdfError(f"Can't read {os.path.basename(path)}: {e.strerror or e}") from None
    with f:
        try:
            r = PdfFileReader(f, strict=False)
            if r.encrypted:
                r.decrypt(password or "")
            sigs = list(r.embedded_signatures)
        except Exception as e:  # noqa: BLE001
            raise PdfError(f"Can't read the signatures: {e}") from None
        extra = trusted_extra()
        for sig in sigs:
            try:
                vc = ValidationContext(allow_fetching=False, extra_trust_roots=extra)
                st = validate_pdf_signature(sig, vc)
            except Exception as e:  # noqa: BLE001
                log.info("signature check failed: %s", e)
                out.append(SigCheck(field=str(sig.field_name or ""), signer="(unreadable signature)"))
                continue
            cert = st.signing_cert
            try:
                info = info_from_cert(cert.dump())
            except Exception:  # noqa: BLE001
                info = CertInfo(name=cert.subject.human_friendly)
            ml = getattr(st, "modification_level", None)
            changes = {None: "", ModificationLevel.NONE: "none", ModificationLevel.LTA_UPDATES: "none",
                       ModificationLevel.FORM_FILLING: "forms", ModificationLevel.ANNOTATIONS: "annotations",
                       ModificationLevel.OTHER: "other"}.get(ml, "")
            ts = getattr(st, "timestamp_validity", None)
            when_dt = (ts.timestamp if ts is not None else None) or st.signer_reported_dt
            sd = sig.sig_object
            out.append(SigCheck(          # (plain str() everywhere: pyHanko's strings keep the open file)
                field=str(sig.field_name or ""), signer=str(info.name), email=str(info.email), org=str(info.org),
                issuer=str(info.issuer),
                when=when_dt.astimezone().strftime("%d %b %Y, %H:%M") if when_dt else "?", timestamped=ts is not None,
                intact=bool(st.intact and st.valid), whole=str(st.coverage).endswith("ENTIRE_FILE"),
                changes=changes, trusted=bool(st.trusted), self_signed=info.self_signed, expired_now=info.expired,
                reason=str(sd.get("/Reason", "") or ""), location=str(sd.get("/Location", "") or "")))
    return out
