"""Phase 63: every keyboard shortcut of the app outside the Player, in one place – and the short "how to use" tips
that used to fill the tools' screens.

Settings → Help & tips lists them all (with the Player's keys, `player_keys.py`). Keys marked changeable can be
given other keys there (two per action); the others are fixed (Delete, Esc, Enter, the arrow keys in lists – what
Windows itself means by them) and are only listed. Changes are stored in `Settings.app_keys` – only what differs from
the defaults – and are used by the windows when they are made (the main window's ones at once, the tools' ones the
next time the app starts). Keys are Qt's portable text ("Ctrl+N", "Shift+Del").
"""
from __future__ import annotations

from . import extra_tab

# (area id, name shown)
AREAS: list[tuple[str, str]] = [
    ("app", "Everywhere in the app"),
    ("downloads", "Downloads"),
    ("finder", "Find Files"),
    ("pdf", "PDF tools – Edit text & pictures"),
    ("pages", "PDF tools – the pages panel / Organise pages"),
    ("scan", "PDF tools – Scan & enhance"),
    ("pdfx", "PDF tools – Forms, Sign digitally, Batch"),
    ("reader", "Library – the reader"),
    ("editor", "Video & Audio – the editor"),
    # Phase 88: every page has its part (the explanations that were on the screens are here now)
    ("quick", "Video & Audio – Quick edit"),
    ("convert", "Video & Audio – Convert & batch tools"),
    ("pdftools", "PDF tools – Merge, Compress, Convert, OCR, Compare …"),
    ("grabber", "Link Grabber"),
    ("images", "Images"),
    ("library", "Library – your shelf"),
    ("settings", "Settings – what the options mean"),
]
_TAB = extra_tab.tab()                   # (31 Dec 2026: a page only some copies have)
if _TAB:
    AREAS.insert([a for a, _n in AREAS].index("library"), _TAB.NAV[1][0][:2])
AREA_NAMES = dict(AREAS)

# The pages from top to bottom of the menu: the nth has Ctrl+n (Phase 141, the owner: "the keyboard shortcuts are not in order").
# (page, action id, label) – the ids stay, so a key someone changed himself still opens the page he meant
PAGES: list[tuple[str, str, str]] = [
    ("downloads", "app.page1", "Go to Downloads"),
    ("grabber", "app.page2", "Go to Link Grabber"),
    ("search", "app.find_files", "Go to Find Files"),
    ("video", "app.page3", "Go to Video & Audio"),
    ("images", "app.page4", "Go to Images"),
    ("pdf", "app.page5", "Go to PDF Tools"),
    ("player", "app.page7", "Go to Player"),
    ("library", "app.page8", "Go to Library & Reader"),
]
if _TAB:
    PAGES.insert([p for p, _a, _l in PAGES].index("player"), (_TAB.NAV[1][0][0], *_TAB.ACTION))

