/* Tiny API client with automatic access-token refresh. */
const Api = (() => {
  const store = {
    get access() { return localStorage.getItem("ef_access"); },
    get refresh() { return localStorage.getItem("ef_refresh"); },
    set(t) { localStorage.setItem("ef_access", t.access_token); localStorage.setItem("ef_refresh", t.refresh_token); },
    clear() { localStorage.removeItem("ef_access"); localStorage.removeItem("ef_refresh"); },
  };
  let refreshing = null;

  function message(detail) {
    if (Array.isArray(detail)) return detail.map(d => (d.msg || "").replace(/^Value error, /, "")).join("; ");
    return detail || "Something went wrong";
  }

  async function raw(path, { method = "GET", body, auth = true } = {}) {
    const headers = { "Content-Type": "application/json" };
    if (auth && store.access) headers.Authorization = "Bearer " + store.access;
    const res = await fetch(path, { method, headers, body: body ? JSON.stringify(body) : undefined });
    return res;
  }

  async function doRefresh() {
    if (!store.refresh) return false;
    refreshing ||= raw("/api/auth/refresh", { method: "POST", auth: false, body: { refresh_token: store.refresh } })
      .then(async r => { if (!r.ok) { store.clear(); return false; } store.set(await r.json()); return true; })
      .finally(() => { refreshing = null; });
    return refreshing;
  }

  async function request(path, opts = {}) {
    let res = await raw(path, opts);
    if (res.status === 401 && opts.auth !== false && await doRefresh()) res = await raw(path, opts);
    if (res.status === 204) return null;
    const data = await res.json().catch(() => ({}));
    if (!res.ok) {
      const err = new Error(message(data.detail));
      err.status = res.status;
      throw err;
    }
    return data;
  }

  /* Authenticated file download (CSV export). */
  async function download(path, filename) {
    let res = await raw(path);
    if (res.status === 401 && await doRefresh()) res = await raw(path);
    if (!res.ok) throw new Error("Download failed");
    const url = URL.createObjectURL(await res.blob());
    const a = Object.assign(document.createElement("a"), { href: url, download: filename });
    document.body.append(a); a.click(); a.remove(); setTimeout(() => URL.revokeObjectURL(url), 1000);
  }

  return { store, request, download };
})();

/* ------------------------------------------------------------ themes */
const THEMES = [
  { id: "brutal-aurora", name: "Brutal Aurora", note: "Brutalist edges, Aurora colors (default)", sw: ["#5b3ff2", "#241d55", "#ffc83d"], fonts: "Bricolage+Grotesque:opsz,wght@12..96,500..800&family=JetBrains+Mono:wght@400..700" },
  { id: "aurora", name: "Aurora", note: "Violet ticket stubs (classic)", sw: ["#5b3ff2", "#241d55", "#ffc83d"], fonts: "Bricolage+Grotesque:opsz,wght@12..96,500..800&family=Instrument+Sans:wght@400..700" },
  { id: "midnight", name: "Midnight", note: "Dark mode, electric cyan", sw: ["#0b1020", "#38bdf8", "#facc15"], fonts: "Space+Grotesk:wght@500..700&family=Inter:wght@400..700" },
  { id: "sunrise", name: "Sunrise", note: "Warm coral, soft and friendly", sw: ["#f0583a", "#3b1f14", "#ffd166"], fonts: "Fraunces:opsz,wght@9..144,600..900&family=Outfit:wght@400..700" },
  { id: "brutalist", name: "Brutalist", note: "Thick borders, hard shadows", sw: ["#c6ff00", "#0a0a0a", "#ff4d00"], fonts: "Space+Grotesk:wght@500..700&family=JetBrains+Mono:wght@400..700" },
  { id: "editorial", name: "Editorial", note: "Magazine serif, red ink", sw: ["#f7f4ee", "#111111", "#c8102e"], fonts: "Playfair+Display:wght@600..900&family=Source+Serif+4:opsz,wght@8..60,400..700" },
  { id: "neon", name: "Neon", note: "Nightlife glow on black", sw: ["#07060b", "#ff2bd6", "#b6ff3b"], fonts: "Unbounded:wght@500..800&family=Outfit:wght@400..700" },
  { id: "forest", name: "Forest", note: "Earthy greens, workshops", sw: ["#2f6b3f", "#1d2b1f", "#e9b44c"], fonts: "Fraunces:opsz,wght@9..144,600..900&family=DM+Sans:opsz,wght@9..40,400..700" },
  { id: "mono", name: "Mono", note: "Grayscale minimalism", sw: ["#ffffff", "#111111", "#6b6b6b"], fonts: "Inter:wght@400..800" },
  { id: "candy", name: "Candy", note: "Pastel and playful", sw: ["#ff5fa2", "#c9b6ff", "#7ee0ff"], fonts: "Baloo+2:wght@500..800&family=Nunito:wght@400..800" },
  { id: "royal", name: "Royal", note: "Maroon and gold, galas", sw: ["#8b1538", "#3d0c1a", "#d4a63a"], fonts: "Cormorant+Garamond:wght@500..700&family=Lato:wght@400;700" },
];

