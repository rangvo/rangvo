// "Take exactly this" (Phase 142, step 2): point at one file or video on the page, click, and Rangvo fetches that one.
// Put into the page (and the players embedded in it) only when you ask for it, and gone again after the click or Esc.
// A clear sheet lies over the page meanwhile, so the click never presses the page's own buttons or opens its links.
// It never guesses: when it can't tell which video belongs to the player you point at, it says so.
(() => {
  if (window.__rangvoPick) { window.__rangvoPick.start(); return; }
  const ext = globalThis.browser || globalThis.chrome;
  const TOP = window === window.top;
  const FILE = /\.(pdf|epub|mobi|azw3|djvu|cbz|cbr|docx?|xlsx?|pptx?|odt|ods|odp|rtf|txt|csv|zip|rar|7z|tar|t?gz|bz2|xz|iso|img|exe|msi|apk|dmg|deb|rpm|jar|appimage|mp3|m4a|aac|flac|wav|ogg|opus|wma|mp4|m4v|mkv|webm|mov|avi|wmv|flv|mpe?g|srt|vtt|ass|torrent|jpe?g|png|gif|webp|avif|svg|tiff?|bmp|psd|ai|ttf|otf|woff2?|stl|obj|gpx|kml|ipynb|bib|ris)$/i;
  const VIDEO = /\.(mp4|m4v|mkv|webm|mov|avi|wmv|flv|mpe?g|m3u8|mpd)$/i;
  const AUDIO = /\.(mp3|m4a|aac|flac|wav|ogg|opus|wma)$/i;
  const IMAGE = /\.(jpe?g|png|gif|webp|avif|svg|tiff?|bmp)$/i;
  // the address of ONE video or post on the big sites (host, path + query)
  const OWN = [
    [/(^|\.)youtube(-nocookie)?\.com$/, /^\/(watch\?(.*&)?v=|shorts\/|live\/|embed\/)[\w-]{6,}/],
    [/^youtu\.be$/, /^\/[\w-]{6,}/],
    [/(^|\.)instagram\.com$/, /^\/([\w.]+\/)?(p|reels?|tv)\/[\w-]{5,}/],
    [/(^|\.)(x|twitter)\.com$/, /^\/\w+\/status\/\d+/],
    [/(^|\.)facebook\.com$/, /^\/(watch\/?\?(.*&)?v=\d+|reel\/\d+|[^/]+\/videos\/([^/]+\/)?\d+|share\/[vr]\/[\w-]+|video\.php\?(.*&)?v=\d+)/],
    [/(^|\.)tiktok\.com$/, /^\/@[\w.-]+\/video\/\d+/],
    [/(^|\.)vimeo\.com$/, /^\/((video|channels\/[^/]+|groups\/[^/]+\/videos|ondemand\/[^/]+)\/)?\d{5,}/],
    [/(^|\.)dailymotion\.com$/, /^\/(embed\/)?video\/\w+/],
    [/(^|\.)reddit\.com$/, /^\/(r|user)\/[^/]+\/comments\/\w+/],
    [/(^|\.)twitch\.tv$/, /^\/(videos\/\d+|[^/]+\/clip\/[\w-]+)/],
    [/(^|\.)bilibili\.com$/, /^\/video\/\w+/],
    [/(^|\.)linkedin\.com$/, /^\/(posts\/|feed\/update\/)[^/]+/],
    [/(^|\.)threads\.(net|com)$/, /^\/@[\w.]+\/post\/[\w-]+/],
    [/(^|\.)soundcloud\.com$/, /^\/(?!you|discover|search|stream)[\w-]+\/(?!sets$|tracks$|likes$)[\w-]+$/]
  ];
  // pages that show the posts of many people under one address
  const FEED = /(^|\.)(x|twitter|facebook|instagram|threads|reddit|linkedin|tiktok)\.(com|net)$/;
  // links that hand over a file although their address doesn't end in a file name
  const HANDS_OVER = /(drive\.google\.com\/(file\/d\/|uc\?|open\?)|docs\.google\.com\/(document|spreadsheets|presentation|drawings)\/d\/|dropbox\.com\/(s|scl)\/|mediafire\.com\/file\/|arxiv\.org\/pdf\/|archive\.org\/download\/[^/]+\/[^/]+)/i;
  const DOWNLOAD = /(^|[/?&=_.-])(download|dl|getfile|attachment|export)([/?&=_.-]|$)/i;

  let on = false, sheet = null, frame = null, box = null, said = null, now = null, asked = new Map(), timer = 0;
  let taken = 0, queued = null, busy = false, inner = false, overFrame = false, told = new WeakSet();

  // ------------------------------------------------------------------ small helpers
  const web = (u) => { if (!u) return null; try { const x = new URL(u, document.baseURI); return /^https?:$/.test(x.protocol) ? x : null; } catch (e) { return null; } };
  const words = (t, n = 90) => (t || "").replace(/\s+/g, " ").trim().slice(0, n);
  const time = (s) => { s = Math.round(s); const p = (n) => String(n).padStart(2, "0");
    return s >= 3600 ? `${Math.floor(s / 3600)}:${p(Math.floor(s % 3600 / 60))}:${p(s % 60)}` : `${Math.floor(s / 60)}:${p(s % 60)}`; };
  const size = (n) => { const u = ["B", "KB", "MB", "GB"]; let i = 0; while (n >= 1024 && i < 3) { n /= 1024; i++; } return `${n.toFixed(i > 1 ? 1 : 0)} ${u[i]}`; };
  const last = (x) => { const s = x.pathname.split("/").filter(Boolean).pop() || ""; try { return decodeURIComponent(s); } catch (e) { return s; } };
  const pathq = (x) => x.pathname + x.search;
  const isOwn = (x) => !!x && OWN.some(([h, p]) => h.test(x.hostname) && p.test(pathq(x)));
  // two links to the same video (…/status/1/photo/1 and …/status/1) are one
  const same = (x) => { const r = OWN.find(([h, p]) => h.test(x.hostname) && p.test(pathq(x)));
    const m = r && pathq(x).match(r[1]); return x.hostname.replace(/^(www|m)\./, "") + (m ? m[0] : pathq(x)); };
  const up = (el) => el && (el.parentElement || (el.getRootNode && el.getRootNode().host) || null);
  const near = (el, test) => { for (let e = el, i = 0; e && i < 40; e = up(e), i++) if (test(e)) return e; return null; };
  const inside = (r, x, y) => x >= r.left && x <= r.right && y >= r.top && y <= r.bottom;
  const seen = (r) => Math.max(0, Math.min(r.right, innerWidth) - Math.max(r.left, 0)) * Math.max(0, Math.min(r.bottom, innerHeight) - Math.max(r.top, 0));

  function shadow(el) {
    try {
      if (el.openOrClosedShadowRoot) return el.openOrClosedShadowRoot;                       // Firefox
      if (ext.dom && ext.dom.openOrClosedShadowRoot && el instanceof HTMLElement) return ext.dom.openOrClosedShadowRoot(el);
    } catch (e) { /* not an element that can have one */ }
    return el.shadowRoot || null;
  }

  // everything under the point, the topmost first, also inside web components
  function under(x, y) {
    const out = [];
    const look = (root, depth) => {
      for (const el of root.elementsFromPoint(x, y)) {
        if (el === sheet || out.includes(el)) continue;
        const s = depth < 6 && shadow(el);
        if (s && s.elementsFromPoint) look(s, depth + 1);
        if (!out.includes(el)) out.push(el);
      }
    };
    look(document, 0);
    return out.slice(0, 60);
  }

  function players() {
    const out = [];
    const look = (root, depth) => {
      out.push(...root.querySelectorAll("video"));
      if (depth < 3) for (const el of root.querySelectorAll("*")) if (el.tagName.includes("-")) { const s = shadow(el); if (s) look(s, depth + 1); }
    };
    look(document, 0);
    return out.filter((v) => { const r = v.getBoundingClientRect(); return r.width >= 120 && r.height >= 68 && getComputedStyle(v).visibility !== "hidden"; });
  }

  // ------------------------------------------------------------------ what is under the mouse?
  function heading(el, stop) {
    for (let e = el, i = 0; e && i < 8 && e !== document.body; e = up(e), i++) {
      if (stop && stop(e)) break;
      const h = e.querySelector && e.querySelector("h1,h2,h3,h4,[role=heading],#video-title,figcaption");
      const t = h && words(h.innerText || h.getAttribute("title") || h.textContent);
      if (t) return t;
    }
    return "";
  }

  // The page of the video in a card / post: the smallest box around it that names exactly one video and holds no other player.
  function ownPage(v, all) {
    const vr = v.getBoundingClientRect(), area = Math.max(1, vr.width * vr.height);
    for (let e = up(v), i = 0; e && i < 25 && e !== document.body && e !== document.documentElement; e = up(e), i++) {
      if (all.some((o) => o !== v && e.contains(o))) return null;                              // already several posts
      const links = [...(e.tagName === "A" ? [e] : []), ...(e.querySelectorAll ? e.querySelectorAll("a[href]") : [])].filter((a) => {
        const x = web(a.href);
        if (!isOwn(x)) return false;
        const r = a.getBoundingClientRect();                        // (suggestions a player shows on itself are other videos)
        const on_it = r.width && r.left >= vr.left - 2 && r.right <= vr.right + 2 && r.top >= vr.top - 2 && r.bottom <= vr.bottom + 2;
        return !on_it || r.width * r.height > area * 0.6;
      });
      if (!links.length) continue;
      const names = new Set(links.map((a) => same(web(a.href))));
      if (names.size === 1) return web(links[0].href);
      const dated = new Set(links.filter((a) => a.querySelector("time")).map((a) => same(web(a.href))));
      return dated.size === 1 ? web(links.find((a) => a.querySelector("time")).href) : null;
    }
    return null;
  }

  function ofPlayer(v) {
    const all = players(), here = web(location.href);
    const t = { kind: "video", el: v, name: "", url: "", page: "", src: "", length: isFinite(v.duration) && v.duration > 0 ? v.duration : 0,
                height: v.videoHeight || 0, picture: v.poster || "" };
    if (v.mediaKeys) return { ...t, why: "Protected video", how: "The site locks it (DRM). Rangvo does not take it." };
    const src = web(v.currentSrc || v.src || (v.querySelector("source[src]") || {}).src || "");
    if (src && !/googlevideo\.com$/.test(src.hostname) && !/\.m4s$/i.test(src.pathname)) t.src = src.href;
    const rest = all.filter((o) => o !== v), mine = seen(v.getBoundingClientRect());
    const main = rest.every((o) => seen(o.getBoundingClientRect()) * 2 <= mine);
    const card = ownPage(v, all);
    if (isOwn(here) && !FEED.test(here.hostname) && main) t.page = here.href;
    else if (card) t.page = card.href;
    else if (isOwn(here) && !rest.length) t.page = here.href;
    else if (main && !FEED.test(here.hostname)) t.page = here.href;                             // the one big player of this page
    t.name = heading(v, (e) => rest.some((o) => e.contains(o))) || (t.page === here.href ? words(document.title) : "");
    if (!t.page && !t.src)
      return { ...t, why: "Not sure which one", how: "Open this video on its own page, then point again." };
    if (!t.src && !v.currentSrc && !v.readyState && !isOwn(web(t.page || ""))) t.unplayed = true;   // (asked for the player's streams at the click)
    return t;
  }

  function badge(el) {                                              // "3:42" on a video's picture
    const box_ = el.getBoundingClientRect();                         // (only words that lie on the picture: "10:30" in a news line is a time of day)
    for (let e = el, i = 0; e && i < 5 && e !== document.body; e = up(e), i++) {
      if (!e.querySelectorAll) break;
      const all = e.querySelectorAll("*");
      if (all.length > 300) break;
      for (const n of all) {
        const m = n.childElementCount < 4 && (n.innerText || "").trim().match(/^(?:\d{1,2}:)?\d{1,2}:\d{2}$/);
        if (!m) continue;
        const r = n.getBoundingClientRect();
        if (r.width && r.left >= box_.left - 2 && r.right <= box_.right + 2 && r.top >= box_.top - 2 && r.bottom <= box_.bottom + 2) return m[0];
      }
    }
    return "";
  }

  function ofLink(a, img) {
    const href = a.href && a.href.baseVal !== undefined ? a.href.baseVal : a.href;
    if (/^magnet:/i.test(href || "")) return { kind: "file", el: a, url: href, name: words(a.innerText) || "Torrent", type: "Torrent" };
    const x = web(href);
    if (!x) return null;
    const file = last(x), saveAs = a.getAttribute("download");
    const text = words(a.innerText) || words(a.getAttribute("aria-label") || a.title);
    if (isOwn(x)) {
      const card = near(a, (e) => e !== a && e.parentElement && e.parentElement.children.length > 1) || a;
      const long = words(a.title || a.getAttribute("aria-label") || "");
      return { kind: "video", el: img || a, page: x.href, name: words(img && img.alt) || long || (text && !/^[\d:.\s]+$/.test(text) ? text : "") || heading(card),
               clock: badge(img || a), picture: img ? img.currentSrc || img.src : "" };
    }
    if (FILE.test(file) || VIDEO.test(file)) {
      if (img && IMAGE.test(file)) return { kind: "image", el: img, url: x.href, name: saveAs || file, ask: true, shown: ofImage(img) };
      return { kind: "file", el: a, url: x.href, name: saveAs || file, type: (file.match(/\.([^.]+)$/) || ["", "file"])[1].toUpperCase(), ask: true };
    }
    if (saveAs !== null || HANDS_OVER.test(x.href) || DOWNLOAD.test(pathq(x)) || /\bdownload\b/i.test(text))
      return { kind: "file", el: a, url: x.href, name: saveAs || text || file, type: "File", ask: true, unsure: saveAs === null && !HANDS_OVER.test(x.href) };
    const clock = img && badge(img);
    if (clock) return { kind: "video", el: img, page: x.href, name: words(img.alt) || heading(a) || text, clock, picture: img.currentSrc || img.src };
    return null;
  }

  function ofImage(i) {
    let u = i.currentSrc || i.src;
    const wiki = (u || "").match(/^(https:\/\/upload\.wikimedia\.org\/.+)\/thumb(\/.\/..\/[^/]+)\/[^/]+$/);
    if (wiki) return { kind: "image", el: i, url: wiki[1] + wiki[2], name: last(web(wiki[1] + wiki[2])), ask: true };      // (the picture itself, not its small copy)
    const best = (i.srcset || "").split(/,\s+/).map((s) => s.trim().split(/\s+/)).filter((p) => p[0])
      .sort((a, b) => parseFloat(b[1] || 1) - parseFloat(a[1] || 1))[0];
    if (best) u = best[0];
    const x = web(u);
    if (!x) return null;
    return { kind: "image", el: i, url: x.href, name: words(i.alt) || last(x), wide: best ? 0 : i.naturalWidth, high: best ? 0 : i.naturalHeight, ask: true };
  }

  function whole() {                                                // the tab itself is a file (a PDF, a picture, a film)
    const type = document.contentType || "";
    if (!type || /html|xml/.test(type) && type !== "image/svg+xml") return null;
    const x = web(location.href);
    return x && { kind: /^image/.test(type) ? "image" : /^video/.test(type) ? "video" : "file", el: document.documentElement, url: x.href, src: /^video/.test(type) ? x.href : "",
                  name: last(x) || words(document.title), type: (type.split("/")[1] || "file").toUpperCase(), ask: true };
  }

  function thingAt(x, y) {
    const file = whole();
    if (file) return file;
    const els = under(x, y);
    const f = els[0];
    if (f && /^I?FRAME$/.test(f.tagName)) return { frame: f };
    const vids = players().filter((v) => inside(v.getBoundingClientRect(), x, y)).sort((a, b) => a.getBoundingClientRect().width - b.getBoundingClientRect().width);
    let img = els.find((e) => e.tagName === "IMG" && e.getBoundingClientRect().width >= 48 && e.getBoundingClientRect().height >= 48);
    const link = els.map((e) => near(e, (a) => /^a$/i.test(a.tagName) && a.href)).find(Boolean);
    if (img && link && !link.contains(img)) {                       // (a clear link laid over the picture, or a small one on it)
      const a = link.getBoundingClientRect(), r = img.getBoundingClientRect();
      if (a.width * a.height < r.width * r.height * 0.5) img = null;
    }
    const byLink = link && ofLink(link, img);
    if (byLink && byLink.kind === "file") return byLink;
    if (vids.length) return ofPlayer(vids[0]);
    if (byLink) return byLink;
    const sound = els.find((e) => e.tagName === "AUDIO");
    if (sound) {
      const s = web(sound.currentSrc || sound.src || (sound.querySelector("source[src]") || {}).src || "");
      return s ? { kind: "file", el: sound, url: s.href, name: heading(sound) || last(s), type: "Sound", length: isFinite(sound.duration) ? sound.duration : 0, ask: true }
               : { kind: "file", el: sound, why: "Play it for a moment", how: "The page has not loaded the sound yet." };
    }
    if (img) return ofImage(img);
    for (const e of els.slice(0, 4)) {
      const m = getComputedStyle(e).backgroundImage.match(/^url\("?(https?:[^")]+)"?\)/), r = e.getBoundingClientRect();
      if (m && r.width >= 100 && r.height >= 60 && r.width * r.height < innerWidth * innerHeight * 0.7)
        return { kind: "image", el: e, url: m[1], name: words(e.getAttribute("aria-label")) || last(web(m[1])), ask: true };
    }
    const b = els.slice(0, 4).map((e) => near(e, (n) => /^(BUTTON|INPUT)$/.test(n.tagName) || n.getAttribute("role") === "button")).find(Boolean);
    if (b && /download|save|get/i.test((b.innerText || "") + (b.value || "") + (b.getAttribute("aria-label") || "")))
      return { kind: "none", el: b, why: "A button of the page", how: "Press Esc and click it as usual. Rangvo catches the file." };
    return { kind: "none", el: null, why: "No file here", how: "Point at a file, a picture or a video." };
  }

  // ------------------------------------------------------------------ the outline and its words
  function make(tag, css, parent) {
    const e = document.createElement(tag);
    e.style.cssText = css;
    if (parent) parent.append(e);
    return e;
  }

  function build() {
    if (sheet) return;
    sheet = document.createElement("div");
    sheet.id = "rangvo-pick";
    sheet.style.cssText = "all:initial;position:fixed;inset:0;width:100vw;height:100vh;margin:0;padding:0;border:0;background:transparent;z-index:2147483647;cursor:default;";
    const root = sheet.attachShadow({ mode: "closed" });
    const pill = "position:fixed;background:#1c1f26;color:#e6e8ee;border:1px solid #2e3342;border-radius:7px;padding:8px 11px;font:13px/1.45 'Segoe UI',system-ui,sans-serif;pointer-events:none;box-shadow:0 3px 12px rgba(0,0,0,.35);";
    frame = make("div", "position:fixed;box-sizing:border-box;border:3px solid #4f8cff;border-radius:9px;pointer-events:none;display:none;", root);
    box = make("div", pill + "display:none;max-width:min(420px,calc(100vw - 24px));", root);
    box.first = make("div", "white-space:nowrap;overflow:hidden;text-overflow:ellipsis;", box);
    box.kind = make("b", "font-weight:600;", box.first);
    box.rest = make("span", "", box.first);
    box.hint = make("div", "color:#8b93a7;", box);
    if (TOP) {
      said = make("div", pill + "top:14px;right:18px;", root);
      said.first = make("b", "font-weight:600;", said);
      make("span", "color:#8b93a7;margin-left:9px;", said).textContent = "Esc stops";
    }
  }

  const KIND = { video: "Video", image: "Picture", file: "File" };

  function words_of(t) {
    const kind = t.why || (t.kind === "file" ? t.type || "File" : KIND[t.kind]);
    if (t.why) return [kind, "", t.how];
    const facts = [t.length ? time(t.length) : t.clock || "", t.height ? `${t.height}p` : "", t.wide ? `${t.wide} × ${t.high}` : "", t.size ? size(t.size) : "", t.name];
    return [kind, facts.filter(Boolean).map((s) => ` · ${s}`).join(""), t.unsure ? "Checking what this link gives…" : "Click to download with Rangvo"];
  }

  function draw(t, x, y) {
    if (!sheet) return;
    const r = t && t.el && t.el !== document.documentElement && t.kind !== "none" ? t.el.getBoundingClientRect() : null;
    if (r && r.width) {
      const l = Math.max(1, r.left - 5), o = Math.max(1, r.top - 5);
      frame.style.cssText += `display:block;left:${l}px;top:${o}px;width:${Math.min(innerWidth - 1, r.right + 5) - l}px;height:${Math.min(innerHeight - 1, r.bottom + 5) - o}px;`;
    } else frame.style.display = "none";
    if (!t || t.frame) { box.style.display = "none"; return; }
    const [k, rest, hint] = words_of(t);
    box.kind.textContent = k; box.rest.textContent = rest; box.hint.textContent = hint;
    box.style.display = "block";
    const b = box.getBoundingClientRect();
    box.style.left = Math.max(8, Math.min(x + 16, innerWidth - b.width - 10)) + "px";
    box.style.top = (y + 22 + b.height > innerHeight - 6 ? Math.max(6, y - b.height - 14) : y + 22) + "px";
  }

  // ------------------------------------------------------------------ the size (or the refusal) of a plain file
  function ask(t) {
    if (!t.ask || !/^https?:/.test(t.url)) return;
    const had = asked.get(t.url);
    if (had) { if (had.done) learn(t, had.done); return; }
    clearTimeout(timer);
    timer = setTimeout(async () => {
      const url = t.url, got = await answer(url);
      if (on && !busy && now && now.url === url) { learn(now, got); draw(now, mx, my); }
    }, 140);
  }

  function answer(url) {                                             // (asked once for each address)
    let a = asked.get(url);
    if (!a) {
      a = {};
      a.wait = Promise.race([ext.runtime.sendMessage({ type: "pick-look", url }).catch(() => ({})), new Promise((r) => setTimeout(r, 4000, {}))])
        .then((r) => (a.done = r || {}));
      asked.set(url, a);
    }
    return a.wait;
  }

  function learn(t, a) {
    if (a.page && t.shown) { Object.assign(t, t.shown, { shown: null }); return; }        // the link leads to the picture's page: the picture itself
    if (a.size > 0) t.size = a.size;
    if (a.name && (t.unsure || t.type === "File")) t.name = a.name;
    if (a.login) { t.why = "Sign in first"; t.how = "Sign in on this page yourself, then point again."; }
    else if (a.page && t.kind === "file") { t.why = "Opens a page, not a file"; t.how = "Press Esc, open it, then point at the file there."; }
    t.unsure = false;
  }

  // ------------------------------------------------------------------ mouse, keys
  let mx = 0, my = 0;
  function look() {
    queued = null;
    if (!on || busy) return;
    const t = thingAt(mx, my);
    if (t.frame) {                                                  // an embedded player: its own copy of this script goes on
      if (!told.has(t.frame)) { told.add(t.frame); ext.runtime.sendMessage({ type: "pick-frames" }).catch(() => {}); }
      overFrame = true;
      sheet.style.pointerEvents = "none";
      now = null;
      draw(null);
      return;
    }
    if (now && t.el === now.el && t.url === now.url && t.page === now.page) { draw(now, mx, my); return; }
    now = t;
    ask(t);
    draw(t, mx, my);
  }

  function move(e) {
    if (!on) return;
    mx = e.clientX; my = e.clientY;
    if (overFrame) { overFrame = false; sheet.style.pointerEvents = "auto"; }
    if (!inner) { inner = true; ext.runtime.sendMessage({ type: "pick-here" }).catch(() => {}); }
    if (!queued) queued = requestAnimationFrame(look);
    e.stopImmediatePropagation();
  }

  function hold(e) {                                                // nothing of the page is pressed while you point
    if (!on || overFrame) return;
    e.preventDefault();
    e.stopImmediatePropagation();
    if (e.type === "contextmenu") stop(true);
    if (e.type !== "click" || !e.isTrusted || busy) return;
    mx = e.clientX; my = e.clientY;
    if (queued) { cancelAnimationFrame(queued); queued = null; }
    look();
    if (now && !now.why && now.kind !== "none") take(now, e.shiftKey);
  }

  function key(e) {
    if (!on || e.key !== "Escape") return;
    e.preventDefault();
    e.stopImmediatePropagation();
    stop(true);
  }

  function wheel(e) {                                               // the page scrolls as usual, boxes inside it too
    if (!on || overFrame) return;
    const from = under(e.clientX, e.clientY)[0];
    const el = near(from, (n) => n !== document.body && n !== document.documentElement && n.scrollHeight > n.clientHeight + 4 &&
      /(auto|scroll|overlay)/.test(getComputedStyle(n).overflowY));
    if (!el) return;
    const was = el.scrollTop;
    el.scrollTop += e.deltaMode === 1 ? e.deltaY * 32 : e.deltaY;
    if (el.scrollTop !== was) e.preventDefault();
  }

  const moved = () => { if (on && !overFrame && !queued) queued = requestAnimationFrame(look); };
  const gone = () => { if (on && !busy) { inner = false; now = null; draw(null); } };
  const HOLD = ["pointerdown", "pointerup", "mousedown", "mouseup", "click", "dblclick", "auxclick", "contextmenu", "touchstart", "touchend", "dragstart"];

  function listen(add) {
    const f = (add ? window.addEventListener : window.removeEventListener).bind(window);
    for (const n of HOLD) f(n, hold, { capture: true, passive: false });
    f("mousemove", move, true);
    f("pointermove", move, true);
    f("keydown", key, true);
    f("wheel", wheel, { capture: true, passive: false });
    f("scroll", moved, true);
    (add ? document.documentElement.addEventListener : document.documentElement.removeEventListener).call(document.documentElement, "mouseleave", gone);
  }

  async function take(t, more) {
    busy = true;
    const say = (a, b) => { box.kind.textContent = a; box.rest.textContent = ""; box.hint.textContent = b; };
    if (t.ask && /^https?:/.test(t.url)) {                            // is it really a file? (known already when you waited a moment)
      say("Checking…", t.name || "");
      clearTimeout(timer);
      learn(t, await answer(t.url));
      if (!on) return;
      if (t.why) { busy = false; now = t; draw(t, mx, my); return; }
    }
    say("Sending to Rangvo…", t.name || "");
    let r = null;
    const thing = { kind: t.kind, url: t.url || "", page: t.page || "", src: t.src || "", name: t.name || "", length: Math.round(t.length || 0), clock: t.clock || "",
                    picture: /^https?:/.test(t.picture || "") ? t.picture : "", size: t.size || 0, unplayed: !!t.unplayed, frameUrl: location.href, title: document.title };
    try { r = await ext.runtime.sendMessage({ type: "pick-take", thing, more }); } catch (e) { /* the extension was reloaded */ }
    if (!on) return;
    if (r && r.ok && more) { taken++; if (said) said.first.textContent = `✓ ${taken} taken. Point at the next one`; }
    if (r && r.ok) say("✓ Rangvo has it", more ? "Point at the next one, or press Esc" : t.name || "");
    else say((r && r.why) || "Rangvo didn't answer", (r && r.how) || "Start Rangvo and point again.");
    const ok = r && r.ok;
    if (ok && more) { busy = false; return; }                       // (the next one can be taken at once)
    setTimeout(() => { busy = false; if (ok && !more) stop(true); }, ok ? 900 : 1600);
  }

  function start() {
    build();
    if (on) return;
    if (said) said.first.textContent = "Point at a file or video";
    on = true; taken = 0; busy = false; now = null; inner = false; overFrame = false; asked = new Map(); told = new WeakSet();
    sheet.style.pointerEvents = "auto";
    frame.style.display = "none"; box.style.display = "none";
    document.documentElement.append(sheet);
    try { sheet.popover = "manual"; sheet.showPopover(); } catch (e) { /* an older browser: the z-index is enough */ }
    listen(true);
    if (TOP) window.focus();
  }

  function stop(tell) {
    if (!on) return;
    on = false;
    clearTimeout(timer);
    listen(false);
    sheet.remove();
    if (tell) ext.runtime.sendMessage({ type: "pick-stop" }).catch(() => {});
  }

  ext.runtime.onMessage.addListener((m) => {
    if (m && m.type === "pick-off") stop(false);
    if (m && m.type === "pick-elsewhere" && on && !busy) { inner = false; now = null; draw(null); }     // the mouse is in another frame
  });
  window.__rangvoPick = { start, stop, thingAt, get on() { return on; }, get now() { return now; } };
  start();
})();