# (action id, area, label, default keys, changeable)
ACTIONS: list[tuple[str, str, str, list[str], bool]] = [
    ("app.add", "app", "Add download (links from the clipboard)", ["Ctrl+N"], True),
    ("app.paste", "app", "Paste links (outside a text box: opens Add download)", ["Ctrl+V"], False),
    ("app.settings", "app", "Settings", ["Ctrl+,"], True),
    # (106.1: the labels are what you see in Settings – plain words, no developer notes)
    ("app.global_search", "app", "Find anything – a tool, an action or one of your files",
     ["Ctrl+K", "Ctrl+Shift+F"], True),
    ("app.screen_text", "app", "Copy text from the screen – drag a box around it (also anywhere in Windows, "
                               "see Settings → General)", ["Ctrl+Alt+T"], True),
    ("app.menu", "app", "Hide or show the side menu (hidden: point at the window's left edge)", ["Ctrl+\\"], True),
    *((a, "app", label, [f"Ctrl+{n}"], True) for n, (_p, a, label) in enumerate(PAGES, 1)),
    ("downloads.remove", "downloads", "Remove the selected downloads", ["Del"], False),
    ("downloads.search", "downloads", "Search the list", ["Ctrl+F"], True),
    ("downloads.open", "downloads", "Open the selected download (finished: the file; else start / pause)",
     ["Return"], False),
    ("finder.tick", "finder", "Tick / untick the selected results", ["Space"], False),
    ("finder.open", "finder", "Open the page about a result", ["Double-click"], False),
    ("pdf.undo", "pdf", "Undo", ["Ctrl+Z"], True),
    # 2.43.1 (the owner: "ctrl +F is not working for find and replace … figure out what … features … require
    # shortcuts and that mass people already know")
    ("pdf.find", "pdf", "Find & replace", ["Ctrl+F", "Ctrl+H"], True),
    ("pdf.save", "pdf", "Save", ["Ctrl+S"], True),
    ("pdf.save_as", "pdf", "Save as…", ["Ctrl+Shift+S"], True),
    ("pdf.open", "pdf", "Open a PDF (any PDF tool)", ["Ctrl+O"], True),
    ("pdf.close", "pdf", "Close the PDF", ["Ctrl+W"], True),
    ("pdf.mode_select", "pdf", "Select & edit – click text to type on the page", ["V"], True),
    ("pdf.mode_text", "pdf", "Add text – drag a box for it", ["T"], True),
    ("pdf.mode_picture", "pdf", "Add picture", ["P"], True),
    ("pdf.mode_erase", "pdf", "Erase area", ["E"], True),
    ("pdf.next_page", "pdf", "Next page (also in the other PDF tools)", ["PgDown"], True),
    ("pdf.prev_page", "pdf", "Previous page", ["PgUp"], True),
    ("pdf.first_page", "pdf", "First page", ["Ctrl+Home"], True),
    ("pdf.last_page", "pdf", "Last page", ["Ctrl+End"], True),
    ("pdf.goto_page", "pdf", "Go to a page (type its number)", ["Ctrl+G"], True),
    ("pdf.redo", "pdf", "Redo", ["Ctrl+Y", "Ctrl+Shift+Z"], True),
    ("pdf.zoom_in", "pdf", "Zoom in (also in OCR, Redact, Compare)", ["Ctrl+=", "Ctrl++"], True),
    ("pdf.zoom_out", "pdf", "Zoom out", ["Ctrl+-"], True),
    ("pdf.zoom_fit", "pdf", "Fit the width", ["Ctrl+0"], True),
    ("pdf.guides", "pdf", "Rulers and grid on the page (in centimetres)", ["Ctrl+R"], True),
    ("pdf.print", "pdf", "Print", ["Ctrl+P"], True),
    ("pdf.text_apply", "pdf", "Apply the text you typed (in a one-line box: Enter)", ["Ctrl+Return"], False),
    ("pdf.text_cancel", "pdf", "Cancel the text you typed", ["Esc"], False),
    ("pdf.text_bold", "pdf", "Bold – the selected words, or the whole text", ["Ctrl+B"], False),
    ("pdf.text_italic", "pdf", "Italic", ["Ctrl+I"], False),
    ("pdf.text_underline", "pdf", "Underline", ["Ctrl+U"], False),
    ("pdf.text_strike", "pdf", "Strikethrough", ["Ctrl+Shift+X"], False),
    ("pdf.copy_look", "pdf", "Copy look – the selected text's font, size, colour, bold, italic; then click the texts "
                             "that should get it (Esc stops)", ["Ctrl+Shift+C"], False),
    ("pdf.paste_look", "pdf", "Paste that look onto the selected text, or onto several text boxes (Shift + click) – "
                              "their boxes stay", ["Ctrl+Shift+V"], False),
    ("pdf.delete_picture", "pdf", "Delete what is selected – a text box (selected, not typing), a picture, a drawing, "
                                  "several things", ["Del"], False),
    ("pdf.edit_text", "pdf", "Change the words of the selected text box (or just start typing)", ["F2"], False),
    ("pdf.nudge", "pdf", "Move what is selected by 1 point (Shift: 10 points)", ["Left", "Right", "Up", "Down"],
     False),
    ("pdf.duplicate", "pdf", "Duplicate what is selected", ["Ctrl+D"], False),
    ("pdf.group", "pdf", "Group the selected things: one click then selects them all (with nothing selected: go to a page)",
     ["Ctrl+G"], False),
    ("pdf.ungroup", "pdf", "Ungroup them", ["Ctrl+Shift+G"], False),
    ("pdf.copy_object", "pdf", "Copy what is selected (pictures, drawings, text boxes – also to another page)",
     ["Ctrl+C"], False),
    ("pdf.paste_object", "pdf", "Paste it on the page shown", ["Ctrl+V"], False),
    ("pdf.select_all", "pdf", "Select everything on the page (click the page first)", ["Ctrl+A"], False),
    ("pages.delete", "pages", "Delete the selected pages", ["Del"], False),
    ("pages.duplicate", "pages", "Duplicate the selected pages", ["Ctrl+D"], True),
    ("pages.rotate_left", "pages", "Turn left", ["Ctrl+["], True),
    ("pages.rotate_right", "pages", "Turn right", ["Ctrl+]"], True),
    ("pages.move_up", "pages", "Move the selected pages back", ["Alt+Up", "Alt+Left"], True),
    ("pages.move_down", "pages", "Move the selected pages forward", ["Alt+Down", "Alt+Right"], True),
    ("pages.open", "pages", "Open the page (edit it)", ["Return"], False),
    ("pages.leave", "pages", "Leave Organise pages", ["Esc"], False),
    ("scan.zoom_in", "scan", "Zoom in", ["Ctrl+=", "Ctrl++"], True),
    ("scan.zoom_out", "scan", "Zoom out", ["Ctrl+-"], True),
    ("scan.zoom_fit", "scan", "The whole page", ["Ctrl+0"], True),
    ("scan.delete", "scan", "Take the selected pages out", ["Del"], False),
    ("reader.zoom_in", "reader", "Zoom in", ["Ctrl+=", "Ctrl++"], True),
    ("reader.zoom_out", "reader", "Zoom out", ["Ctrl+-"], True),
    ("reader.zoom_fit", "reader", "Fit the width", ["Ctrl+0"], True),
    ("reader.print", "reader", "Print", ["Ctrl+P"], True),
    ("reader.next", "reader", "Next page", ["PgDown", "Space"], False),
    ("reader.prev", "reader", "Previous page", ["PgUp"], False),
    ("reader.turn", "reader", "Turn the page (one page / two pages)", ["Right", "Left"], False),
    ("reader.first_last", "reader", "First / last page", ["Home", "End"], False),
    ("reader.focus", "reader", "Focus mode – only the page (Esc leaves it)", ["F11"], True),
    ("editor.play", "editor", "Play / pause", ["Space"], True),
    ("editor.big_picture", "editor", "Big picture (again: the panels come back)", ["`"], True),      # 30 Dec 2026
    ("editor.full_screen", "editor", "The picture on the whole screen (again or Esc: back)", ["Ctrl+`", "Ctrl+F"], True),    # 30 Dec 2026
    ("editor.undo", "editor", "Undo", ["Ctrl+Z"], True),
    ("editor.redo", "editor", "Redo", ["Ctrl+Y", "Ctrl+Shift+Z"], True),
    ("editor.save", "editor", "Save the project", ["Ctrl+S"], True),
    ("editor.open", "editor", "Open a project", ["Ctrl+O"], True),
    ("editor.import", "editor", "Add files to the project", ["Ctrl+I"], True),
    ("editor.export", "editor", "Export", ["Ctrl+Return"], True),
    ("editor.render_zone", "editor", "Render the zone", ["Shift+Return"], True),
    ("editor.dissolve", "editor", "Dissolve at the playhead", ["Ctrl+D"], True),
    ("editor.frame_back", "editor", "One frame back", ["Left"], True),
    ("editor.frame_fwd", "editor", "One frame forward", ["Right"], True),
    ("editor.nudge_back", "editor", "Playhead back a little", ["Shift+Left"], True),
    ("editor.nudge_fwd", "editor", "Playhead forward a little", ["Shift+Right"], True),
    ("editor.edit_prev", "editor", "Previous edit point", ["Up", "Alt+Left"], True),
    ("editor.edit_next", "editor", "Next edit point", ["Down", "Alt+Right"], True),
    ("editor.start", "editor", "Go to the start", ["Home"], True),
    ("editor.end", "editor", "Go to the end", ["End"], True),
    ("editor.zone_in", "editor", "Zone start here", ["I"], True),
    ("editor.zone_out", "editor", "Zone end here", ["O"], True),
    ("editor.delete", "editor", "Delete the selected clips", ["Del"], True),
    ("editor.ripple_delete", "editor", "Ripple delete (close the gap)", ["Shift+Del"], True),
    ("editor.cut", "editor", "Cut at the playhead", ["Shift+R"], True),
    ("editor.tool_select", "editor", "Select tool", ["S"], True),
    ("editor.tool_razor", "editor", "Razor tool", ["X"], True),
    ("editor.zoom_in", "editor", "Timeline zoom in", ["+", "="], True),
    ("editor.zoom_out", "editor", "Timeline zoom out", ["-"], True),
    ("editor.trim_in", "editor", "Trim the clip's start to the playhead", ["("], True),
    ("editor.trim_out", "editor", "Trim the clip's end to the playhead", [")"], True),
    ("editor.select_all", "editor", "Select all clips", ["Ctrl+A"], True),
    # Phase 137
    ("editor.shuttle_back", "editor", "Play backwards (again: faster)", ["J"], True),
    ("editor.shuttle_stop", "editor", "Stop", ["K"], True),
    ("editor.shuttle_fwd", "editor", "Play forward (again: faster)", ["L"], True),
    ("editor.marker", "editor", "Marker here (again: name it)", ["M"], True),
    ("editor.marker_prev", "editor", "Previous marker", ["Ctrl+Left"], True),
    ("editor.marker_next", "editor", "Next marker", ["Ctrl+Right"], True),
    ("editor.tool_trim", "editor", "Trim tool", ["T"], True),
    ("editor.paste_attributes", "editor", "Paste chosen settings of the copied clip", ["Ctrl+Shift+V"], True),
]
LABELS = {a: label for a, _ar, label, _k, _c in ACTIONS}
AREA_OF = {a: ar for a, ar, _l, _k, _c in ACTIONS}
DEFAULTS = {a: list(k) for a, _ar, _l, k, _c in ACTIONS}
CHANGEABLE = {a for a, _ar, _l, _k, c in ACTIONS if c}
MAX_KEYS = 2

