/* Public attendee pages:
   /events.html?org=<slug>[&event=<id>]  browse, register, pay, join waitlists, look up a ticket
   /ticket.html?code=<code>              standalone ticket with QR (linked from confirmation emails) */
const params = new URLSearchParams(location.search);
const slug = params.get("org");
const root = $("#pub");
const pub = (p, opts) => Api.request(p, { auth: false, ...opts });
let DATA = null;

const METHOD_INFO = {
  razorpay: { title: "Card, UPI, netbanking or wallet", note: "Secure checkout by Razorpay" },
  upi: { title: "Pay directly with UPI", note: "GPay, PhonePe, Paytm, BHIM. The organizer confirms your payment." },
  demo: { title: "Demo payment", note: "Simulated. No money moves." },
};

async function load() {
  if (params.get("code")) return standaloneTicket(params.get("code"));
  if (!slug) { root.innerHTML = `<div class="empty"><h3>No organization selected</h3><p>Open this page with <span class="code">?org=your-slug</span>.</p></div>`; return; }
  try { DATA = await pub(`/api/public/${encodeURIComponent(slug)}/events`); }
  catch (e) { root.innerHTML = `<div class="empty"><h3>Organization not found</h3><p>${esc(e.message)}</p></div>`; return; }
  const org = DATA.organization;
  applyTheme(org.theme, org.brand_color); CURRENCY = org.currency;
  document.title = `${org.name} | Events`;
  root.innerHTML = `<header class="public-head">${org.logo_url ? `<img class="logo" src="${esc(org.logo_url)}" alt="">` : ""}
    <p class="muted" style="margin-bottom:.4rem">Tickets from</p><h1>${esc(org.name)}</h1>
    <form class="find" id="find"><label class="sr" for="fc">Ticket code</label><input id="fc" placeholder="Already booked? Enter your code"><button class="ghost" type="submit">Find ticket</button></form></header>
    <div id="list" class="tickets"></div>
    <p class="footer">${org.support_email ? `Questions? <a href="mailto:${esc(org.support_email)}">${esc(org.support_email)}</a> · ` : ""}Powered by EventForge</p>`;
  $("#list").innerHTML = DATA.events.length ? DATA.events.map(e => {
    const left = e.ticket_types.reduce((a, t) => a + t.remaining, 0);
    const prices = e.ticket_types.map(t => `${esc(t.name)}: ${money(t.price_cents)}${t.remaining ? "" : " (sold out)"}`).join(", ");
    return `<div>${ticketHTML({ ...e, status: "", ticket_types: [] }, { stub: "public" })}
      <div class="actions" style="padding:.6rem .4rem 0">
        ${!e.sales_open ? `<button disabled>Sales closed</button>` : left ? `<button data-reg="${e.id}">Get tickets</button>` : `<button data-wait="${e.id}">Sold out · join waitlist</button>`}
        <a class="btn ghost small" href="/api/public/${encodeURIComponent(slug)}/events/${e.id}/calendar.ics">Add to calendar</a>
        <span class="muted">${prices}</span></div></div>`; }).join("")
    : `<div class="empty"><h3>No upcoming events</h3><p>Check back soon.</p></div>`;
  const find = id => DATA.events.find(e => e.id === Number(id));
  $$("[data-reg]").forEach(b => b.onclick = () => registerDialog(find(b.dataset.reg)));
  $$("[data-wait]").forEach(b => b.onclick = () => waitlistDialog(find(b.dataset.wait)));
  $("#find").onsubmit = async e => { e.preventDefault(); const c = $("#fc").value.trim(); if (!c) return;
    try { showPass(await pub(`/api/public/registrations/${encodeURIComponent(c)}`)); } catch (err) { toast(err.message, "bad"); } };
  const deep = params.get("event") && find(params.get("event"));
  if (deep && deep.sales_open) { params.delete("event"); history.replaceState(null, "", "?" + params); deep.ticket_types.some(t => t.remaining) ? registerDialog(deep) : waitlistDialog(deep); }
}

