"""31 Dec 2026: the release's name as it stands in file names – "0.9.1 Preview" in udp/__init__.py is 0.9.1-preview (build_exe.bat)."""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from udp import RELEASE  # noqa: E402

print(RELEASE.lower().replace(" ", "-"))