# the mouse and touchpad (fixed – listed so nobody has to guess them)
MOUSE: list[tuple[str, str, str]] = [
    ("pdf", "Ctrl + mouse wheel / touchpad pinch", "zoom around the pointer (also Scan & enhance, the reader)"),
    ("pdf", "Click text, then type", "edit it in place – same font, size and colour (the first click selects the "
                                     "box: Delete removes it)"),
    ("pdf", "Shift / Ctrl + click", "add to the selection, or take out of it"),
    ("pdf", "Ctrl + Tab / Ctrl + Shift + Tab", "the next / previous PDF open in Edit – each keeps its own changes and "
                                               "Undo; the “2 open” button lists them"),
    ("pdf", "Another tool on the left", "it opens the PDF you are working on – unsaved changes are offered to be "
                                        "saved first; “Open here” opens a PDF a tool made, next to it"),
    ("pdf", "[ and ]", "Erase area with a brush: a smaller / larger brush"),
    ("pdf", "Drag a box over an empty spot", "select everything inside it (on a scan: that area)"),
    ("pdf", "Shift + drag a box", "the same, starting anywhere – also on a stamp, a picture or a border"),
    ("pdf", "Shift + click", "one more thing to the selection, or one less"),
    ("pdf", "Drag a text box's frame or its top-left square", "move it; the bottom-right square makes it wider"),
    ("pages", "Drag a page", "move it; drop files onto the panel to insert them"),
    ("pages", "Double-click a page", "edit it"),
    ("scan", "Right-click a page in the list", "more for that page (turn, take out …)"),
    ("finder", "Double-click a result", "open the page about it"),
    ("reader", "Double-click a word", "look it up (dictionary, translate)"),
    ("editor", "Drag a clip's edge", "trim it; drag the clip to move it (snaps to edit points)"),
    ("editor", "On the monitor: drag a picture / a corner / the round knob",
     "move it / resize it / turn it (Shift: straight lines, 15° steps)"),
]

