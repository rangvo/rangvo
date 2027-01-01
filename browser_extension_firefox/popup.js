// Works in Chrome/Edge/Brave/Opera (chrome.*) and Firefox (browser.*, promise based)
const ext = globalThis.browser || globalThis.chrome;
const DEFAULTS = { enabled: true, ask: true, port: 47123, minSizeKB: 0, skipExts: "", buttonMode: "all", sites: "",
                   grabText: "", grabMinImg: 0, shareLogins: true };
const $ = (id) => document.getElementById(id);

function human(n) {
  if (!n) return "";
  const u = ["B", "KB", "MB", "GB"]; let i = 0;
  while (n >= 1024 && i < u.length - 1) { n /= 1024; i++; }
  return `${n.toFixed(i ? 1 : 0)} ${u[i]}`;
}

async function activeTab() {
  const [tab] = await ext.tabs.query({ active: true, currentWindow: true });
  return tab;
}

// Phase 134: what this tab's player loaded, with the headers it sent (they go to the app with the link)
async function stored(tab) {
  const key = `media_${tab.id}`;
  return (await ext.storage.session.get(key))[key] || [];
}

function seen(list, tab) {
  return list.map(m => ({ url: m.url, type: m.type, size: m.size, referer: m.referer || "", origin: m.origin || "",
                          title: tab.title || "" }));
}

async function init() {
  // settings
  const c = { ...DEFAULTS, ...(await ext.storage.local.get(DEFAULTS)) };
  for (const k of Object.keys(DEFAULTS)) {
    const el = $(k);
    if (!el) continue;
    if (el.type === "checkbox") el.checked = !!c[k]; else el.value = c[k];
    el.addEventListener("change", () => {
      let v = el.type === "checkbox" ? el.checked : el.value;
      if (el.type === "number") v = parseInt(v || "0", 10);
      ext.storage.local.set({ [k]: v }).then(ping);
    });
  }
  ping();

  const tab = await activeTab();
  siteButton(tab);
  $("video").onclick = async () => {
    await ext.runtime.sendMessage({ type: "send", urls: [tab.url],
      extra: { kind: "media", referer: tab.url, ask: true, streams: seen(await stored(tab), tab) } });
    window.close();
  };
  $("pick").onclick = async () => {
    await ext.runtime.sendMessage({ type: "pick-start" });
    window.close();
  };
  $("grab").onclick = async () => {
    await ext.runtime.sendMessage({ type: "grab", url: tab.url });
    window.close();
  };
  $("images").onclick = async () => {
    await ext.runtime.sendMessage({ type: "grab", url: tab.url, images: true });
    window.close();
  };

  // detected media
  const list = await stored(tab);
  const ul = $("media");
  if (list.length) ul.innerHTML = "";
  for (const m of list) {
    const li = document.createElement("li");
    const info = document.createElement("div");
    info.className = "info";
    const name = document.createElement("div");
    name.className = "name";
    const last = m.url.split("?")[0].split("/").pop() || m.url;
    try { name.textContent = decodeURIComponent(last); } catch (e) { name.textContent = last; }   // (broken %-codes)
    name.title = m.url;
    const meta = document.createElement("div");
    meta.className = "meta";
    meta.textContent = [m.type, human(m.size)].filter(Boolean).join(" · ");
    info.append(name, meta);
    const b = document.createElement("button");
    b.textContent = "Download";
    b.onclick = async () => {
      const stream = /stream/i.test(m.type);
      await ext.runtime.sendMessage({ type: "send", urls: [m.url],
        extra: { kind: stream ? "media" : null, referer: tab.url, ask: true, streams: seen([m], tab) } });
      window.close();
    };
    li.append(info, b);
    ul.append(li);
  }
}

// one click: leave the button off on this site (list = exceptions) or put it on (list = the only sites)
async function siteButton(tab) {
  const b = $("thisSite");
  let host = "";
  try { host = new URL(tab.url).hostname.replace(/^www\./, ""); } catch (e) {}
  const c = { ...DEFAULTS, ...(await ext.storage.local.get(DEFAULTS)) };
  const list = c.sites.split(/[\s,;]+/).filter(Boolean);
  const listed = list.includes(host);
  if (!host || !/^https?:/.test(tab.url) || c.buttonMode === "off") { b.style.display = "none"; return; }
  b.style.display = "";
  b.textContent = c.buttonMode === "allow"
    ? (listed ? `Don't show the button on ${host}` : `Show the button on ${host}`)
    : (listed ? `Show the button on ${host} again` : `Don't show the button on ${host}`);
  b.onclick = async () => {
    const next = listed ? list.filter(x => x !== host) : [...list, host];
    await ext.storage.local.set({ sites: next.join(", ") });
    $("sites").value = next.join(", ");
    b.textContent = "Saved – applies when the page is opened again";
    b.onclick = null;
  };
}

async function ping() {
  const s = $("status");
  const res = await ext.runtime.sendMessage({ type: "ping" });
  if (res && res.app && res.running === false) {
    s.textContent = "Ready · the app starts when you download";
    s.className = "status ok";
  } else if (res && res.app) {
    s.textContent = `Connected · app v${res.version}`;
    s.className = "status ok";
  } else {
    s.textContent = "Can't reach the app – start it once (it sets up the link), then try again";
    s.className = "status err";
  }
}

init();