function modal(html) {
  const d = document.createElement("dialog"); d.innerHTML = html; document.body.append(d); d.showModal();
  d.addEventListener("close", () => { clearInterval(d._timer); d.remove(); }); $$("[data-close]", d).forEach(b => b.onclick = () => d.close()); return d;
}

function registerDialog(ev) {
  const d = modal(`<h2>${esc(ev.title)}</h2><form id="rf">
    <fieldset style="border:0;padding:0;margin:0 0 1rem"><legend class="sr">Ticket type</legend>
      ${ev.ticket_types.map((t, i) => `<label class="tt-option ${t.remaining ? "" : "soldout"}"><span><input type="radio" name="tt" value="${t.id}" ${t.remaining && !ev.ticket_types.slice(0, i).some(x => x.remaining) ? "checked" : ""} ${t.remaining ? "" : "disabled"}>${esc(t.name)}</span>
      <span>${money(t.price_cents)}${t.remaining ? `<small class="muted"> · ${t.remaining} left</small>` : ` <small>Sold out</small>`}</span></label>`).join("")}</fieldset>
    <div class="field"><label for="an">Full name</label><input id="an" required autocomplete="name"></div>
    <div class="field"><label for="ae">Email</label><input id="ae" type="email" required autocomplete="email"><small class="muted">Your ticket and QR code are sent here.</small></div>
    <div class="row"><div class="field"><label for="aq">Tickets</label><input id="aq" type="number" min="1" max="10" value="1"></div>
      <div class="field"><label for="ap">Promo code</label><input id="ap" autocomplete="off" autocapitalize="characters" placeholder="Optional"></div></div>
    <p class="error" id="re" role="alert"></p>
    <div class="actions"><button>Reserve tickets</button><button type="button" class="ghost" data-close>Close</button></div></form>`);
  $("#rf", d).onsubmit = async e => {
    e.preventDefault(); const btn = e.submitter; btn.disabled = true;
    const tt = $("input[name=tt]:checked", d);
    if (!tt) { $("#re", d).textContent = "Choose a ticket type."; btn.disabled = false; return; }
    try {
      const reg = await pub(`/api/public/${slug}/events/${ev.id}/register`, { method: "POST", body: { ticket_type_id: Number(tt.value), attendee_name: $("#an", d).value,
        attendee_email: $("#ae", d).value, quantity: Number($("#aq", d).value), promo_code: $("#ap", d).value.trim() || null } });
      d.close(); showPass(reg); load();
    } catch (err) { $("#re", d).textContent = err.message; btn.disabled = false; }
  };
}

function waitlistDialog(ev) {
  const d = modal(`<h2>Join the waitlist</h2><p class="muted">${esc(ev.title)} is sold out. If a seat frees up, we'll email you right away.</p><form id="wf">
    <div class="field"><label for="wt">Ticket type</label><select id="wt">${ev.ticket_types.filter(t => !t.remaining).map(t => `<option value="${t.id}">${esc(t.name)}</option>`).join("")}</select></div>
    <div class="field"><label for="wn">Full name</label><input id="wn" required autocomplete="name"></div>
    <div class="field"><label for="we">Email</label><input id="we" type="email" required autocomplete="email"></div>
    <p class="error" id="werr" role="alert"></p><div class="actions"><button>Join waitlist</button><button type="button" class="ghost" data-close>Close</button></div></form>`);
  $("#wf", d).onsubmit = async e => {
    e.preventDefault();
    try {
      const r = await pub(`/api/public/${slug}/events/${ev.id}/waitlist`, { method: "POST", body: { ticket_type_id: Number($("#wt", d).value), name: $("#wn", d).value, email: $("#we", d).value } });
      d.close(); toast(r.result === "waitlisted" ? "You're on the waitlist" : "You're already on the waitlist");
    } catch (err) { $("#werr", d).textContent = err.message; }
  };
}