# short "how to use" notes per area (Phase 63: moved here from the tools' screens)
TIPS: dict[str, list[str]] = {
    "pdf": ["Click a piece of text on the page and type – it stays in the same place, font, size and colour. "
            "Click a picture to move, resize or swap it. (the first click selects the text's box – "
            "Delete removes it, the arrow keys move it; typing, F2 or a click into it changes the words. Drawings, "
            "and photos inside a scan, are picked like pictures.)",
            "Drag a box over an empty spot to select everything inside it; on a scan, any area you drag around can be "
            "deleted (it becomes paper), moved or copied. “On this page” lists everything – also what lies under "
            "something else.",
            "Clean background makes a grey or yellowish scan white (photos keep their colours). When a font is "
            "missing, the editor offers it free – or a free font with the same letter widths (Carlito for Calibri, "
            "Arimo for Arial, Tinos for Times New Roman).",
            "Dashed boxes show text you can edit (Show editable text boxes). Drag a text box by its frame or the "
            "square at its top-left corner; make it wider with the square at the bottom-right.",
            "Right-click anything on the page (or in “On this page”): crop, duplicate, copy, delete, layer order "
            "(bring to front / send to back), align on the page, flip, turn. Hold Ctrl or Alt while dragging to "
            "leave the original and drop a copy.",
            "Crop a picture: drag its four corners – Normal keeps a rectangle (Freeform, or a ratio such as 1 : 1, "
            "A4, ID card), Perspective sets a crooked sheet straight; Enter applies, Esc or Ctrl+Z leaves it.",
            "A click on empty paper (or beside the page) lets go of the selection. The whole scanned picture, or the "
            "page's background, is picked from “On this page” or by right-clicking the empty paper.",
            "Every change can be undone (Ctrl+Z) until you save; Save as… keeps the original."],
    "pages": ["Drag pages to move them (with Ctrl or Alt held: copies) – or drop files on the panel to insert them. "
              "Double-click a page to edit it.",
              "Several pages: Ctrl / Shift + click. The buttons above the panel add, turn, delete and extract."],
    "scan": ["The Eraser paints white; the eyedropper beside it picks the paper's own colour from the page instead. "
             "Right-click the Eraser for Heal (fills a stain from what is around it).",
             "Cut to the paper: drag the four corners (Perspective sets a crooked sheet straight, Normal keeps a "
             "rectangle); press the button again to apply, Esc or ✕ to cancel. Ctrl+Z takes back the last change "
             "to a page – a cut, a look, a turn, an eraser stroke – step by step.",
             "Merge pages: select two or more pages (Ctrl + click) – e.g. a card's front and back – to join them on "
             "one page, with a gap and optionally on an A4 / Letter sheet.",
             "Every scan is shown as scanned (Original); choose a look on the right, then 'Use this look … for all "
             "pages' to give every page the same one."],
    "editor": ["Workspaces (the buttons at the top): Edit – the library, the picture, the picked clip and the timeline · "
               "Colour – the picture large with its scopes, the colour controls under it, the clips or the looks on the "
               "left (each look shown on your own frame; hold Before, Split for before | after, Copy to every clip, "
               "Match one clip to another) · Audio – the mixer and the sound tools, the picked clip's sound · Text & "
               "captions – every caption as a line (double-click to change the words), one-click caption looks · Export "
               "– one click for YouTube, Reels / Shorts, Instagram, WhatsApp or best quality, the name and folder, about "
               "how big.",                                                      # (Phase 89: the new layout)
               "On this clip: everything put on the picked clip, with a coloured dot for each kind – click a line (or a "
               "dot on the timeline) to open its settings; the eye switches an effect off; ⋯ → Take it off. + Add puts "
               "a fix, a sound effect or a transition on it.",
               "The settings of the picked clip fold away – click a heading to open or close it. Dots: orange colour, "
               "blue steady, purple speed, teal motion and transitions, green voice and sound, pink captions.",
               "The project menu (its name, top left): New, a template, Open, Save, Save as, Exchange with other "
               "editors, Project settings. The side menu folds to its icons while the Editor is open – » opens it (and "
               "keeps it open).",
               "Faders and balance change the whole track (after its clips). Meters show while it plays; the master "
               "meter measures what you hear (with every effect), the track meters the clips' sound.",
               "Copy and paste clips: Ctrl+C / Ctrl+V on the timeline.",
               "Colour: Highlights and Shadows move only their part of the picture; Vibrance adds colour where there "
               "is little and leaves skin alone; lights that would burn to white roll off softly; a look keeps skin "
               "close to its real colour. The vectorscope's line marks where skin lies.",
               "Steady: Remove tremble takes out the fast shake with little zoom; Smooth motion makes a slow glide; "
               "Tripod lock holds the shot still (a shot that moves too much for that is followed smoothly instead). "
               "The message says how much it zoomed in."],
    "reader": ["Word (.docx) files open like eBooks – bigger letters reflow the text. DjVu books open with the free "
               "DjVuLibre (the Library offers to install it); the first time a DjVu book is made ready, which "
               "takes a moment for a big one. .doc, .odt and .rtf open through Microsoft Office or LibreOffice."],
    "pdfx": ["Forms → Make a form: choose a kind of box, then drag on the page where it goes; Find the blanks puts "
             "boxes on “Name: ____”, lines to write on and ☐ by itself – check them and delete the wrong ones.",
             "Forms → From a spreadsheet: name the columns like the fields (case and spaces don't matter) – one "
             "filled copy per row.",
             "Sign digitally: drag a box where the stamp goes. A self-made certificate is fine between people who "
             "know each other (send them your .cer); government portals need one from a certifying authority, "
             "usually on a USB token. Changing a signed PDF afterwards breaks the signature.",
             "Batch: results go into a new folder next to yours (“Invoices – Compressed”), with the same "
             "subfolders; Stop leaves no half-made file, and Start again skips what is already done.",
             "Booklet: Print (Ctrl+P) → Pages per sheet → Booklet – print two-sided, flip on the short edge, fold.",
             "Comment & mark up: pick a tool above the page – drag a box over words to highlight / "
             "underline / strike them out, click for a note or a stamp, drag for a box, shape, line or arrow, draw "
             "with the pen. Select (the arrow) picks a comment on the page to move it; Del deletes it. Save adds the "
             "comments to the same file – they show in Acrobat, Edge, Chrome and on phones.",
             "Fill & sign: click where the text, date, ✓ ✗ ● or your signature goes; Select drags it into place and "
             "resizes a signature by its corner. A signed copy is saved next to the file (the original stays). For "
             "a signature that proves who signed and that nothing changed afterwards, use Sign digitally.",
             "Bookmarks, links & more: Add puts a bookmark on the page shown; the arrows order and nest them. Add a "
             "link, then drag a box on the page and type a web address or a page number."],
    "images": [                                     # Phase 113: Images → Enhance
        'Enhance (one photo, one click): open or drop a photo, press Enhance. Rangvo looks at it first and runs only '
        'what it needs – faces that are soft are rebuilt (sharp faces and side views are left alone), noise is '
        'reduced and detail added, an old print\'s scratches and peeled spots are repaired, colour and light are '
        'corrected gently. A photo that is already sharp gets only colour and light. It all runs on this PC, on the '
        'processor; a graphics card is never needed.',
        'Enhance – Before | After: drag the white line; the mouse wheel zooms (F fits, 1 = actual pixels), dragging '
        'moves the picture – both sides stay together. Strength and everything under Adjust change the result at once; '
        'the AI isn\'t run again.',
        'Enhance – Adjust: Colour & light, Faces, Repair damage, Detail & size (1× · 2× · 4× – as far as the photo '
        'allows: 2× by default, 4× for small and old photos). A switch that is faded had nothing to do on this photo.',
        'Enhance – old photos: damage is found by itself and shown in red while the brush is on. Mark damage (B) '
        'adds areas, Unmark (or right-drag) takes them away, [ and ] change the brush size; Repair again fills the '
        'marked areas and redoes the rest.',
        'Enhance – honest limits: blur from a shaken camera or missed focus can\'t be fully undone (faces are '
        'rebuilt, the rest is cleaned); a face that is tiny and very blurred is left alone rather than invented; '
        'where damage covers an eye, the eye is re-imagined and may not look exactly like the person.',
        'Enhance – Save never overwrites the original: "<name> enhanced.jpg" beside it (PNG stays PNG); the date and '
        'camera details are kept. Times on a 4-core PC: a sharp portrait a few seconds, most photos ½–1½ minutes.',
        'Enhance – the models (about 590 MB) are in Settings → Features & engines → Photo enhancer models.',
        # Phase 114: Restore v2 – old prints
        'Enhance – old prints (a phone photo or scan of a paper photo): Rangvo recognises a print by itself and '
        'removes dust, white flakes and dark specks (eyes, nostrils, lips and hair are left alone), evens out '
        'yellow-brown stains on black-and-white and sepia prints (their own tone stays), rebuilds one clearly damaged '
        'eye from the other eye with the same gaze, and on faded colour prints sets the colours right from the '
        'faces\' skin. Nothing is painted in outside the damage.',
        'Enhance – Crop (C): a print photographed on a table or in an album sleeve is cut out and straightened. '
        'Rangvo proposes the corners (or finds them by itself on Enhance); drag the four corners onto the print\'s '
        'corners and press Crop again (or Enter) to use them – the photo is enhanced again for the new crop. Esc '
        'leaves them as they were. Whole photo goes back to the uncut picture.',
    ],
    "finder": ["“✓ Downloaded” – you got this file before (Open / Show in folder); “✓ In your download folder” – a file "
               "with its name is there already. The Status column shows each download as it runs."],
}

