# Known test failures (updated 1 Jan 2027)

`run_tests.bat` reads **`known_failures.txt`** (one test per line) and says **NO NEW FAILURES** when only these tests
fail. A test that is not in the list and fails is NEW: look at it before a release (saving with `checkpoint.bat` is fine). When one of these is fixed, delete its line
from `known_failures.txt` and its row here. Never add a line to hide a failure nobody has looked at.
(27 Dec 2026: a test that fails by chance may stand here for two weeks, with the reason and the date - AGENTS.md section 3.)

## Too slow on his PC - to settle by 15 Jan 2027 (with the owner's yes of 1 Jan 2027, 08:18)
Nothing breaks in these five; the window doesn't answer for a moment, longer than the limit. They are NOT by chance: they failed in most runs of
31 Dec and 1 Jan, each time at another place of the code. The cause is not known yet (`_checks\p14\jitter.txt` measures the PC itself beside them).
- **test_phase140 test_pages_are_made_and_opened_without_a_pause**: 180-380 ms, limit 150 (another page each time).
- **test_phase140 test_a_scan_opens_and_can_be_used_while_it_is_searched**: 550-700 ms, limit 450; once the next page, 316 ms, limit 150.
- **test_phase140 test_many_links_are_added_at_once**: 561 ms once, limit 450; passed in the other runs of that day.
- **test_phase143 test_a_library_of_600_books_opens_and_closes_a_book_at_once**: 190-900 ms, limit 150.
- **test_phase143 test_all_books_shows_at_once_and_the_covers_follow**: 202 ms once, limit 150; passed in the other runs.

## By chance (AGENTS.md section 3) - to settle by 13 Jan 2027
- **test_drop_anywhere test_a_picture_dropped_on_the_open_pdf_goes_on_the_page**: failed once on his PC (30 Dec 2026, 09:30: the photo was not on the
  page after 20 s), passed there before it, 6 of 6 alone and 3 of 3 in the whole file after it. Cause not known. `_checks\drop_file.bat` writes down every step.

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

## Fixed in Phase 137 - taken off the list (if one fails again it shows as NEW, on purpose)
- **Files still open when deleted or moved** (real app bug): test_phase58 (3), test_phase59 test_the_screen. The Editor's readers opened files so that
  Windows refused to delete them; now they are opened shareable and let go first. Passed on his PC three times on 24 Dec 2026.

## Fixed in Phase 132 - taken off the list (if one fails again it shows as NEW, on purpose)
- **A % sign in the text on a video failed the whole job** (real app bug): test_video_tools test_crop_rotate_speed_text. FFmpeg read "50% off!" as
  a code of its own; since FFmpeg 7 / 8 that ends the job, FFmpeg 6 left the rest of the text out. Now the text is written as typed.
- **Test mistakes, corrected with the owner's yes of 25 Dec 2026 (the app was right):** test_phase66 click rings (the test wrote the file's path into the
  filter without quotes - the app has them); test_phase74 (2) (the test expected Linux' file names, without ".exe"); test_phase102 (since Phase 107 the list also
  asks Project Gutenberg - the test reached the real internet: 12 + 12 books); test_phase96 (5) (looked for "Arial.ttf", Windows has "arial.ttf" - the page
  was drawn with 10-pixel letters); test_video_tools recorder (limit 4.0 s; 0.8 s start + 2.5 s + the half second FFmpeg starts a pretend source ahead).

## Fixed in Phase 132, second round (25 Dec 2026, after his run) - the app was changed, not the tests
- **Spaces left out after a full stop or comma by PaddleOCR** (real app bug): test_phase75. The picture's own word gaps decide now; his picture 56 -> 60 of 60 words.
- **The window asked the disk every few seconds, also with no PDF open** (real app bug): test_phase92 a_frozen_window.
- **The Player took 1.19 s to open**: test_phase92 pages_are_made_in_idle_time. Its parts load in the background since Phase 132; 0.08 s on his PC, passed in his run of 25 Dec 13:06.
- test_player_keys_tv test_video_editor_preview: failed in one full run long ago, passed in every run since. Off the list, so it shows as NEW if it comes back.

## Left
None. `known_failures.txt` must never be an empty file (findstr would then call every failure a known one): one line that matches nothing stays in it.
