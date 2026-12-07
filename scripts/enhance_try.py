"""Phase 108 – try the automatic enhancement on your own clips before the screens exist.

    G:\\Coding\\Rangvo\\desktop_app\\.venv\\Scripts\\python.exe scripts\\enhance_try.py <clip> <output folder> [source]

Prints what it found (kind, camera curve, noise), writes "<name> (enhanced).mp4" and "<name> (before-after).png"
(before on the left) into the output folder. [source] forces a curve: slog3, vlog, clog3, flog, flog2, nlog,
applelog, hlg, pq, generic or rec709. The original is never changed."""
import os
import sys
import time


def main(argv) -> int:
    sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
    from udp import venhance
    if len(argv) < 3:
        print(__doc__)
        return 2
    src, folder = argv[1], argv[2]
    opts = {"profile": argv[3]} if len(argv) > 3 else {}
    os.makedirs(folder, exist_ok=True)
    t = time.time()
    an = venhance.analyse(src)
    p = venhance.plan(an, opts)
    m = an["meta"]
    print(f"{os.path.basename(src)}: {m['width']}x{m['height']} {m['codec']} {m['bits']}-bit, "
          f"transfer '{m['transfer'] or '-'}', maker '{m['make'] or '-'}'")
    print(f"  kind {an['class']['kind']} ({', '.join(an['class']['why'])}) -> {p['profile_name']}")
    print(f"  noise luma {an['noise']['luma']:.2f}, colour {an['noise']['chroma']:.2f} -> as seen "
          f"{p['noise']['seen']} -> {p['noise']['level']} {p['noise']['filter'] or ''}")
    print(f"  exposure {p['exposure']:+.2f}, grade {p['grade'] or '-'}  ({time.time() - t:.1f} s to look)")
    name = os.path.splitext(os.path.basename(src))[0]
    try:
        import cv2
        import numpy as np
        before, after = venhance.preview(src, min(2.0, m["duration"] / 2), p, width=800)
        cv2.imwrite(os.path.join(folder, f"{name} (before-after).png"),
                    np.concatenate([before, after], 1)[:, :, ::-1])
    except (venhance.EnhanceError, OSError, ImportError) as e:      # (the picture is a help, not the point)
        print("  (no before-after picture:", e, ")")
    t = time.time()
    r = venhance.enhance(src, os.path.join(folder, f"{name} (enhanced).mp4"), p,
                         progress=lambda f: print(f"\r  {f * 100:5.1f} %", end="", flush=True))
    print()
    print("  done:", "; ".join(r["done"]), f"({time.time() - t:.1f} s)" + ("" if r["skipped"] else f" -> {r['out']}"))
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
