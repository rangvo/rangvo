// Works in Chrome/Edge/Brave/Opera (chrome.*) and Firefox (browser.*, promise based)
const ext = globalThis.browser || globalThis.chrome;
// Rangvo (formerly Universal Downloader Pro) – browser extension (Chrome / Edge / Brave / Opera / Firefox, Manifest V3)
// Talks to the desktop app through the browser's native messaging (host "com.udp.desktop", registered by the
// app – no network port; the app starts by itself when needed). Only if that isn't available (an older app
// version) it tries the app's local HTTP port, which is off unless switched on in the app's settings.

const HOST = "com.udp.desktop";
const DEFAULTS = {
  enabled: true,        // capture browser downloads
  ask: true,            // show the app's "Add download" dialog (false = start directly)
  port: 47123,          // only for the HTTP fallback
  minSizeKB: 0,         // don't capture files smaller than this (0 = capture all)
  skipExts: "",         // e.g. "pdf, jpg" – extensions to leave to the browser
  buttonMode: "all",    // the Download button on videos: "all" sites except `sites` | "allow" only `sites` | "off"
  sites: "",            // domains, e.g. "youtube.com, example.org"
  grabText: "",         // grab filter: words to keep, -words to hide, or re:expression
  grabMinImg: 0,        // "Download all images": skip pictures smaller than this (px, width and height)
  shareLogins: true     // the app may ask for one site's cookies when a link added in the app starts
};

async function cfg() {
  const stored = await ext.storage.local.get(DEFAULTS);
  return { ...DEFAULTS, ...stored };
}

const CMD = { "/ping": "ping", "/add": "add", "/grab": "grab", "/show": "show", "/article": "article" };

async function api(path, body) {
  let reply;
  try {
    reply = await ext.runtime.sendNativeMessage(HOST, { ...(body || {}), cmd: CMD[path] });
  } catch (e) {
    reply = undefined;                     // the app's link isn't registered (older app): try the HTTP port
  }
  if (reply !== undefined) {
    if (reply && reply.running !== false && !reply.error) connectLink();   // (the app is up: keep the login link)
    if (!reply || reply.error) return null;
    return reply;                          // (ping: {running: false} when the app isn't open yet)
  }
  return httpApi(path, body);
}

async function httpApi(path, body) {
  const { port } = await cfg();
  const ctrl = new AbortController();
  const timer = setTimeout(() => ctrl.abort(), 3000);
  try {
    const r = await fetch(`http://127.0.0.1:${port}${path}`, {
      method: body ? "POST" : "GET",
      headers: body ? { "Content-Type": "application/json", "X-UDP": "1" } : { "X-UDP": "1" },
      body: body ? JSON.stringify(body) : undefined,
      signal: ctrl.signal
    });
    return r.ok ? await r.json() : null;
  } catch (e) {
    return null;
  } finally {
    clearTimeout(timer);
  }
}

async function cookiesFor(url) {
  try {
    const list = await ext.cookies.getAll({ url });
    return list.map(c => `${c.name}=${c.value}`).join("; ");
  } catch (e) {
    return "";
  }
}

// (a link with a broken %-code must not break the whole grab – Phase 26)
function safeDecode(u) {
  try { return decodeURIComponent(u); } catch (e) { return u; }
}

function basename(path) {
  if (!path) return "";
  return path.split(/[\\/]/).pop();
}

function notify(title, message) {
  ext.notifications.create({
    type: "basic", iconUrl: "icons/icon128.png", title, message
  });
}

async function sendLinks(urls, extra = {}) {
  const c = await cfg();
  const first = urls[0] || "";
  const res = await api("/add", {
    urls,
    referer: extra.referer || "",
    cookies: extra.cookies ?? (first ? await cookiesFor(first) : ""),
    cookie_url: extra.cookieUrl || first,   // (whose login it is: the app sends it to that website only – Phase 26)
    filename: extra.filename || "",
    user_agent: navigator.userAgent,
    kind: extra.kind || null,
    ask: extra.ask ?? c.ask
  });
  if (!res) notify("Rangvo", "The app didn't answer. Start it (or update it) and try again.");
  return !!res;
}

// ------------------------------------------------------------ capture downloads
const bypassOnce = new Set();   // "download with the browser instead"

