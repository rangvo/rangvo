// Floating "Download" button on video players (like IDM's video panel).
// Shows when the mouse is over a video that is at least 200x120 px. Isolated in a shadow DOM so
// the page's CSS can't break it and it can't break the page.
(() => {
  if (window.__udpVideoButton) return;
  window.__udpVideoButton = true;
  const ext = globalThis.browser || globalThis.chrome;
  let enabled = true;
  try {
    // (only loaded on the sites chosen in the popup – "off" removes it everywhere)
    ext.storage.onChanged.addListener(ch => { if (ch.buttonMode) enabled = ch.buttonMode.newValue !== "off"; });
  } catch (e) { /* storage not available (sandboxed frame) */ }

  const host = document.createElement("div");
  host.id = "udp-video-button-host";
  host.style.cssText = "position:fixed;z-index:2147483647;top:0;left:0;display:none;";
  const root = host.attachShadow({ mode: "closed" });
  root.innerHTML = `<style>
    button{all:initial;cursor:pointer;display:flex;align-items:center;gap:6px;padding:6px 11px;border-radius:8px;
      font:600 13px system-ui,Segoe UI,sans-serif;color:#fff;background:linear-gradient(90deg,#4f8cff,#7c5cff);
      box-shadow:0 2px 10px rgba(0,0,0,.45);opacity:.93}
    button:hover{opacity:1} svg{width:15px;height:15px;fill:#fff}
  </style><button title="Download this video with Rangvo">
  <svg viewBox="0 0 24 24"><path d="M5 20h14v-2H5v2zm7-18l-6 6h4v6h4V8h4l-6-6z" transform="rotate(180 12 12)"/></svg>
  Download</button>`;
  const btn = root.querySelector("button");
  const btnHtml = btn.innerHTML;
  let current = null;
  let hideTimer = null;

  function attach() { if (!host.isConnected && document.documentElement) document.documentElement.appendChild(host); }

  function videoAt(x, y) {
    for (const v of document.querySelectorAll("video")) {
      const r = v.getBoundingClientRect();
      if (r.width >= 200 && r.height >= 120 && x >= r.left && x <= r.right && y >= r.top && y <= r.bottom) return v;
    }
    return null;
  }

  function show(v) {
    attach();
    const r = v.getBoundingClientRect();
    host.style.top = Math.max(4, r.top + 10) + "px";
    host.style.left = Math.max(4, r.right - 130) + "px";
    host.style.display = "block";
    current = v;
  }

  document.addEventListener("mousemove", (e) => {
    if (!enabled) return;
    if (e.composedPath && e.composedPath().includes(host)) { clearTimeout(hideTimer); return; }
    const v = videoAt(e.clientX, e.clientY);
    if (v) { clearTimeout(hideTimer); show(v); }
    else if (current) {
      clearTimeout(hideTimer);
      hideTimer = setTimeout(() => { host.style.display = "none"; current = null; }, 900);
    }
  }, { passive: true });

  btn.addEventListener("click", (e) => {
    e.preventDefault();
    e.stopPropagation();
    const v = current;
    const src = v ? (v.currentSrc || v.src || "") : "";
    ext.runtime.sendMessage({ type: "video", src, page: location.href, title: document.title });
    btn.textContent = "✓ Sent";
    setTimeout(() => { host.style.display = "none"; btn.innerHTML = btnHtml; }, 1200);
  });
})();