function passHTML(reg) {
  const paid = reg.status === "confirmed";
  return `<div class="pass"><span class="badge ${reg.status}">${esc(reg.status)}</span>
    <h2 style="margin-top:.6rem">${esc(reg.event_title)}</h2>
    <p class="muted" style="margin:.2rem auto">${esc(fmtDate(reg.event_starts_at))}${reg.venue ? ", " + esc(reg.venue) : ""}</p>
    ${paid ? `<img class="qr" src="/api/public/registrations/${encodeURIComponent(reg.code)}/qr.svg" alt="QR code for ticket ${esc(reg.code)}">` : ""}
    <span class="code">${esc(reg.code)}</span>
    <p style="margin:0 auto">${esc(reg.attendee_name)}, ${reg.quantity} × ${esc(reg.ticket_name)}${reg.total_cents ? ` (${money(reg.total_cents, reg.currency)})` : ""}${reg.discount_cents ? ` <small class="muted">saved ${money(reg.discount_cents, reg.currency)}</small>` : ""}</p>
    ${reg.checked_in ? `<p class="muted" style="margin:.6rem auto 0">Checked in.</p>` : ""}</div>`;
}

function showPass(reg) {
  CURRENCY = reg.currency || CURRENCY;
  const paid = reg.status === "confirmed", pending = reg.status === "pending";
  const verifying = reg.payment_status === "awaiting_verification";
  const d = modal(`${passHTML(reg)}
    <p class="error" id="pe" role="alert" style="margin-top:.8rem"></p>
    <div id="paybox">${pending && !verifying ? `<h3 style="margin-top:.4rem">Pay ${money(reg.total_cents)} to confirm</h3>
      <p class="muted" style="margin:.2rem 0 0">Seats held for <span class="countdown" id="cd"></span>.</p>
      <div class="methods">${reg.payment_methods.map(m => `<button class="method" data-m="${m}"><span><b>${METHOD_INFO[m].title}</b><small>${METHOD_INFO[m].note}</small></span><span aria-hidden="true">→</span></button>`).join("")
        || `<p class="muted">Online payment isn't set up for this organizer yet. Contact them to pay.</p>`}</div>` : ""}
      ${verifying ? `<p class="notice" style="margin-top:.6rem">Payment submitted. The organizer is verifying your UPI transfer; your ticket arrives by email once it's approved. Your seats stay held meanwhile.</p>` : ""}</div>
    <div class="actions" style="margin-top:1rem;justify-content:center"><button class="ghost" data-close>Close</button>
      ${paid ? `<a class="btn ghost" href="/ticket.html?code=${encodeURIComponent(reg.code)}" target="_blank" rel="noopener">Open ticket page</a>` : ""}</div>
    ${paid ? `<p class="muted" style="text-align:center;margin:.8rem auto 0">Show this QR at the door. It was also emailed to you.</p>` : ""}`);
  if (pending && reg.hold_expires_at) {
    const end = new Date(reg.hold_expires_at).getTime();
    const tick = () => { const s = Math.max(0, Math.round((end - Date.now()) / 1000)); const cd = $("#cd", d); if (cd) cd.textContent = `${Math.floor(s / 60)}:${String(s % 60).padStart(2, "0")}`; };
    tick(); d._timer = setInterval(tick, 1000);
  }
  const refresh = async () => { d.close(); showPass(await pub(`/api/public/registrations/${reg.code}`)); };
  $$("[data-m]", d).forEach(b => b.onclick = async () => {
    $$("[data-m]", d).forEach(x => x.disabled = true); $("#pe", d).textContent = "";
    try {
      const intent = await pub(`/api/public/registrations/${reg.code}/pay`, { method: "POST", body: { method: b.dataset.m } });
      if (intent.method === "demo") {
        await pub(`/api/public/payments/${intent.payment_ref}/confirm-demo`, { method: "POST" });
        await refresh(); toast("Payment received (demo)");
      } else if (intent.method === "razorpay") await razorpayCheckout(intent, reg, refresh, d);
      else if (intent.method === "upi") upiPanel(intent, d, refresh);
    } catch (err) { $("#pe", d).textContent = err.message; $$("[data-m]", d).forEach(x => x.disabled = false); }
  });
}

function loadScript(src) {
  return new Promise((ok, fail) => {
    if ([...document.scripts].some(s => s.src === src)) return ok();
    const s = Object.assign(document.createElement("script"), { src, onload: ok, onerror: () => fail(new Error("Couldn't load the payment window. Check your connection.")) });
    document.head.append(s);
  });
}

async function razorpayCheckout(intent, reg, refresh, d) {
  await loadScript("https://checkout.razorpay.com/v1/checkout.js");
  const accent = getComputedStyle(document.documentElement).getPropertyValue("--accent").trim();
  const rzp = new Razorpay({
    key: intent.razorpay.key_id, order_id: intent.razorpay.order_id, amount: intent.amount_cents, currency: intent.currency,
    name: intent.razorpay.name, description: `${reg.quantity} × ${reg.ticket_name}: ${reg.event_title}`, prefill: intent.razorpay.prefill,
    theme: { color: accent.startsWith("#") ? accent : "#5b3ff2" },
    handler: async resp => {
      try { await pub("/api/public/payments/razorpay/verify", { method: "POST", body: resp }); toast("Payment received"); await refresh(); }
      catch (err) { $("#pe", d).textContent = err.message; }
    },
    modal: { ondismiss: () => $$("[data-m]", d).forEach(x => x.disabled = false) },
  });
  rzp.on("payment.failed", r => { $("#pe", d).textContent = r.error?.description || "Payment failed. Try again."; });
  d.close(); rzp.open();
}

function upiPanel(intent, d, refresh) {
  const mobile = /Android|iPhone|iPad/i.test(navigator.userAgent);
  $("#paybox", d).innerHTML = `<h3 style="margin-top:.4rem">Pay ${money(intent.amount_cents, intent.currency)} by UPI</h3>
    <p class="muted" style="margin:.2rem 0 0">To <b>${esc(intent.upi.payee)}</b> · <span class="code">${esc(intent.upi.vpa)}</span></p>
    ${mobile ? `<p style="margin:.8rem 0"><a class="btn" href="${esc(intent.upi.uri)}">Open UPI app</a></p>` : ""}
    <div class="upi-qr" aria-label="UPI QR code">${intent.upi.qr_svg}</div>
    <p class="muted" style="text-align:center">${mobile ? "Or scan" : "Scan"} with any UPI app. Don't change the amount.</p>
    <form id="utrf"><div class="field"><label for="utr">After paying, enter the UPI transaction ID / UTR (12 digits, shown in your app)</label>
      <input id="utr" required inputmode="numeric" autocomplete="off" pattern="[0-9A-Za-z]{10,22}" placeholder="e.g. 412345678901"></div>
      <button>I've paid, submit</button></form>`;
  $("#utrf", d).onsubmit = async e => {
    e.preventDefault();
    try { await pub(`/api/public/payments/${intent.payment_ref}/upi-submit`, { method: "POST", body: { utr: $("#utr", d).value.trim() } }); toast("Submitted for verification"); await refresh(); }
    catch (err) { $("#pe", d).textContent = err.message; }
  };
}

async function standaloneTicket(code) {
  try {
    const reg = await pub(`/api/public/registrations/${encodeURIComponent(code)}`);
    applyTheme(reg.theme); CURRENCY = reg.currency;
    document.title = `Ticket ${reg.code} | ${reg.event_title}`;
    root.innerHTML = `<header class="public-head"><p class="muted" style="margin-bottom:.4rem">Your ticket from</p><h1>${esc(reg.org_name)}</h1></header>
      <div style="max-width:440px;margin:0 auto">${passHTML(reg)}
      <div class="actions" style="justify-content:center;margin-top:1rem">
        ${reg.status === "pending" ? `<button id="pay">Complete payment</button>` : ""}
        <a class="btn ghost" href="/api/public/${encodeURIComponent(reg.org_slug)}/events/${reg.event_id}/calendar.ics">Add to calendar</a>
        <a class="btn ghost" href="/events.html?org=${encodeURIComponent(reg.org_slug)}">More events</a></div></div>`;
    $("#pay") && ($("#pay").onclick = () => showPass(reg));
  } catch (e) { root.innerHTML = `<div class="empty"><h3>Ticket not found</h3><p>${esc(e.message)}</p></div>`; }
}

load();