ext.downloads.onCreated.addListener(async (item) => {
  const c = await cfg();
  if (!c.enabled || item.byExtensionId === ext.runtime.id) return;
  const url = item.finalUrl || item.url;
  if (!/^(https?|ftp):/i.test(url)) return;            // blob:, data:, file: stay in the browser
  if (bypassOnce.has(url) || bypassOnce.has(item.url)) {
    bypassOnce.delete(url); bypassOnce.delete(item.url);
    return;
  }
  if (c.minSizeKB > 0 && item.fileSize > 0 && item.fileSize < c.minSizeKB * 1024) return;
  const name = basename(item.filename) || url.split(/[?#]/)[0].split("/").pop();
  const fileExt = (name.includes(".") ? name.split(".").pop() : "").toLowerCase();
  const skip = c.skipExts.split(/[\s,;]+/).map(s => s.replace(/^\./, "").toLowerCase()).filter(Boolean);
  if (fileExt && skip.includes(fileExt)) return;

  // Pause first, then hand over. If the app doesn't answer, the browser continues.
  try { await ext.downloads.pause(item.id); } catch (e) { /* may already be finished */ }
  const ok = await api("/add", {
    url,
    referer: item.referrer || "",
    cookies: await cookiesFor(url),
    cookie_url: url,
    filename: basename(item.filename),
    user_agent: navigator.userAgent,
    ask: c.ask
  });
  if (ok) {
    try { await ext.downloads.cancel(item.id); } catch (e) {}
    try { await ext.downloads.erase({ id: item.id }); } catch (e) {}
  } else {
    try { await ext.downloads.resume(item.id); } catch (e) {}
  }
});

// ------------------------------------------------------------ context menus
ext.runtime.onInstalled.addListener(async () => {
  const old = await ext.storage.local.get({ videoButton: true, buttonMode: null });
  if (old.buttonMode === null && old.videoButton === false) await ext.storage.local.set({ buttonMode: "off" });
  updateVideoButton();
  ext.contextMenus.removeAll(() => {
    ext.contextMenus.create({ id: "udp-link", title: "Download with Rangvo",
      contexts: ["link", "video", "audio", "image"] });
    ext.contextMenus.create({ id: "udp-selection", title: "Download all links in the selection",
      contexts: ["selection"] });
    ext.contextMenus.create({ id: "udp-video", title: "Download video from this page",
      contexts: ["page", "video", "frame"] });
    ext.contextMenus.create({ id: "udp-grab", title: "Grab all links on this page (Link Grabber)",
      contexts: ["page", "frame"] });
    ext.contextMenus.create({ id: "udp-images", title: "Download all images on this page…",
      contexts: ["page", "frame", "image"] });
    ext.contextMenus.create({ id: "udp-article", title: "Save this article (PDF / e-book)",
      contexts: ["page", "selection"] });
    ext.contextMenus.create({ id: "udp-browser", title: "Download with the browser instead",
      contexts: ["link"] });
  });
});

// Every link/media URL on the page as the browser shows it (works for JavaScript-built
// pages and pages behind your login, which the app could not read on its own).
function collectPageLinks(minImg) {
  const out = new Set();
  const add = (u) => { try { if (u) out.add(new URL(u, document.baseURI).href); } catch (e) {} };
  document.querySelectorAll("a[href]").forEach(a => add(a.href));
  document.querySelectorAll("img").forEach(i => {
    // (tracking pixels, icons: pictures smaller than the minimum are left out)
    if (minImg > 0 && i.naturalWidth && (i.naturalWidth < minImg || i.naturalHeight < minImg)) return;
    add(i.currentSrc || i.src);
    if (i.srcset) add(i.srcset.split(",").pop().trim().split(" ")[0]);
  });
  document.querySelectorAll("video, audio").forEach(v => { add(v.currentSrc); add(v.src); });
  document.querySelectorAll("source[src], track[src], iframe[src], embed[src]").forEach(e => add(e.src));
  document.querySelectorAll('meta[property="og:video"], meta[property="og:video:url"], meta[name="citation_pdf_url"]')
    .forEach(m => add(m.content));
  return [...out].filter(u => /^(https?|ftp|magnet):/i.test(u)).slice(0, 5000);
}

// Phase 37 – "Save this article": the page exactly as the reader sees it. Scripts, styles, forms and frames are left
// out, and so is everything the page hides from this reader (display:none, visibility:hidden, transparent, blurred
// text, the part of a box cut off below its visible height – how sites hide the subscriber-only part). A subscriber
// sees the whole article, so gets it whole; anyone else gets what they can read. The app then finds the article in it.
function pageAsSeen(maxBytes) {
  const SKIP = new Set(["SCRIPT", "STYLE", "NOSCRIPT", "TEMPLATE", "IFRAME", "FRAME", "SVG", "CANVAS", "VIDEO",
    "AUDIO", "OBJECT", "EMBED", "FORM", "BUTTON", "INPUT", "SELECT", "TEXTAREA", "LINK", "DIALOG"]);
  const KEEP = new Set(["src", "alt", "href", "title", "colspan", "rowspan", "width", "height", "datetime", "class",
    "id", "role", "itemprop", "data-src", "data-original", "data-lazy-src"]);
  const esc = (t) => t.replace(/&/g, "&amp;").replace(/</g, "&lt;").replace(/>/g, "&gt;");
  const q = (t) => String(t).replace(/&/g, "&amp;").replace(/"/g, "&quot;");
  const parts = [];
  let size = 0, full = false;
  const put = (s) => { if (full) return; size += s.length * 3; if (size > maxBytes) { full = true; return; } parts.push(s); };
  const hidden = (cs) => cs.display === "none" || cs.visibility === "hidden" || cs.visibility === "collapse" ||
    parseFloat(cs.opacity) < 0.05 || /blur\(/.test(cs.filter || "");
  function walk(node, limitY) {
    if (full) return;
    if (node.nodeType === 3) { put(esc(node.nodeValue)); return; }
    if (node.nodeType !== 1) return;
    const tag = node.tagName.toUpperCase();
    if (SKIP.has(tag)) return;
    const cs = getComputedStyle(node);
    if (hidden(cs)) return;
    if (limitY !== null && node.getBoundingClientRect().top >= limitY) return;      // below the cut-off line
    let attrs = "";
    for (const a of node.attributes) {
      if (KEEP.has(a.name) && a.value.length < 4000) attrs += ` ${a.name}="${q(a.value)}"`;
    }
    if (tag === "IMG") {
      const real = node.currentSrc || node.src;
      if (real && !real.startsWith("data:")) attrs = attrs.replace(/ src="[^"]*"/, "") + ` src="${q(real)}"`;
      put(`<img${attrs}>`);
      return;
    }
    if (tag === "A" && node.href) attrs = attrs.replace(/ href="[^"]*"/, "") + ` href="${q(node.href)}"`;
    // a box that shows only its top part (overflow hidden, much more inside than shown): only what is visible
    let lim = limitY;
    if ((cs.overflowY === "hidden" || cs.overflow === "hidden") && node.clientHeight > 0 &&
        node.scrollHeight > node.clientHeight + 120 && node.querySelectorAll("p").length >= 2) {
      const cut = node.getBoundingClientRect().top + node.clientHeight;
      lim = lim === null ? cut : Math.min(lim, cut);
    }
    const t = tag.toLowerCase();
    put(`<${t}${attrs}>`);
    for (const c of node.childNodes) walk(c, lim);
    if (!["br", "hr", "wbr"].includes(t)) put(`</${t}>`);
  }
  let head = "<head>";
  head += `<title>${esc(document.title || "")}</title>`;
  document.querySelectorAll("meta[property], meta[name], meta[itemprop]").forEach(m => {
    const k = m.getAttribute("property") ? "property" : m.getAttribute("name") ? "name" : "itemprop";
    if (m.content && m.content.length < 2000) head += `<meta ${k}="${q(m.getAttribute(k))}" content="${q(m.content)}">`;
  });
  document.querySelectorAll('script[type="application/ld+json"]').forEach(s => {
    if (s.textContent.length < 200000) head += `<script type="application/ld+json">${s.textContent.replace(/<\//g, "<\\/")}</script>`;
  });
  head += `<base href="${q(document.baseURI)}"></head>`;
  put(`<!doctype html><html>${head}<body>`);
  walk(document.body, null);
  parts.push("</body></html>");
  return { html: parts.join(""), truncated: full };
}

// "pdf report" = must contain every word · "-thumb -icon" = none of these · "re:…" = a regular expression
function textFilter(pattern) {
  pattern = (pattern || "").trim();
  if (!pattern) return () => true;
  if (/^re:/i.test(pattern)) {
    let rx;
    try { rx = new RegExp(pattern.slice(3).trim(), "i"); }
    catch (e) { const lit = pattern.slice(3).trim().toLowerCase(); return (t) => t.toLowerCase().includes(lit); }
    return (t) => rx.test(t);
  }
  const words = pattern.toLowerCase().split(/\s+/);
  const need = words.filter(w => !w.startsWith("-"));
  const avoid = words.filter(w => w.startsWith("-") && w.length > 1).map(w => w.slice(1));
  return (t) => { t = t.toLowerCase(); return need.every(w => t.includes(w)) && !avoid.some(w => t.includes(w)); };
}

async function grabTab(tab, imagesOnly = false) {
  const c = await cfg();
  let links = [];
  try {
    const [res] = await ext.scripting.executeScript({ target: { tabId: tab.id }, func: collectPageLinks,
                                                       args: [imagesOnly ? (parseInt(c.grabMinImg, 10) || 0) : 0] });
    links = (res && res.result) || [];
  } catch (e) { /* e.g. chrome:// pages – the app will fetch the page itself */ }
  const keep = textFilter(c.grabText);
  links = links.filter(u => keep(safeDecode(u)));
  return api("/grab", { url: tab.url, cookies: await cookiesFor(tab.url), links, images: imagesOnly });
}

// ------------------------------------------------------------ the Download button on videos
// The small script is only put into the sites the user wants it on (or nowhere).
function sitePatterns(sites) {
  return (sites || "").split(/[\s,;]+/)
    .map(s => s.trim().toLowerCase().replace(/^[a-z]+:\/\//, "").replace(/[/:].*$/, "").replace(/^\*\./, ""))
    .filter(s => /^[a-z0-9.-]+\.[a-z]{2,}$/.test(s))
    .flatMap(d => [`*://${d}/*`, `*://*.${d}/*`]);
}

async function updateVideoButton() {
  const c = await cfg();
  try { await ext.scripting.unregisterContentScripts({ ids: ["udp-video"] }); } catch (e) { /* none yet */ }
  if (c.buttonMode === "off") return;
  const pats = sitePatterns(c.sites);
  const reg = { id: "udp-video", js: ["content.js"], runAt: "document_idle", allFrames: false };
  if (c.buttonMode === "allow") {
    if (!pats.length) return;
    reg.matches = pats;
  } else {
    reg.matches = ["http://*/*", "https://*/*"];
    if (pats.length) reg.excludeMatches = pats;
  }
  try { await ext.scripting.registerContentScripts([reg]); }
  catch (e) { console.warn("Rangvo: video button not registered", e); }
}

ext.runtime.onStartup.addListener(updateVideoButton);
ext.storage.onChanged.addListener((ch, area) => {
  if (area === "local" && (ch.buttonMode || ch.sites)) updateVideoButton();
});

function linksInSelection() {
  const sel = window.getSelection();
  const out = new Set();
  if (!sel || sel.rangeCount === 0) return [];
  for (const a of document.querySelectorAll("a[href]")) {
    if (sel.containsNode(a, true)) out.add(a.href);
  }
  return [...out];
}

ext.contextMenus.onClicked.addListener(async (info, tab) => {
  const pageUrl = (tab && tab.url) || info.pageUrl || "";
  if (info.menuItemId === "udp-link") {
    const url = info.linkUrl || info.srcUrl;
    if (url && /^(https?|ftp|magnet):/i.test(url)) {
      await sendLinks([url], { referer: pageUrl, ask: true });
    } else if (url) {
      notify("Rangvo", "This item is embedded in the page (blob/data). Try 'Download video from this page'.");
    }
  } else if (info.menuItemId === "udp-selection") {
    let links = [];
    try {
      const [res] = await ext.scripting.executeScript({ target: { tabId: tab.id }, func: linksInSelection });
      links = (res && res.result) || [];
    } catch (e) { /* page doesn't allow scripts: fall back to text */ }
    if (!links.length) {
      await api("/add", { text: info.selectionText || "", referer: pageUrl, ask: true });
    } else {
      await sendLinks(links, { referer: pageUrl, ask: true, cookies: await cookiesFor(links[0]), cookieUrl: links[0] });
    }
  } else if (info.menuItemId === "udp-video") {
    if (info.srcUrl && /^https?:/i.test(info.srcUrl)) {
      // a <video> with a normal file URL: download that file directly
      await sendLinks([info.srcUrl], { referer: pageUrl, ask: true });
    } else {
      // blob/stream player (YouTube, Instagram, …): let yt-dlp handle the page
      await sendLinks([pageUrl], { kind: "media", referer: pageUrl, ask: true,
                                   cookies: await cookiesFor(pageUrl) });
    }
  } else if (info.menuItemId === "udp-grab") {
    const res = await grabTab(tab);
    if (!res) notify("Rangvo", "The app didn't answer. Start it (or update it) and try again.");
  } else if (info.menuItemId === "udp-images") {
    const res = await grabTab(tab, true);
    if (!res) notify("Rangvo", "The app didn't answer. Start it (or update it) and try again.");
  } else if (info.menuItemId === "udp-article") {
    let page = null;
    try {
      const [res] = await ext.scripting.executeScript({ target: { tabId: tab.id }, func: pageAsSeen, args: [900000] });
      page = res && res.result;
    } catch (e) { /* e.g. the browser's own pages */ }
    if (!page || !page.html) {
      notify("Rangvo", "This page can't be read by extensions (a browser page or a PDF viewer).");
      return;
    }
    const c = await cfg();
    const res = await api("/article", { url: pageUrl, html: page.html,
                                        cookies: c.shareLogins ? await cookiesFor(pageUrl) : "",
                                        user_agent: navigator.userAgent });
    notify("Rangvo", res ? "Saving the article – it appears in the download list."
                                           : "The app didn't answer. Start it (or update it) and try again.");
  } else if (info.menuItemId === "udp-browser") {
    bypassOnce.add(info.linkUrl);
    ext.downloads.download({ url: info.linkUrl });
  }
});

// ------------------------------------------------------------ media sniffer
// Remembers video/audio streams the page loads (like IDM's "download this video" button).
function header(headers, name) {
  const h = (headers || []).find(x => x.name.toLowerCase() === name);
  return h ? h.value : "";
}

async function addMedia(tabId, entry) {
  const key = `media_${tabId}`;
  const data = await ext.storage.session.get(key);
  const list = data[key] || [];
  const norm = entry.url.split("#")[0];
  if (list.some(x => x.url === norm)) return;
  list.unshift({ ...entry, url: norm });
  list.splice(25);
  await ext.storage.session.set({ [key]: list });
  ext.action.setBadgeBackgroundColor({ color: "#4f8cff", tabId });
  ext.action.setBadgeText({ text: String(list.length), tabId });
}

ext.webRequest.onResponseStarted.addListener((d) => {
  if (d.tabId < 0 || !/^https?:/i.test(d.url)) return;
  if (/googlevideo\.com|\.(ts|m4s|aac)(\?|$)|[?&]range=|\/range\//i.test(d.url)) return;   // segments
  const ct = header(d.responseHeaders, "content-type").toLowerCase();
  const len = parseInt(header(d.responseHeaders, "content-length") || "0", 10);
  const manifest = /\.(m3u8|mpd)(\?|$)/i.test(d.url) || /mpegurl|dash\+xml/.test(ct);
  const media = /^(video|audio)\//.test(ct) && (len === 0 || len > 500 * 1024);
  if (!manifest && !media) return;
  addMedia(d.tabId, {
    url: d.url,
    type: manifest ? (ct.includes("dash") || /\.mpd/i.test(d.url) ? "DASH stream" : "HLS stream")
                   : ct.split(";")[0],
    size: len || 0,
    time: Date.now()
  });
}, { urls: ["<all_urls>"], types: ["media", "xmlhttprequest", "other", "object"] }, ["responseHeaders"]);

ext.tabs.onRemoved.addListener((tabId) => ext.storage.session.remove(`media_${tabId}`));
ext.tabs.onUpdated.addListener((tabId, change) => {
  if (change.url) {
    ext.storage.session.remove(`media_${tabId}`);
    ext.action.setBadgeText({ text: "", tabId });
  }
});

// ------------------------------------------------------------ logins for links added in the app
// One connection stays open while the app runs: the app asks "cookies for this link?" when a download that was
// added in the app (pasted, Link Grabber…) starts, and gets exactly what the browser would send to that address.
let linkPort = null;

function browserName() {
  const ua = navigator.userAgent;
  if (/Edg\//.test(ua)) return "Edge";
  if (/OPR\//.test(ua)) return "Opera";
  if (/Vivaldi/.test(ua)) return "Vivaldi";
  if (/Firefox\//.test(ua)) return "Firefox";
  if (navigator.brave) return "Brave";
  return "Chrome";
}

function connectLink() {
  if (linkPort) return;
  try {
    linkPort = ext.runtime.connectNative(HOST);
  } catch (e) {
    linkPort = null;
    return;
  }
  const port = linkPort;
  port.onMessage.addListener(async (m) => {
    if (m && m.cmd === "page" && m.id != null) {           // (1.7.0: the Link Grabber reads a page through here)
      let res;
      try { res = await readPageForApp(m.url); } catch (e) { res = { error: "couldn't read the page" }; }
      try { port.postMessage({ id: m.id, ...res }); } catch (e) { /* the app went away */ }
      return;
    }
    if (!m || m.cmd !== "cookies" || m.id == null) return;
    const c = await cfg();
    const ok = c.shareLogins && /^https?:\/\//i.test(m.url || "");
    try {
      port.postMessage({ id: m.id, cookies: ok ? await cookiesFor(m.url) : "", user_agent: ok ? navigator.userAgent : "" });
    } catch (e) { /* the app went away */ }
  });
  port.onDisconnect.addListener(() => { if (linkPort === port) linkPort = null; });
  port.postMessage({ cmd: "link", browser: browserName() });
}

// 1.7.0 (Phase 104) – the app's Link Grabber asks for a page "as your browser shows it" (pages built by scripts, pages
// behind your login): it is opened in a background tab, its links are collected once it has loaded, and the tab is
// closed again. Only http(s) pages; nothing but the list of links (and, when logins are shared, their cookies) goes
// back to the app.
function waitLoaded(tabId, ms) {
  return new Promise((resolve) => {
    let done = false;
    const finish = () => { if (!done) { done = true; ext.tabs.onUpdated.removeListener(watch); resolve(); } };
    const watch = (id, change) => { if (id === tabId && change.status === "complete") finish(); };
    ext.tabs.onUpdated.addListener(watch);
    ext.tabs.get(tabId).then((t) => { if (t && t.status === "complete") finish(); }).catch(() => finish());
    setTimeout(finish, ms);
  });
}

async function readPageForApp(url) {
  if (!/^https?:\/\//i.test(url || "")) return { error: "not a web page" };
  const tab = await ext.tabs.create({ url, active: false });
  try {
    await waitLoaded(tab.id, 30000);
    await new Promise((r) => setTimeout(r, 1500));          // (pages that add their links with scripts after loading)
    const [res] = await ext.scripting.executeScript({ target: { tabId: tab.id }, func: collectPageLinks, args: [0] });
    const now = await ext.tabs.get(tab.id);
    let links = (res && res.result) || [];
    let size = 0;
    links = links.filter((u) => (size += u.length + 4) < 900000);
    const c = await cfg();
    const cookies = c.shareLogins ? await cookiesFor(now.url || url) : "";
    return { links, url: now.url || url, title: (now.title || "").slice(0, 300), cookies };
  } finally {
    try { await ext.tabs.remove(tab.id); } catch (e) { /* closed already */ }
  }
}

// (the host ends when the app isn't running – try again every 2 minutes and whenever the extension wakes up)
ext.alarms.create("udp-link", { periodInMinutes: 2 });
ext.alarms.onAlarm.addListener((a) => { if (a.name === "udp-link") connectLink(); });
connectLink();

// messages from the popup
ext.runtime.onMessage.addListener((msg, sender, reply) => {
  (async () => {
    if (msg.type === "ping") reply(await api("/ping"));
    else if (msg.type === "send") reply(await sendLinks(msg.urls, msg.extra || {}));
    else if (msg.type === "grab") {
      const [tab] = await ext.tabs.query({ active: true, currentWindow: true });
      reply(await grabTab(tab, !!msg.images));
    }
    else if (msg.type === "video") {
      // floating button on a video player
      const page = msg.page || (sender.tab && sender.tab.url) || "";
      const direct = msg.src && /^https?:/i.test(msg.src) && !/googlevideo\.com|\.m4s(\?|$)/i.test(msg.src)
                     && /\.(mp4|webm|mkv|mov|m4v|mp3|m4a|ogg|m3u8|mpd)(\?|$)/i.test(msg.src);
      if (direct) reply(await sendLinks([msg.src], { referer: page, ask: true }));
      else reply(await sendLinks([page], { kind: "media", referer: page, ask: true, cookies: await cookiesFor(page) }));
    }
    else reply(null);
  })();
  return true;   // async reply
});
