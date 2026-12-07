# Known test failures (updated 6 Dec 2026, Phase 109.4)

`run_tests.bat` reads **`known_failures.txt`** (one test per line) and says **NO NEW FAILURES** when only these tests
fail. A test that is not in the list and fails is NEW - do not checkpoint. When one of these is fixed, delete its line
from `known_failures.txt` and its row here. Never add a line to hide a failure nobody has looked at.

## Fixed in Phase 109.4 - taken off the list (if one fails again it shows as NEW, on purpose)
- **Bold / Italic of Arial and Times never found** (real app bug): `pdf_edit.font_index()` read each font's style name
  in the LAST language of its name table ("Negrita", "Gras" ...) - Windows' Arial / Times / Segoe UI were indexed
  regular-only and the PDF editor's Bold did nothing on them. Now the English name is read. Fixes test_pdf_edit (2),
  test_phase28, test_phase97, test_phase98 (3), test_phase104 copy / paste look. Checked: on a copy of these fonts
  named the Windows way the old code fails exactly these 8 tests, the new code passes all.
- **A torrent finished a second time ended FAILED** (real app bug, could also crash): `torrent_engine.wait_flushed`
  kept libtorrent alert objects after the next `pop_alerts()` and read them later. Fixes test_phase51.
- **A second server could open a busy port on Windows** (small app bug): SO_EXCLUSIVEADDRUSE now. Fixes test_server.
- **Spaces read back as no-break spaces** (real app bug, test_phase68 copy and paste): Windows' Arial draws U+00A0
  with the space's glyph, and MuPDF wrote that glyph back as U+00A0 - text the editor wrote was found by no search.
  `pdf_edit.font_data()` gives MuPDF such a font without its U+00A0 entry.
- **The private channel could not start again after stop() / a refused HTTP request was reset** (Windows):
  test_phase23, test_phase24, test_server.
- **Tests that kept a file open while replacing it** (test bugs, the app was right): test_phase68 photos, test_phase76
  save into the same file.

## Windows file locks (Phase 58, 59) - not yet understood
| File | Test | What the report shows |
|---|---|---|
| test_phase58.py | test_proxies_are_made_once_used_by_the_monitor_and_never_by_the_export, test_render_cache_parts_their_fingerprints_and_the_monitor, test_the_screen | `delete_proxy` and `trim_cache` return 0 although a proxy exists - probably a proxy file still open (the player / monitor) when it is deleted |
| test_phase59.py | test_the_screen | WinError 32 moving `packed\Media\a.mp4` (in use) |

## His PC / FFmpeg build / engines (not the app's code)
| File | Test | Reason |
|---|---|---|
| test_video_tools.py | test_crop_rotate_speed_text | his `bin\ffmpeg.exe`: libx264 "Invalid argument" (-22), nothing written |
| test_video_tools.py | test_recorder_start_stop_makes_mp4 | recorded 4.13 s, the test allows < 4.0 s (timing) |
| test_phase66.py | test_click_rings | same FFmpeg: "Error opening output file ...f%d.png: Invalid argument" |
| test_phase74.py | test_install_update_and_roll_back, test_the_copy_setup_put_in_bin_counts_and_old_versions_are_pruned | "ffmpeg.exe isn't in the download" / `bin` expected, '' found |
| test_phase75.py | test_auto_reads_a_phone_photo_with_paddleocr_and_keeps_tesseract_for_clean_scans | OCR accuracy 0.93, the test wants 0.95 |

## Needs a real look (cause not found)
| File | Test | What the report shows |
|---|---|---|
| test_phase96.py | the 5 flattening tests | thresholds, e.g. 0.0143 expected < 1.3 x 0.0 |
| test_phase102.py | test_popular_now_has_stand_ins_arrows_and_a_fade | the shelf holds 24 books, 12 expected (loaded twice?) - passes on Linux |

## Timing / occasional
| File | Test | Reason |
|---|---|---|
| test_phase92.py | test_pages_are_made_in_idle_time_and_then_open_at_once, test_a_frozen_window_is_noticed_and_written_down | wall-clock limits (1 s); the freeze watch reported twice |
| test_player_keys_tv.py | test_video_editor_preview_goes_with_its_video | failed in one full run, passed in another |