# Phase 88: the explanations that were on the screens (the owner: "the unwanted explanations downgrade the apps premium
# quality … you can keep this messages somewhere else like in settings") – each in its page's part
from .help_text import FROM_TOOLTIPS as _FROM_TIPS  # noqa: E402
from .help_text import MORE_TIPS as _MORE  # noqa: E402
for _more in (_MORE, _FROM_TIPS, *([{_TAB.NAV[1][0][0]: _TAB.TIPS + _TAB.TOOLTIPS}] if _TAB else [])):
    for _area, _tips in _more.items():
        TIPS.setdefault(_area, [])
        TIPS[_area] += [t for t in _tips if t not in TIPS[_area]]


def normalize(key: str) -> str:
    from .player_keys import normalize as n
    return n(key)


def keymap(overrides: dict | None) -> dict[str, list[str]]:
    """Action -> keys: the defaults, with the user's changes to changeable actions on top."""
    out = {a: list(k) for a, k in DEFAULTS.items()}
    for a, keys in (overrides or {}).items():
        if a in CHANGEABLE and isinstance(keys, list):
            out[a] = [n for n in (normalize(k) for k in keys if isinstance(k, str)) if n][:MAX_KEYS]
    return out


def keys(settings, action: str) -> list[str]:
    """The keys for one action now (Settings.app_keys over the defaults; no settings given: the saved ones)."""
    if settings is None:
        try:
            from . import config
            settings = config.load()
        except Exception:  # noqa: BLE001
            settings = None
    return keymap(getattr(settings, "app_keys", None) or {}).get(action, [])