function applyTheme(id, brand) {
  const t = THEMES.find(x => x.id === id) || THEMES[0];  // unknown -> Brutal Aurora
  document.documentElement.dataset.theme = t.id;
  let link = document.getElementById("theme-fonts");
  if (!link) { link = Object.assign(document.createElement("link"), { id: "theme-fonts", rel: "stylesheet" }); document.head.append(link); }
  link.href = `https://fonts.googleapis.com/css2?family=${t.fonts}&display=swap`;
  const st = document.documentElement.style;
  if (brand) {
    st.setProperty("--accent", brand);
    st.setProperty("--accent-deep", `color-mix(in srgb, ${brand} 80%, black)`);
    st.setProperty("--accent-tint", `color-mix(in srgb, ${brand} 16%, var(--paper))`);
  } else ["--accent", "--accent-deep", "--accent-tint"].forEach(v => st.removeProperty(v));
}

const $ = (s, el = document) => el.querySelector(s);
const $$ = (s, el = document) => [...el.querySelectorAll(s)];
const esc = s => String(s ?? "").replace(/[&<>"']/g, c => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));
let CURRENCY = "INR";
const money = (c, cur = CURRENCY) => c === 0 ? "Free" : new Intl.NumberFormat(cur === "INR" ? "en-IN" : "en-US", { style: "currency", currency: cur }).format(c / 100);
const fmtDate = iso => new Intl.DateTimeFormat(undefined, { dateStyle: "medium", timeStyle: "short" }).format(new Date(iso));
const dayParts = iso => { const d = new Date(iso); return { day: d.getDate(), mon: d.toLocaleString(undefined, { month: "short" }) }; };

function toast(msg, kind = "") {
  let box = $(".toasts");
  if (!box) { box = document.createElement("div"); box.className = "toasts"; box.setAttribute("role", "status"); document.body.append(box); }
  const t = document.createElement("div");
  t.className = "toast " + kind; t.textContent = msg; box.append(t);
  setTimeout(() => t.remove(), 3800);
}

function ticketHTML(ev, { href, stub } = {}) {
  const cap = ev.ticket_types.reduce((a, t) => a + t.capacity, 0);
  const sold = ev.ticket_types.reduce((a, t) => a + t.sold, 0);
  const { day, mon } = dayParts(ev.starts_at);
  const pct = cap ? Math.round(sold / cap * 100) : 0;
  const cover = ev.cover_url && /^https:\/\//.test(ev.cover_url) ? `<div class="ticket-cover" style="background-image:url('${esc(ev.cover_url)}')"></div>` : "";
  return `<${href ? "a" : "div"} class="ticket" ${href ? `href="${href}"` : ""}>${cover}
    <div class="ticket-main">
      ${ev.status ? `<span class="badge ${ev.status}">${esc(ev.status)}</span>` : ""}
      <h3>${esc(ev.title)}</h3>
      <div class="ticket-meta"><span>${esc(fmtDate(ev.starts_at))}</span>${ev.venue ? `<span>${esc(ev.venue)}</span>` : ""}</div>
      ${stub === "public" ? `<p class="muted" style="margin:.6rem 0 0">${esc(ev.description || "")}</p>` : ""}
    </div>
    <div class="ticket-stub">
      <div class="stub-date"><b>${day}</b><span>${esc(mon)}</span></div>
      ${stub === "public" ? "" : `<div class="meter ${pct >= 100 ? "full" : ""}"><i style="width:${pct}%"></i></div><small>${sold} of ${cap} sold</small>`}
    </div></${href ? "a" : "div"}>`;
}
