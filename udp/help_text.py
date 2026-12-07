"""Phase 88: the explanations that were on the working pages, word for word, now in Settings → Help & tips
(app_keys.TIPS takes them in, each in its page's part). The owner (16 Nov): "the unwanted explanations
downgrade the apps premium quality … you can keep this messages somewhere else like in settings so that user
can ask there and get to know"."""

MORE_TIPS: dict[str, list[str]] = {
    'editor': [
        'Click a clip on the timeline – Colour & light, Steady, Clear voice, Cut pauses, Tall 9:16 … appear here for it.',
        'Drag a file onto a track, or double-click it to put it at the playhead.',
        'The first video you add sets these (unless you chose them). The export can use another size.',
        "Drag one onto a cut between two clips (or onto a clip's start). Double-click: the selected clips, or the cut nearest the playhead. Ctrl+D: a cross-dissolve.",
        'Drag onto a video track, or double-click to put it at the playhead (above the pictures there). Change the words and the look in the clip panel.',
        'Ctrl+click the volume line on the timeline for a keyframe there, drag the points (Alt+click removes one); drag the line itself to change the whole clip.',
    ],
    'convert': [
        'Drag files here. Convert, compress, trim, merge, extract audio, resize, make GIFs – uses your GPU when available.',
        'Instant mode cuts at the nearest keyframe (no quality loss).',
        'Files are joined in list order (use ↑ ↓).',
        'Removes the audio track (instant, no re-encode).',
    ],
    'images': [
        "AI super-resolution isn't included; resizing up uses high-quality Lanczos.",
        'Used where transparency must be removed (JPG, BMP, PDF).',
    ],
    'reader': [
        'Read aloud – the arrow next to it chooses the voice: a natural voice (Kokoro, made on this PC – English and Hindi; downloaded once, 354 MB) or the PC\'s own voice. It pauses where a reader would (sentences, paragraphs, headings), reads words in quotes a little livelier (or in a second voice: Words in quotes), slows down for long sentences, and marks the words being read. Turning the page yourself moves the reading there. Bengali and other languages it doesn\'t speak are read by the PC\'s own voice.',
        'Ask the book (the speech-bubble tab in the side panel, or select words → Ask about this): the passages of the book that answer your question are found at once, offline, each with its page; the AI on this PC (the AI reader\'s model – nothing leaves the PC) or Google Gemini with your free key (only after you agree – the question and those passages are sent) then answers from them and names the pages. Page numbers are links.',
        'Drag across words to select them (the Select tool); Ctrl+C copies, Esc lets go. On letting go a menu offers Copy, Highlight, Underline, Look up, Search the book and Read aloud from here. A click on a link goes there (a page of the book, or a web address in your browser).',
        'A scanned book (pages that are pictures) shows a bar: Make the text selectable reads it (OCR, crooked and sideways pages set straight) into a copy next to it – the original isn\'t changed – and the book opens on that copy at the same page.',
    ],
    'library': [
        'Books you downloaded, added or synced – newest first. A series shows as one stack.',
    ],
    'pdf': [
        'A scanned page that leans is set straight before its words are made editable (Settings → PDF: "Set crooked … pages straight"); a page turned sideways: turn it first (Organise → turn), then make its text editable.',
        'Spelling as you type (text on the page, the text box, notes, comments, form fields): a red wavy line is a word that isn\'t in the dictionary, a blue one a real word that is wrong in its sentence ("to by a book" → buy, "their is" → there). Right-click it: what you meant first – weighed by how it sounds (fone → phone), the keys next to each other, and the words around it – then Add to my dictionary or Ignore. Right-click → "Better suggestions – get the word lists" fetches the free lists once (6 MB, SymSpell / Google Books counts, CC BY 3.0); until then a smaller list is used. Right-click → Check spelling as I type turns it off.',
        'Box selected – Delete removes it, the arrow keys move it (Shift: faster), Ctrl+D copies it. Start typing, press F2 or click into the text to change the words.',
        'You can also drag the picture on the page, or drag its corner handle to resize. Delete removes it, the arrow keys move it.',
        'Select a piece of text or a picture on the page – its settings appear here.',
        'Drag the frame to move them together · the arrow keys move them (Shift: faster) · Shift + click adds or removes one · Esc lets go.',
        'Each changed line keeps its own fonts, sizes and colours.',
    ],
    'pdftools': [
        'OCR – "Set crooked, sideways and upside-down pages straight" (on by default): leaning scans are levelled and turned pages put the right way up in the result; off, each page keeps its look and the text is still laid exactly on its words.',
        'Drop files here. Word, Excel and PowerPoint files need Microsoft Office or LibreOffice.',
        'Pictures are resized and re-compressed; text stays sharp and searchable. A new file is made next to the original.',
        'Word keeps paragraphs, tables and pictures; very complex layouts come out approximate. Excel takes the real tables on the pages. Scanned pages have no text – run OCR first.',
        "Fonts can't be recognised from a picture (no OCR engine can do that); the Word file uses standard fonts with the original sizes, headings and alignment.",
    ],
    'player': [
        'Drag files or folders here. Unfinished downloads play too.',
        'Formats: SRT, ASS/SSA (styled), SubViewer/MicroDVD .sub, VobSub .idx/.sub, WebVTT, PGS .sup, SAMI and more. A subtitle with the same name as the video loads by itself.',
        '−20 … +20 dB. Boosts are limited so they never clip.',
        'Double-click one to go there. Ctrl+Shift+→ / ← jump to the next / previous one. They are kept for this file.',
    ],
    'quick': [
        'Ticked for your choice above – change any of them.',
    ],
    'recorder': [
        'Tip: 60 fps is smooth for games and tutorials; 120 fps needs a fast PC and GPU. Drawing on screen while recording is not included.',
        'System sound needs a device such as “Stereo Mix” (enable it in Windows Sound settings → Recording) or a virtual audio cable.',
    ],
}


