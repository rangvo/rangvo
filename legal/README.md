# Licence texts shipped with the app (Phase 37)

`scripts/collect_licenses.py` copies these into the built app's `licenses\texts\` folder, for the parts whose
package doesn't bring its own licence file:

| File | Used by |
|---|---|
| `GPL-2.0.txt` | gallery-dl (separate program), the GPL-2.0 option of other parts |
| `GPL-3.0.txt` | FFmpeg, libmpv (GPL-2.0-or-later), PySide6 / Qt (the LGPL-3.0 builds on it) |
| `LGPL-3.0.txt` | PySide6, shiboken6, Qt |
| `LGPL-2.1.txt` | 7-Zip's 7zr.exe, python-mpv's LGPL option |
| `libtorrent-LICENSE.txt` | libtorrent (BSD-3-Clause; the wheel ships no licence file – copied from arvidn/libtorrent, branch RC_2_1) |
| `ctranslate2-LICENSE.txt` | CTranslate2 (MIT, © 2019 SYSTRAN – the Whisper engine of Phase 56; the wheel ships no licence file) |
| `onnxruntime-LICENSE.txt` | ONNX Runtime (MIT, © Microsoft Corporation – voice detection and the handwriting reader) |
| `Apache-2.0.txt` | tokenizers (Hugging Face), flatbuffers (Google) and RapidOCR – Apache-2.0, the full licence text |
| `primp-LICENSE.txt` | primp (MIT, © 2024 deedy5 – used by the DuckDuckGo search; copied from its source package) |
| `yt-dlp-UNLICENSE.txt` | yt-dlp (The Unlicense – public domain; copied from its source package) |
| `antlr4-LICENSE.txt` | ANTLR 4 Python runtime (BSD-3-Clause, © The ANTLR Project – a part RapidOCR's settings reader uses) |
| `GPL-3.0.txt` (again) | espeakng-loader – it states no licence of its own; it ships espeak-ng, which is GPL-3.0 |

The app's own licence is `../LICENSE` (GNU AGPL-3.0, verbatim).