def overrides(mapping: dict[str, list[str]]) -> dict[str, list[str]]:
    return {a: list(k) for a, k in mapping.items() if a in CHANGEABLE and list(k) != DEFAULTS.get(a)}


def clash(mapping: dict[str, list[str]], action: str, key: str) -> str:
    """Another action that already uses `key` where both can be pressed (the same area, or "Everywhere"):
    its id, or ""."""
    area = AREA_OF.get(action, "")
    for a, ks in mapping.items():
        if a == action or key not in ks:
            continue
        if AREA_OF.get(a) == area or "app" in (area, AREA_OF.get(a)):
            return a
    return ""


def bind(widget, settings, action: str, fn, context=None) -> list:
    """QShortcut(s) for an action's keys on `widget` (a key that can't be read is skipped)."""
    from PySide6.QtCore import Qt
    from PySide6.QtGui import QKeySequence, QShortcut
    made = []
    for k in keys(settings, action):
        seq = QKeySequence(k)
        if seq.isEmpty():
            continue
        made.append(QShortcut(seq, widget, activated=fn,
                              context=context if context is not None else Qt.WidgetWithChildrenShortcut))
    return made


def open_keys_and_tips(widget, area: str = "") -> bool:
    """Open Settings → Help & tips (at an area) from any page: the main window does it (Phase 88: was "Keys &
    tips")."""
    from PySide6.QtWidgets import QApplication
    w = widget.window() if widget is not None else None
    for cand in [w] + list(QApplication.topLevelWidgets()):
        if cand is not None and hasattr(cand, "open_settings") and callable(cand.open_settings):
            cand.open_settings(section="Help & tips", anchor=area)
            return True
    return False


def keys_button(parent, area: str):
    """The small "Help" button the tools show instead of long instructions (Phase 88: was "Help & tips")."""
    from PySide6.QtCore import Qt
    from PySide6.QtWidgets import QToolButton
    from .gui import theme
    b = QToolButton(parent)
    b.setIcon(theme.icon("help-circle-outline"))
    b.setText("Help")
    b.setToolButtonStyle(Qt.ToolButtonTextBesideIcon)
    b.setToolTip("Help")
    b.setAutoRaise(True)
    b.clicked.connect(lambda: open_keys_and_tips(b, area))
    return b
