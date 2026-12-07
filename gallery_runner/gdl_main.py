# SPDX-License-Identifier: GPL-2.0-or-later
"""gallery-dl as a program of its own, next to Rangvo (Phase 37).

gallery-dl is licensed "GPL-2.0 only", which can't be combined into one program with the app (AGPL-3.0, because of
PyMuPDF). So the app never loads gallery-dl: it starts this small separate program and talks to it only through
the command line and its printed output – two programs shipped side by side ("aggregate"). This file is therefore
licensed GPL-2.0-or-later, like the program it starts, and is built into its own gallery-dl.exe (build_exe.bat).

    gdl_main.py <gallery-dl arguments>   – exactly gallery-dl's own command line
    gdl_main.py --udp-patterns           – prints {"version", "patterns": [[category, regex, flags], …]} as JSON: the
                                           app keeps it to recognise gallery links without loading gallery-dl
                                           (generic modules are included; the app skips links they take)
    gdl_main.py --udp-version            – prints gallery-dl's version

UDP_GDL_WHEEL (optional): a newer gallery-dl wheel downloaded by "Update gallery-dl" (checked by the app against
PyPI's SHA-256 before it is used); it is put first on the import path, so that version runs instead of the built-in
one."""
import json
import os
import sys


def _utf8():
    for stream in (sys.stdout, sys.stderr):
        try:
            stream.reconfigure(encoding="utf-8", errors="replace")
        except (AttributeError, ValueError):
            pass


def main() -> int:
    _utf8()
    wheel = os.environ.get("UDP_GDL_WHEEL", "")
    if wheel and os.path.isfile(wheel):
        sys.path.insert(0, wheel)
    args = sys.argv[1:]
    if args[:1] == ["--udp-version"]:
        from gallery_dl import version
        print(version.__version__)
        return 0
    if args[:1] == ["--udp-patterns"]:
        from gallery_dl import extractor, version
        # in the order gallery-dl itself tries them (the first match wins – also when it is a generic module)
        classes = list(extractor._list_classes()) if hasattr(extractor, "_list_classes") else extractor.extractors()
        pats = []
        for cls in classes:
            p = cls.pattern
            pats.append([cls.category, getattr(p, "pattern", str(p)), int(getattr(p, "flags", 0)) & 0x7E])
        print(json.dumps({"version": version.__version__, "patterns": pats}))
        return 0
    import gallery_dl
    return gallery_dl.main()


if __name__ == "__main__":
    sys.exit(main())