# Phase 88 (second round, the owner's review: "the tagline you are using for few buttons are really long … place the
# detailed function of the button on the tips section … name the button like Play / Pause and its keyboard
# shortcut"): what the long tooltips said, now here – the tooltips are only the name and the key.
FROM_TOOLTIPS: dict[str, list[str]] = {
    "finder": [
        "New sources: Wikisource – out-of-copyright books in many languages, Bengali and Hindi among them (choose the language, or type in that script), each as an EPUB (a PDF with Documents); LibriVox – public-domain audiobooks (the MP3s in a .zip); NASA – space photos, videos and sound. More places (the button beside Search) adds India's NCERT textbooks, the National Digital Library of India and Shodhganga (Indian theses), public-domain films, Free Music Archive and Jamendo.",
        "Pictures for all results – On: the list shows a picture of every result – covers and thumbnails from the sources, and the front page of each PDF (its first 2 MB are fetched from the file's website). Off: only the result you select is fetched (uses less data).",
        "File type – Optional. You can also type filetype:pdf (or ext:epub, type:mp3) in the search.",
        "Language – Only books and papers in this language: the services that can are asked for it, results that state another language are left out. Results whose source states no language stay in the list, marked “not stated” – check them before downloading.",
        "Free, legal sources – Your search words go to the ticked sources; the pictures of the results come from the results' own websites (switch “Pictures for all results” off to fetch only the one you select).",
        "Show weak matches – Results whose title, author and description share less than 60 % of your words – usually other things (a service may have matched words inside the full text, which the app can't see before downloading)",
        "Match – How many of your words are in the title / author (or its description – said in the details)",
        "Keys – Ctrl+9 opens Find Files; Ctrl+K opens Find anything (a tool, an action or one of your files).",
        "Status – ✓ Downloaded – you have it (Open in the panel) · ⬇ – downloading now · ✓ In your folder – a file with its name is in the download folder",
        "Results as they arrive – Fast sources show first and slower ones add to the list; your ticks and the row you picked stay. What earlier searches found for the same words shows at once, marked “Found before” (kept 7 days on this PC; Sources… → Forget them empties it).",
        "Status after a quick look – The files you can see are looked at (their first 2 KB, four at a time): ✓ Real file · resumes – it is the file, and a stopped download continues · ✗ A web page – the link opens a page, not the file · Refuses apps – that website lets only browsers in (the download tries again) · ✓ In your Library – you have this book · ✓ Downloaded · identical – the same file as the publisher's (its checksum matches).",
        "Check sources – Sources… → Check sources asks every ticked source one small search and shows which ones answer and how fast. DuckDuckGo, Open folders and SourceForge are personal-use sources (left out of a public release); shadow libraries and pirate sites are never shown, from any source.",
        "Whole item by torrent – A big Internet Archive item (200 MB or more) can come as its torrent: faster, and it resumes; you choose its files in Downloads."
    ],
    "settings": [
        "Phone remote – on the phone open the address (or scan the QR code: it holds only the address) and tap “Ask the PC to allow this phone”: the PC shows the same 6-digit code and asks – only your Allow lets it in (2 minutes to answer). Or type the PIN. The phone's browser may say the page isn't secure: that is how every address on your own Wi-Fi looks; no password crosses the network.",
        "How updates come – Automatically: newer tested versions are installed in the background. Tell me first: a message says what is new; you choose when. Only when I ask: nothing is checked by itself.",
        "Your name – Only used to greet you in the Library. Kept in the app's settings on this PC – there are no accounts and it is never sent anywhere.",
        "Mark downloaded files – Like a browser: Windows SmartScreen then checks downloaded programs before they run, and Word/Excel open downloaded documents in Protected View.",
        "Scan programs with Defender – When a finished download is a program or installer, Windows' own Defender scanner checks that one file before it is marked done. Free, local and offline-capable. If another antivirus has replaced Defender, this is skipped.",
        "Check downloaded files – A direct download that turns out to be a web page (a login or \"click here\" page) fails with a clear message and the page is kept as .html. A program disguised as a PDF, picture or video is blocked and renamed .blocked.",
        "Choose files of a torrent – A window lists the torrent's files (folders, sizes, free space) as soon as they are known – tick the ones you want. You can change it later: right-click the download → Choose files…",
        "Public networks too – Off: the phone remote and the media server only start on a network Windows marks as Private (your home). Café, hotel and college Wi-Fi are Public.",
        "Check the remote – At the top of Settings → Remote: each thing the phone needs, ticked or crossed – switched on; the network (Windows may call your home Wi-Fi “Public” – then the remote stays off on it); the app answering; Windows Firewall; and the address the phone must open (your Wi-Fi's, never a VPN's or VirtualBox's). The fix is a button beside it: Make it my home network (opens Windows' own network settings – choose the network, then Private), Trust it in Rangvo only, Allow through Windows Firewall (only the remote's port – Windows asks you first; when Windows blocks the app, its own list of allowed apps opens). Rangvo only reads what Windows already knows – it starts no PowerShell for this.",
        "Graphics card – Settings → After download says what this PC's card can really do (NVIDIA, Intel or AMD video encoders, each tried with a tiny encode) – or why not (an old driver …). Converting, Quick edit, the Editor's export and recording all follow this one setting; About says the same.",
        "Media server – Read-only: videos, music and pictures in the folder below. Only devices on your home network (private addresses) can see it.",
        "Daily reading goal – Shown in the Library's reading calendar. Only real reading time counts – the book in front and pages being turned.",
        "Google Books key – A free Google Books API key (console.cloud.google.com → APIs → Books API → Credentials) finds descriptions for more books. Stored encrypted; sent only to Google Books.",
        "Use the browser's login – When such a download starts, the app asks the browser extension for the cookies of that one address – what the browser itself would send there. They stay in the app's memory only (a few minutes) and are never saved.",
        "New token – Make a new token (scripts using the old one stop working)",
        "Contact for Wikimedia – Wikimedia asks apps for a contact (its rule against anonymous bots); it is sent only to Wikimedia"
    ],
    "reader": [
        "Page curl: take a page by its outer edge and turn it like paper (or use the arrows / Page Down – it turns by itself). With two pages the book opens like a real one. Works in single- and two-page view.",
        "Reading time – Your reading session – only real reading counts (this window in front, pages being turned). It pauses by itself when you stop.",
        "Undo – Ctrl+Z takes back a highlight, underline, note, drawing or deletion; Ctrl+Y (or Ctrl+Shift+Z) puts it back. After Save, the saved book is where undo starts."
    ],
    "pdfx": [
        "Fill many from a spreadsheet – One filled copy per row of a CSV or Excel file – the columns named like the fields",
        "Time stamp – Proves when it was signed – the signature stays checkable after your certificate expires. Sends only a fingerprint of the file, not the file.",
        "One booklet – Thick documents fold better as several small booklets, sewn or stapled together",
        "OCR languages – Tesseract language codes, with + or commas: eng+ben+hin. Missing ones are downloaded once (as in the OCR tool).",
        "Write it into the page – Then it can't be moved or removed in other programs – what a signed form needs. Untick to keep what you added movable (as annotations).",
        "Opens with – What shows beside the page when the file is opened. (A PDF with attached files always opens with its attachments – the PDF library sets that when saving.)",
        "Comment tools – Select: click a comment, drag to move, Del deletes · Highlight, Underline, Strike-out, Squiggly: drag a box over the words · Note: click where it goes · Text box: drag a box, then type · Rectangle, Ellipse: drag a box · Line, Arrow: drag from one end to the other · Pen: each stroke is one comment · Stamp: choose one, then click where it goes (or drag a box for its size).",
        "Fill & sign – pick Text, Date, ✓, ✗, ●, Sign or Initials, then click where it goes; Select moves or resizes what you placed.",
        "Field name – What the box is for – also the column name when you fill many from a spreadsheet"
    ],
    "editor": [
        "Remove “um”s – Find “um”, “uh” … in the speech and cut them out (speech to text on this PC)",
        "Captions – Word-by-word captions from the speech, in five looks",
        "Exchange with other editors: import a timeline from Premiere, Resolve, Final Cut, Kdenlive (.xml, .fcpxml, .otio, .edl); save for them; find missing files; a copy with all its files; your presets",
        "Render (Shift+Enter) – Render heavy parts (layers, colour, effects, slow motion) once so they play smoothly – the green line over the timeline (Shift+Enter: the zone)",
        "Motion – Where the picture sits, how big, turned, how see-through and cropped – drag it on the monitor too. ⏱ makes a property change over time: set it at different playhead positions and it moves between those keyframes.",
        "Keyframe curve – How the value travels to the next keyframe – for the keyframe at the playhead, or for all of the clip's keyframes when the playhead isn't on one",
        "Transition – How this clip takes over from the clip before it (centred on the cut) – or, with nothing before it, comes in over the tracks below",
        "Slow motion: show each frame longer, mix neighbouring frames, or make new frames from the motion (smoothest – heavy, use Render for smooth playback)",
        "Move the clips after – A clip at another speed gets longer or shorter – the clips after it on its tracks move along (untick: only when there is room)",
        "Use proxies – Big videos play from a small copy while you edit – the export always uses the originals",
        "Play rendered parts – Parts painted with Render (or automatically) play from their files – smooth even with many layers, colour and effects",
        "Render when idle – A few seconds after a change, the heavy parts are rendered in the background (nearest the playhead first) – a change or playing stops it",
        "Graphics card decoding – D3D11VA / CUDA / DXVA2 / Quick Sync – tried first; if it doesn't work here the processor decodes, as before",
        "Preview quality – lower plays smoother on a slow computer (the export is always full quality)",
        "Colour & light – Even out the colour and light – washed-out blacks, a colour cast, too dark or too bright. Click again to take it off.",
        "Steady – Steady a shaking video (a steadied copy is made; the original file isn't changed). The arrow: Remove tremble (the fast shake, little zoom), Smooth motion or Tripod lock. Click again to take it off.",
        "Clear voice – Clean the voice: rumble, hum, noise, harsh “s” and an even level – fitted to this recording. Click again to take it off.",
        "Handheld feel – A slow, natural camera sway – the arrow: Breathing, Walking or Action. Click again to take it off.",
        "Cut pauses – Cut out the quiet pauses; the rest moves up. Ctrl+Z puts them back.",
        "Tall 9:16 – Make the video tall (9:16, for Reels and Shorts), the frame following the speaker. Ctrl+Z puts it back.",
        "No-voice parts – Cut the parts where nobody speaks (voice detection)",
        "Scene cuts – Cut the clip where the scene changes",
        "Talk → Short – A talking video made into a Short: 9:16, pauses and “um”s cut, captions, the speaker followed",
        "Clean up a talk – A talk cleaned up: pauses and “um”s cut, the voice cleaned",
        "Music montage – Your clips and pictures cut to the music's beat",
        "Cut on the beat – Cut the clips on the music's beat",
        "Music under voice – Turn the music down while someone speaks",
        "Loudness – Measure the video's loudness and bring it to −14 LUFS (YouTube) or another target",
        "Keyframes – the ⏱ beside Position, Scale, Rotation, Opacity or Crop animates it: changes made at the playhead become keyframes; off – one value for the whole clip. The ◆ adds or removes the keyframe at the playhead.",
        "Colour wheels (Lift, Gamma, Gain) – drag towards a colour; double-click to reset.",
        "Fit – how the picture fills the frame at 100 %.",
        "My styles / My looks – your saved title styles and colour looks: apply one (a title's words stay) or save the current one.",
        "Volume keyframes – the + adds one at the playhead, the − removes the nearest one, the × removes them all.",
        "Templates (project menu → New from a template) – YouTube video: voice, music and effects tracks, the voice chain on the voice, the music made room for the voice, a limiter on the master · with an intro title: the same with a 4-second title at the start · Reels / Shorts / TikTok: a tall frame and a Subtitles track ready for Text & captions → Make captions from the speech · Video podcast: two cameras, lower thirds, host and guest voices a little left and right · Square: titles and music tracks · Film 4K: three video tracks, dialogue / music / effects / ambience · Photo slideshow: photos, a title and a music track.",
        "Loudness – The whole mix is measured first, then brought to this loudness (EBU R128) with its true peak under −1 dBTP"
    ],
    "recorder": [
        "Show mouse clicks – Yellow = left button, blue = right, green = middle. The rings are drawn when you stop – that takes a moment (less with a graphics card).",
        "The REC pill – It starts at the bottom centre of the screen (outside the area you record, when you record only a part); drag it anywhere and it stays there next time. Keep the REC pill out of the video (Windows 10 version 2004 and later): you see it, the recording doesn't."
    ],
    "grabber": [
        "Filters names and links. “pdf report” – must contain both words “-thumb -icon” – hide links with these words “re:\\.(jpe?g|png)$” – a regular expression",
        "Save this page as PDF – For a web page (a judgment, an article): its article as a clean PDF; if the page builds its text with scripts, it is printed as Edge shows it. A “verify you are human” check is said plainly – then save it from your browser (the extension, or Print → Save as PDF).",
        "A video's details – Select a video row with Preview on: its real title, length, about how big the best quality is, and its picture are asked from the site (only for that row) and kept until you clear the list.",
        "Picture size – With Include images ticked: show only pictures at least this wide / tall, and of one format. The button says what it filters by.",
        "Through my browser – With the browser extension (1.7 or newer) linked, the button beside Grab lets your browser open the page in the background – pages built by scripts or behind your login give their real links – and closes it again."
    ],
    "pdf": [
        "Merge – Drag the rows into the order you want (or Up / Down). Total pages shows how many pages each file has; a range in Pages that goes past the end turns red and says why.",
        "PDF → Word: Read scanned pages (OCR) – Scanned pages become real text. A PDF that mixes typed and scanned pages comes out as one Word file in the same order: typed pages converted, scanned pages read.",
        "Save as – Each converter and OCR suggests a name next to your PDF (it never writes over the PDF itself). Change it if you like; it then stays as you set it.",
        "The font note – Under the text's settings: one line (✓ the PDF's own font, ⚠ a stand-in when it isn't on this PC); the arrow opens the whole explanation and a free font to download when there is one.",
        "Background boxes – Shadows and see-through boxes (a web page saved as PDF has many) are kept at the bottom of On this page, in a group that opens with a click. Picking one on the page opens it.",
        "1st, x², H₂O – Small raised or lowered letters belong to their line: change any word and they stay as they were; laid out again in another font they stay raised or lowered.",
        "Selected: Delete removes the box · arrow keys move it · type or click in it to change the words · Enter = apply · Esc = cancel",
        "Make the text editable – Reads the words in the picture (also blurry ones) – then click a line and type. Only the words you change are redrawn; the rest of the picture stays as it is.",
        "Crop – drag the corners (Normal: a rectangle, with a ratio if you like · Perspective: each corner on its own), then Apply or Enter · Esc: cancel",
        "Find & replace (Ctrl+F) – Change a word or number everywhere – each line keeps its own fonts, sizes and colours (Ctrl+F)",
        "On this page – Every text box, picture, drawing, line and shadow on this page – pick what lies under something else here (Ctrl / Shift + click: several). What you pick here is what is selected on the page, and Delete removes that.",
        "Lines and shadows – A line (under a heading, a table border) is picked by clicking on the line itself; a click inside a table cell is still for its text. A web page saved as PDF paints a soft shadow round each box – listed as “Shadow / see-through box”, picked only where nothing else is, and Delete removes it.",
        "Inside a group – Some PDFs (web pages saved as PDF) hold text, pictures and drawings together in one group. Delete still works on one of them: just its box is cleared – the text there and everything around it stay.",
        "Selection handles – Drag any of the 8 small squares to resize; Shift on a corner keeps the proportions. The faint outline under the pointer shows what a click would pick.",
        "Add picture – Drag a box, choose the picture – it is made ready in the background (a busy line shows it) and goes in at full quality: a small box only shows it smaller. Adjust (the sliders button): brightness, contrast, black & white, opacity and a frame.",
        "Undo – Ctrl+Z undoes, Ctrl+Y (or Ctrl+Shift+Z) redoes – here, in Comment & mark up, in Fill & sign and in Bookmarks, links & more.",
        "Get fonts – From Google Fonts (free licences) into the app's own font folder – nothing is installed into Windows",
        "Select, then type – One click selects a text box, a picture or a drawing: drag it, resize it, Delete it, move it with the arrow keys. Double-click the text, click it once more, or press Enter to type in it; a click outside keeps what you typed, Esc leaves it as it was. Letters typed while a box is only selected are not put in.",
        "Bold, italic, underline, strikethrough – The B I U S buttons beside Style (or Ctrl+B, Ctrl+I, Ctrl+U, Ctrl+Shift+X). While typing, they act on the selected words (a key pressed with nothing selected: on what you type next); otherwise on the whole text. A button lit faintly with a dotted line means only some of the text has that style – a click gives it to all. The paragraph is written again in its font's own bold / italic cuts. Italic is dimmed for a font that has no italic (most Bengali and Hindi fonts) rather than slanting the letters falsely. A line through text that came in the PDF is only a drawn line, so S shows off there. Underline and strikethrough don't go together on the same letters (the PDF's text layout draws one line per letter) – turning one on turns the other off there.",
        "Alignment – The four buttons after the style buttons: left, centre, right, justify – one click.",
        "Under, and under that – Alt + click picks the thing under the one on top at that spot; Alt + click again goes one deeper (a line under a title, the box under the line). Covered things can also be picked in On this page.",
        "Text lying on other text – Every piece of text is changed, moved or deleted on its own, even when another one is printed over it (a web page's title bar on the first line): it is taken out by its own drawing commands, nothing else on the page changes.",
        "Web pages printed to PDF – When a PDF was saved from a browser, a line over the page offers Clean it up: the browser's date, title, address and page-count lines, the site's title bar printed over the text (and the white box that hid the line under it) and the faint shadows go. The text, its own page numbers and the pictures stay; Ctrl+Z undoes it.",
        "What a click picks – Hover over the page: a faint grey dotted outline shows what a click would pick. Thin lines and small things are picked from a few pixels away; a drag starts only after the pointer moved a little, so a click never shifts anything.",
        "Rulers and grid (Ctrl+R, or right-click an empty spot) – Centimetres along the top and the left, and a faint grid every centimetre (stronger every 5) – to place and line up things by eye.",
        "On to the next page – Keep turning the mouse wheel at the end of a page (two notches) and the next page comes, at its top; at the top of a page, the page before, at its end.",
        "Group – Select several things (Ctrl / Shift + click or a box), right-click → Group: a click on one selects them all and they move together. Right-click → Ungroup. A group lasts while the file is open (it isn't written into the PDF).",
        "Deleting text that shares its line – When a box's text shares its line with other text (or a smaller line sits tucked under it), only its own letters are removed, one by one; if that would still touch another letter, nothing changes and the app says why.",
        "Comments and form fields – On this page lists them in their own groups (Comments and stamps, Form fields): select, move or delete them like any object. Click a group's name to flatten them all into the pages – they look the same, but can't be changed any more (Undo takes it back).",
        "Slanted text – A watermark or a stamp at an angle can be selected and changed like other text; it stays at its angle. If the new words would run off the page at that angle, nothing changes – make them shorter or smaller.",
        "A letter the PDF's font doesn't have – PDFs usually keep only the letters they used. A letter you type that isn't there comes from the closest font on this PC – only that letter; the rest keeps the PDF's own font.",
        "Runs over – When changed text now lies on another text or a picture, the message under the page says so: drag its box, or make it shorter.",
        "Remove stains – On a scanned page, select its Paper (or drag an area of the scan) and press Remove stains: coffee rings, spills, damp marks and the scanner's shadow fade to clean paper; the writing stays. Undo takes it back.",
        "Erase area on scans – The area is filled with the paper around it, shading and grain included. With Better fill (LaMa) added in Settings → Features (93 MB, once), lines and photos continue through the area too.",
        "Typing on a scan – After Make the text editable, the panel names the font the scan looks like (Matched: Calibri) and the words you type are drawn into the scan in its own ink and softness – still found by search.",
        "Copy look (as Word's format painter) – Select the text whose look you want and press Copy look (or Ctrl+Shift+C): the pointer becomes a brush and every text you click takes its font, size, colour, bold and italic at once – its words and box stay; Ctrl+Z undoes each one. Esc or Copy look again stops.",
        "Paste a look later – Ctrl+Shift+V gives the last copied look to the selected text, or to several text boxes picked with Shift + click.",
        "Several PDFs – Each open PDF is a tab above the page (a dot: not saved yet); Ctrl+Tab goes to the next one. When the tabs don't all fit, the small ▾ at the end lists them all.",
        "Back to the Reader – A PDF sent here from the Reader has ← Back to the Reader in the top bar: the book opens again at the page you left, with what you saved here. Changes not saved yet are asked about first."
    ],
    "pdftools": [
        "Paste (Ctrl+V) – Add what you copied (Ctrl+V): a picture (a screenshot), files copied in Explorer, a link to a web page, or text",
        "Capture a website – Capture a part of a website: one PDF with a bookmark for each page (it obeys the site's robots.txt and waits a little between pages)",
        "Reading engine – Measured on English pages: phone photos (tilted, shaded) 55 % → 100 % of words read right with PaddleOCR; clean scans 100 % with both – Tesseract is about 6× quicker, so Auto uses it first. PaddleOCR reads English, Latin-script languages, Chinese and Japanese – for Hindi, Bengali and other Indian languages Tesseract reads the page.",
        "Flag doubtful words – The engine is sometimes sure of a wrong word (“operetes”). Those words are flagged and the nearest dictionary word is offered – nothing is changed without you. Turn this off for notes that aren't in English.",
        "Honest reading (English, Hindi, Bengali) – Nothing is ever made up. A misread word is put right only when the letters seen, the dictionary and the words around it leave one clear answer (“compenseted” → compensated, বাটোয়ারা → বাঁটোয়ারা); otherwise it stays as read and is marked to check. A word under a black spot is “[hidden]”, the reader's noise “[unreadable]”. A writer's own typing slip (“recieved”) is only offered, never changed – it is the document's text.",
        "Hindi and Bengali – Their dictionaries (LibreOffice's, free) come with the language, once (Hindi 5 MB, Bengali 2.4 MB); words the reader ran together are cut apart only when one cut is certain, and a line the reader lost is read again by itself.",
        "Scans to Word – A scanned PDF becomes real text in Word (not a picture): paragraphs that flow (no Enter after every line), bullets and numbered lists (also ১. and १.), headings, bold only where the print is clearly bold. A PDF with real text keeps pdf2docx's layout, but its lines flow too – a line ends only where the writer ended it."
    ],
    "scan": [
        "Scanner – Where to scan from – Find network scanners adds scanners on your network that need no driver (eSCL / AirScan)",
        "Resolution – 300 dpi suits normal text (black & white pages are made at twice that from it); 600 dpi for very small print or thin hand-filled forms; 1200 – 4800 dpi for photos, film and stamps you want to enlarge – choose a small area (a photo size), it is slow and big. The scanner's nearest real resolution is used, and you are told if it is lower",
        "Colour mode – Black & white: the scanner sends grey and this app makes the black & white page – much sharper than a scanner's own 1-bit mode",
        "Kind to the scanner – Only one scan at a time; a short rest between scans and between the passes of “scan several times”; at most 4 passes; a scanner that is warming up gets one more try after 8 seconds; a slow scan is never cut off half-way. The app speaks to the scanner only through Windows' own driver.",
        "Colour depth – 48-bit: the scanner's full colour detail, kept in its original file (if the scanner can – many can't over WIA)",
        "Passes – Scan the page on the glass several times and average them – less noise in dark parts of photos and film (the glass without a window only)",
        "Scan area – What part of the glass is scanned – a paper size from the scanner's corner leaves out the lid beside the sheet (lay the sheet against the corner arrow)",
        "Scan both sides – The document feeder scans the back of every sheet too (if the scanner can). Without that: scan the fronts, turn the stack over, scan the backs, then right-click → Interleave",
        "Add PDF pages – The pages of a PDF become pictures you can clean up (for scanned PDFs – text that could be selected becomes part of the picture)",
        "Cut to the paper – New pages: cut to the sheet of paper and straighten photos taken at an angle",
        "Split photos – New scans: several photos laid on the glass become one page each",
        "Turn upright – New pages: read the text to find which way up the page is (a few seconds a page; uses the OCR tool's English)",
        "Remove dust – New pages: remove dust specks and thin scratches (photos, slides, film) – only marks standing alone, never parts of writing",
        "Straighten – New pages: a sheet laid a little crooked is set straight by the lean of its lines of text (up to 15°)",
        "Skip blank pages – New scans: empty pages (the backs of one-sided sheets in the feeder) are left out",
        "Join pages into one – Join the selected pages into one page – e.g. the front and the back of a card (cut each first) – one under the other or side by side, with a gap, on no sheet or on A4 / Letter / Legal (Ctrl + click selects several pages)",
        "Remove dust & scratches – Dust specks and thin scratches standing alone are painted over from their surroundings (dots, full stops and thin strokes of writing are left alone)",
        "Neutral colours – The paper made neutral white – removes the pink, blue or yellow tint a scanner or a lamp gives (on for every scan)",
        "Cut to the paper – The sheet's or card's edges are found and shown with four corners – drag them (or the whole cut) to adjust, then press the button again to cut. Esc cancels.",
        "Cut shape – Perspective: the four corners become a straight page (a sheet photographed at an angle, a crooked card) · Normal: the plain rectangle, nothing bent – no distortion",
        "Page size after cutting – Only the cut part: the page becomes just the sheet / card · Keep the page size: the page stays as big as the scan, white around the cut part",
        "Eraser – Paint over marks, stains, holes or a finger – in white, or in the colour picked with the dropper beside it. Right-click: Heal (filled from what is around it)",
        "Pick a colour from the page (the paper's own colour) – the Eraser then paints with it",
        "Page size – PDF page size – As scanned: the original's own size (a 6×4 inch photo stays 6×4 inches; a phone photo gets A4 width)",
        "Picture quality – Colour and grayscale pages: 90 % and above keep full colour detail (sharp coloured text); 100 % = no loss at all (bigger files). Black & white pages are always sharp and small",
        "Searchable PDF (OCR) – PDF: adds invisible text so you can search and copy it – uses the OCR languages of the OCR tool. The text is read when you save (the line beside the box says so); a PDF saved without it gets *Make it searchable now* in the result line – one click, the same file.",
        "Your last choices – The scan window opens with the choices of your last scan (scanner, resolution, colour, area, the new-page options, format, Searchable, the folder and name pattern). Saved option sets stay for choices you switch between.",
        "Photos of pages – A page photographed with a phone becomes like a scan: curved lines made straight (only when the lines show a clear bend), the shadow and uneven light taken out, faint ruled lines and streaks removed while the writing over them stays, and strokes of one even weight – no thick “bold” patches where the photo was blurred. The look Original leaves the photo as it was.",
        "Keep the scanner's own files – Also save the pictures exactly as the scanner sent them (e.g. 48-bit PNG / TIFF) in a folder next to your file – untouched, for other photo programs",
        "Auto-save each scan – Every scan is saved at once into the folder with the name pattern – no dialog",
        "File name pattern – File names: {date}, {time} and {n} (counts up) are filled in",
        "Password – Saved PDFs get a password (AES-256) – asked once, kept only while the app is open",
        "Open in Edit text & pictures – Save the pages as a PDF in the auto-save folder (named by the pattern) and open it in Edit text & pictures – fix text, add or remove pages, insert more scans",
        "Sheet – None: the page is just the scans and the gap · A4 / Letter / Legal: the scans centred on that sheet, at their real size (made smaller only if they don't fit)"
    ],
    "quick": [
        "The words on screen, timed to the speech (the speech model, 145 MB, is downloaded the first time)",
        # Phase 108 – automatic enhancement
        "Fix colour & light – the real colours back: white walls white (some of the light's warmth kept), a red shirt "
        "red, skin skin; true blacks, soft highlights, crisper detail. Log and HDR clips (phones, Sony, Panasonic, "
        "Canon, Fujifilm, Nikon, Apple Log) are found by themselves. All on this PC.",
        "Look – a style on top of the natural colours: Cinematic warm, Teal & orange, Film (grain and a soft glow "
        "around lights) or Soft / moody. Unticked: natural only. It needs Fix colour & light ticked.",
        "Source – Auto reads the file and the picture. If the camera named is wrong, pick yours; Log (other camera) is "
        "for DJI, Samsung, GoPro and other flat profiles.",
        "Noise – Auto cleans only when the grain will show after the correction. Best is cleaner and about three times "
        "slower.",
        "Save each enhanced… – every clip corrected and cleaned as its own file, nothing cut or joined; the originals "
        "are never changed.",
    ],
    "app": [
        "The ? at the top of every page opens its part of Help & tips.",
        "Next step – when a download or a recording is ready, a bar under the page offers what people usually do next: a video – Make a Short, Make it look good, Edit in the Editor; a scanned PDF – Make it searchable; a book – Read. It goes away by itself; Settings field next_steps turns it off.",
        "Pages open at once – while you aren't using the app for a moment, it makes the bigger pages (Video & Audio, PDF Tools, Library, Player) ahead, one at a time. If the window ever stops answering for 2 seconds, the place in the app's code is written to freezes.log (in the app's data folder, never sent) – it goes into Settings → Updates & health → Make a report for the developer.",
        "Find anything (Ctrl+K, or Ctrl+Shift+F) – find a tool, an action or one of your files. Tab to the box at the top of the side menu (or click the menu) and just type."
        "Two-sided by hand – A printer that prints on one side: print the front sides, put the printed stack back in the tray turned over, then print the back sides",
        "Skins – Settings → General → Skin: the new colours, icons and title bar come at once – no restart.",
        "Lists of files (Images, Convert) – Ctrl+Z brings back files taken off the list (or takes off the ones just added); Ctrl+Y does it again."
    ],
    "convert": [
        "Fill from file names – “01 - Artist - Title.mp3” → track, artist and title (only empty boxes are filled)"
    ],
    "player": [
        "A-B loop (L): press once at the start, once at the end – it repeats that part; press again to stop"
    ],
    "downloads": [
        "Save as article – For news stories and blog posts: the article text and its pictures, without menus and ads. What the site keeps for subscribers isn't saved this way – save those from your browser (extension: right-click → Save this article).",
        "Finished files – Point at a row: the icons at the end show the folder, or open it in Rangvo (Player, Reader, PDF Tools, Images). A double-click opens it in Rangvo; Settings → After download can make it Windows' own program instead.",
        "Tidy video names – Names like “36K views · 12K reactions | Song | Page” are saved as “Song” (Bengali and Hindi counts too); a name that is only hashtags stays. Settings → After download turns it off."
    ],
    "library": [
        "Find more books – Searches Find Files' free, legal sources (public-domain and open-access books, libraries). Most new books are under copyright – then you'll find none, and Open Library's lending or a bookshop is the way.",
        "× on Continue reading – Takes the book off the card (your page and history stay); it comes back when you open it again.",
        "Author not known – Books whose file names no real author (“Unknown”, “Anonymous”, “Microsoft Office User”, “admin” …) are listed last, under a thin line.",
        "PDFs from outside – The first PDF opened from Explorer, a drop or Downloads asks: Read it (the Reader) or Edit it (PDF Tools). Change it in Settings → After download."
    ]
}
