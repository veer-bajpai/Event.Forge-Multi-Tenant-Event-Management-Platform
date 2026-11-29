/* EventForge organizer console — vanilla JS, hash-routed. */
const RANK = { viewer: 1, staff: 2, admin: 3, owner: 4 };
const S = { user: null, orgs: [], org: null, stats: null };
const can = min => S.org && RANK[S.org.role] >= RANK[min];
const app = $("#app");
const orgPath = p => `/api/orgs/${S.org.id}${p}`;

/* ------------------------------------------------------------ boot + auth */
async function boot() {
  const inv = location.hash.match(/^#\/invite\/([\w-]+)/);
  if (inv) { sessionStorage.setItem("ef_invite", inv[1]); history.replaceState(null, "", location.pathname + "#/overview"); }
  if (!Api.store.access && !Api.store.refresh) return renderAuth("login");
  try {
    S.user = await Api.request("/api/auth/me");
    await acceptPendingInvite();
    await loadOrgs();
  } catch { Api.store.clear(); return renderAuth("login"); }
  S.orgs.length ? renderShell() : renderOnboarding();
}

async function acceptPendingInvite() {
  const token = sessionStorage.getItem("ef_invite");
  if (!token) return;
  sessionStorage.removeItem("ef_invite");
  try {
    const o = await Api.request("/api/orgs/invitations/accept", { method: "POST", body: { token } });
    localStorage.setItem("ef_org", o.id); toast(`You joined ${o.name} as ${o.role}`);
  } catch (e) { toast(e.message, "bad"); }
}

async function loadOrgs() {
  S.orgs = await Api.request("/api/orgs");
  const saved = Number(localStorage.getItem("ef_org"));
  S.org = S.orgs.find(o => o.id === saved) || S.orgs[0] || null;
  if (S.org) { applyTheme(S.org.theme, S.org.brand_color); CURRENCY = S.org.currency || "INR"; }
}

function renderAuth(mode) {
  const reg = mode === "register";
  const invited = sessionStorage.getItem("ef_invite");
  app.innerHTML = `
  <div class="auth">
    <section class="auth-art">
      <div class="brand"><i></i>EventForge</div>
      <div>
        <h1>Sell out the room. Scan them in.</h1>
        <p>Run every event your team hosts from one console: tickets, promo codes, UPI and card payments, waitlists, and QR check-in at the door.</p>
      </div>
      <div class="ticket mini-ticket" aria-hidden="true" style="--stub:110px">
        <div class="ticket-main"><span class="badge published">published</span><h3>Rooftop launch night</h3><div class="ticket-meta"><span>Fri, 7:30 pm</span></div></div>
        <div class="ticket-stub"><div class="stub-date"><b>14</b><span>Nov</span></div><div class="meter"><i style="width:82%"></i></div><small>164 of 200</small></div>
      </div>
    </section>
    <section class="auth-form">
      ${invited ? `<p class="notice">You've been invited to a team. ${reg ? "Create your account" : "Log in"} with the email the invite was sent to, and you'll join automatically.</p>` : ""}
      <h2>${reg ? "Create your account" : "Log in"}</h2>
      <form id="auth-form" novalidate>
        ${reg ? `<div class="field"><label for="name">Full name</label><input id="name" autocomplete="name" required></div>` : ""}
        <div class="field"><label for="email">Email</label><input id="email" type="email" autocomplete="email" required></div>
        <div class="field"><label for="pw">Password</label><input id="pw" type="password" autocomplete="${reg ? "new-password" : "current-password"}" minlength="8" required>
          ${reg ? `<small class="muted">At least 8 characters.</small>` : ""}</div>
        <p class="error" id="auth-err" role="alert"></p>
        <button type="submit" style="width:100%;justify-content:center">${reg ? "Create account" : "Log in"}</button>
      </form>
      <p class="switch muted">${reg ? "Already have an account?" : "New to EventForge?"}
        <button type="button" id="swap">${reg ? "Log in" : "Create an account"}</button></p>
    </section>
  </div>`;
  $("#swap").onclick = () => renderAuth(reg ? "login" : "register");
  $("#auth-form").onsubmit = async e => {
    e.preventDefault();
    const btn = e.submitter; btn.disabled = true; $("#auth-err").textContent = "";
    try {
      const body = { email: $("#email").value.trim(), password: $("#pw").value };
      if (reg) body.full_name = $("#name").value.trim();
      Api.store.set(await Api.request(`/api/auth/${reg ? "register" : "login"}`, { method: "POST", auth: false, body }));
      await boot();
    } catch (err) { $("#auth-err").textContent = err.message; btn.disabled = false; }
  };
}

function renderOnboarding() {
  applyTheme("brutal-aurora");
  app.innerHTML = `<div class="auth"><section class="auth-art"><div class="brand"><i></i>EventForge</div>
    <div><h1>Name your organization.</h1><p>Everything you create (events, tickets, team members) lives inside it, and stays private to it.</p></div><span></span></section>
    <section class="auth-form"><h2>Welcome, ${esc(S.user.full_name.split(" ")[0])}</h2>
    <form id="org-form"><div class="field"><label for="oname">Organization name</label><input id="oname" required minlength="2" placeholder="Northside Music Collective"></div>
    <p class="error" id="oerr" role="alert"></p><button type="submit">Create organization</button></form>
    <p class="switch"><button type="button" id="logout">Log out</button></p></section></div>`;
  $("#logout").onclick = logout;
  $("#org-form").onsubmit = async e => {
    e.preventDefault();
    try { const o = await Api.request("/api/orgs", { method: "POST", body: { name: $("#oname").value } }); localStorage.setItem("ef_org", o.id); await boot(); }
    catch (err) { $("#oerr").textContent = err.message; }
  };
}

async function logout() {
  try { await Api.request("/api/auth/logout", { method: "POST", body: { refresh_token: Api.store.refresh } }); } catch {}
  Api.store.clear(); S.user = S.org = null; applyTheme("brutal-aurora"); renderAuth("login");
}

/* ------------------------------------------------------------ shell + router */
const NAV = [["overview", "Overview"], ["events", "Events"], ["checkin", "Check-in", "staff"], ["promos", "Promo codes", "admin"],
  ["team", "Team"], ["settings", "Branding & payments", "admin"], ["activity", "Activity", "admin"]];

function renderShell() {
  const logo = S.org.logo_url ? `<img src="${esc(S.org.logo_url)}" alt="">` : "<i></i>";
  app.innerHTML = `<div class="shell">
    <aside class="rail">
      <div class="brand">${logo}EventForge</div>
      <div><label class="sr" for="org-switch">Organization</label>
        <select id="org-switch">${S.orgs.map(o => `<option value="${o.id}" ${o.id === S.org.id ? "selected" : ""}>${esc(o.name)}</option>`).join("")}<option value="new">New organization…</option></select></div>
      <nav aria-label="Main">${NAV.filter(n => !n[2] || can(n[2])).map(([k, l]) => `<a href="#/${k}" data-nav="${k}">${l}<span class="count" hidden></span></a>`).join("")}</nav>
      <div class="who">${esc(S.user.full_name)}<br>${esc(S.org.role)} in ${esc(S.org.name)}<br><button class="small" id="logout">Log out</button></div>
    </aside>
    <main id="view" tabindex="-1"></main></div>`;
  $("#logout").onclick = logout;
  $("#org-switch").onchange = async e => {
    if (e.target.value === "new") return newOrgDialog();
    localStorage.setItem("ef_org", e.target.value); await loadOrgs(); location.hash = "#/overview"; renderShell();
  };
  route();
}

function newOrgDialog() {
  dialog(`<h2>New organization</h2><form method="dialog" id="f"><div class="field"><label for="n">Name</label><input id="n" required minlength="2"></div>
    <p class="error" id="e"></p><div class="actions"><button>Create</button><button type="button" class="ghost" data-close>Cancel</button></div></form>`,
    async (d) => { const o = await Api.request("/api/orgs", { method: "POST", body: { name: $("#n", d).value } }); localStorage.setItem("ef_org", o.id); await loadOrgs(); renderShell(); },
    () => { $("#org-switch").value = S.org.id; });
}

window.addEventListener("hashchange", () => {
  if (location.hash.startsWith("#/invite/")) return boot();
  S.org && route();
});

async function route() {
  stopCamera();
  const [, page = "overview", arg] = location.hash.split("/");
  $$(".rail nav a").forEach(a => a.dataset.nav === page ? a.setAttribute("aria-current", "page") : a.removeAttribute("aria-current"));
  const view = $("#view");
  view.innerHTML = `<p class="muted">Loading…</p>`;
  try {
    if (page === "events" && arg) await viewEvent(view, Number(arg));
    else await ({ overview: viewOverview, events: viewEvents, checkin: viewCheckin, promos: viewPromos, team: viewTeam,
      settings: viewSettings, activity: viewActivity }[page] || viewOverview)(view);
  } catch (err) { view.innerHTML = `<div class="empty"><h3>Couldn't load this page</h3><p>${esc(err.message)}</p></div>`; }
}

/* ------------------------------------------------------------ dialog helper */
function dialog(html, onSubmit, onClose) {
  const d = document.createElement("dialog");
  d.innerHTML = html; document.body.append(d); d.showModal();
  const close = () => { d.close(); d.remove(); onClose && onClose(); };
  d.addEventListener("cancel", () => { d.remove(); onClose && onClose(); });
  $$("[data-close]", d).forEach(b => b.onclick = close);
  const f = $("form", d);
  if (f) f.onsubmit = async e => {
    e.preventDefault(); const btn = e.submitter; btn && (btn.disabled = true); $(".error", d).textContent = "";
    try { await onSubmit(d); d.close(); d.remove(); } catch (err) { $(".error", d).textContent = err.message; btn && (btn.disabled = false); }
  };
  return d;
}
const act = (fn, msg) => async () => { try { await fn(); msg && toast(msg); route(); } catch (e) { toast(e.message, "bad"); } };
const toLocal = iso => iso ? new Date(new Date(iso) - new Date().getTimezoneOffset() * 60000).toISOString().slice(0, 16) : "";
const fromLocal = v => v ? new Date(v).toISOString() : null;

/* ------------------------------------------------------------ views */
async function viewOverview(v) {
  const [s, events] = await Promise.all([Api.request(orgPath("/stats")), Api.request(orgPath("/events"))]);
  const link = `${location.origin}/events.html?org=${S.org.slug}`;
  const upcoming = events.filter(e => e.status === "published" && new Date(e.starts_at) > new Date()).slice(0, 3);
  const max = Math.max(1, ...s.daily.map(d => d.tickets));
  const fmtDay = d => new Date(d + "T00:00:00").toLocaleDateString(undefined, { day: "numeric", month: "short" });
  v.innerHTML = `<div class="page-head"><h1>${esc(S.org.name)}</h1></div>
    ${s.payments_to_verify ? `<div class="alert"><span>${s.payments_to_verify} UPI payment${s.payments_to_verify > 1 ? "s" : ""} waiting for you to verify.</span><a class="btn small" href="#/events">Review</a></div>` : ""}
    <div class="figures">
      <div><b>${s.events}</b><span>Events, ${s.published_events} live</span></div>
      <div><b>${s.tickets_sold}</b><span>Tickets sold</span></div>
      <div><b>${s.revenue_cents ? money(s.revenue_cents) : money(1).replace(/[\d.,]+/, "0")}</b><span>Revenue</span></div>
      <div><b>${s.checked_in}</b><span>Checked in</span></div>
      <div><b>${s.pending_registrations}</b><span>Awaiting payment</span></div>
      ${s.refunded_cents ? `<div><b>${money(s.refunded_cents)}</b><span>Refunded</span></div>` : ""}
    </div>
    <section class="panel"><h2>Tickets sold, last 14 days</h2>
      <div class="spark" role="img" aria-label="Daily ticket sales">${s.daily.map(d => `<i style="height:${Math.round(d.tickets / max * 100)}%" title="${esc(fmtDay(d.date))}: ${d.tickets}"></i>`).join("")}</div>
      <div class="spark-labels"><span>${esc(fmtDay(s.daily[0].date))}</span><span>Today</span></div></section>
    <section class="panel"><h2>Your public ticket page</h2>
      <p class="muted">Attendees can browse your published events and register here. No account needed.</p>
      <div class="copyrow"><input readonly value="${esc(link)}" aria-label="Public page link"><button id="copy" class="ghost">Copy link</button><a class="btn" href="${esc(link)}" target="_blank" rel="noopener">Open page</a></div></section>
    <section><h2 style="margin-bottom:.9rem">Coming up</h2>
      ${upcoming.length ? `<div class="tickets">${upcoming.map(e => ticketHTML(e, { href: `#/events/${e.id}` })).join("")}</div>`
        : `<div class="empty"><h3>Nothing scheduled yet</h3><p>Publish an event and it shows up here and on your public page.</p><a class="btn" href="#/events">Go to events</a></div>`}
    </section>`;
  $("#copy").onclick = () => navigator.clipboard.writeText(link).then(() => toast("Link copied"));
}

async function viewEvents(v) {
  const events = await Api.request(orgPath("/events"));
  v.innerHTML = `<div class="page-head"><h1>Events</h1>${can("admin") ? `<button id="new-ev">New event</button>` : ""}</div>
    ${events.length ? `<div class="tickets">${events.map(e => ticketHTML(e, { href: `#/events/${e.id}` })).join("")}</div>`
      : `<div class="empty"><h3>No events yet</h3><p>${can("admin") ? "Create your first event, add ticket types, then publish it." : "Ask an admin to create an event."}</p></div>`}`;
  if (can("admin")) $("#new-ev").onclick = () => eventDialog();
}

function eventDialog(ev) {
  dialog(`<h2>${ev ? "Edit event" : "New event"}</h2><form id="f">
    <div class="field"><label for="t">Title</label><input id="t" required value="${esc(ev?.title)}"></div>
    <div class="row"><div class="field"><label for="s">Starts</label><input id="s" type="datetime-local" required value="${toLocal(ev?.starts_at)}"></div>
    <div class="field"><label for="en">Ends (optional)</label><input id="en" type="datetime-local" value="${toLocal(ev?.ends_at)}"></div></div>
    <div class="row"><div class="field"><label for="ve">Venue</label><input id="ve" value="${esc(ev?.venue)}"></div>
    <div class="field"><label for="se">Ticket sales close (optional)</label><input id="se" type="datetime-local" value="${toLocal(ev?.sales_end_at)}"></div></div>
    <div class="field"><label for="cv">Cover image URL (https, optional)</label><input id="cv" type="url" placeholder="https://…" value="${esc(ev?.cover_url)}"></div>
    <div class="field"><label for="de">Description</label><textarea id="de">${esc(ev?.description)}</textarea></div>
    <p class="error" role="alert"></p><div class="actions"><button>${ev ? "Save changes" : "Create event"}</button><button type="button" class="ghost" data-close>Cancel</button></div></form>`,
    async d => {
      const body = { title: $("#t", d).value, starts_at: fromLocal($("#s", d).value), ends_at: fromLocal($("#en", d).value),
        sales_end_at: fromLocal($("#se", d).value), cover_url: $("#cv", d).value.trim() || null, venue: $("#ve", d).value, description: $("#de", d).value };
      const saved = ev ? await Api.request(orgPath(`/events/${ev.id}`), { method: "PATCH", body }) : await Api.request(orgPath("/events"), { method: "POST", body });
      toast(ev ? "Event saved" : "Event created");
      location.hash = `#/events/${saved.id}`; route();
    });
}

function payCell(r) {
  if (!r.payment_status) return r.total_cents ? `<span class="muted">not started</span>` : "";
  const label = { awaiting_verification: "verify UPI", requires_payment: "unpaid", refund_pending: "refund due" }[r.payment_status] || r.payment_status;
  return `<span class="badge ${r.payment_status}">${label}</span><br><small class="muted">${esc(r.payment_provider)}${r.upi_utr ? ` · UTR <span class="code">${esc(r.upi_utr)}</span>` : ""}</small>`;
}

async function viewEvent(v, id) {
  const ev = await Api.request(orgPath(`/events/${id}`));
  const [regs, waitlist] = can("staff") ? await Promise.all([Api.request(orgPath(`/events/${id}/registrations`)), Api.request(orgPath(`/events/${id}/waitlist`))]) : [[], []];
  const ttName = Object.fromEntries(ev.ticket_types.map(t => [t.id, t.name]));
  const toVerify = regs.filter(r => r.payment_status === "awaiting_verification");
  const pubLink = `${location.origin}/events.html?org=${S.org.slug}&event=${ev.id}`;
  v.innerHTML = `<p><a href="#/events">Back to events</a></p>
    <div class="page-head"><div><span class="badge ${ev.status}">${ev.status}</span><h1 style="margin-top:.4rem">${esc(ev.title)}</h1>
      <p class="muted" style="margin:.3rem 0 0">${esc(fmtDate(ev.starts_at))}${ev.venue ? ", " + esc(ev.venue) : ""}${ev.sales_end_at ? ` · sales close ${esc(fmtDate(ev.sales_end_at))}` : ""}</p></div>
      ${can("admin") ? `<div class="actions">
        ${ev.status === "draft" ? `<button data-st="published">Publish</button>` : ev.status === "published" ? `<button class="ghost" data-st="draft">Unpublish</button>` : ""}
        ${ev.status !== "cancelled" ? `<button class="ghost" data-st="cancelled">Cancel event</button>` : ""}
        <button class="ghost" id="edit">Edit</button><button class="danger" id="del">Delete</button></div>` : ""}</div>
    ${ev.description ? `<p>${esc(ev.description)}</p>` : ""}
    ${ev.status === "published" ? `<div class="copyrow" style="margin-bottom:1.25rem"><input readonly value="${esc(pubLink)}" aria-label="Event link"><button class="ghost" id="copy-ev">Copy event link</button></div>` : ""}
    ${toVerify.length && can("admin") ? `<div class="alert"><span>${toVerify.length} UPI payment${toVerify.length > 1 ? "s" : ""} to verify. Match each UTR to a credit in your bank or UPI app, then approve.</span></div>` : ""}
    <section class="panel"><h2>Ticket types</h2>
      ${ev.ticket_types.length ? `<div class="table-wrap"><table><thead><tr><th>Name</th><th>Price</th><th>Sold</th><th>Capacity</th>${can("admin") ? "<th></th>" : ""}</tr></thead><tbody>
        ${ev.ticket_types.map(t => `<tr><td>${esc(t.name)}</td><td>${money(t.price_cents)}</td><td>${t.sold}</td><td>${t.capacity}</td>
          ${can("admin") ? `<td><div class="actions"><button class="small ghost" data-tt="${t.id}">Edit</button></div></td>` : ""}</tr>`).join("")}</tbody></table></div>`
        : `<p class="muted">No ticket types yet. Add one before publishing.</p>`}
      ${can("admin") ? `<form id="tt-form" class="row" style="margin-top:1rem;align-items:end">
        <div><label for="tn">Name</label><input id="tn" required placeholder="General admission"></div>
        <div><label for="tp">Price (${esc(CURRENCY)})</label><input id="tp" type="number" min="0" step="0.01" value="0" required></div>
        <div><label for="tc">Capacity</label><input id="tc" type="number" min="1" value="100" required></div>
        <div style="flex:0 0 auto"><button>Add ticket type</button></div></form><p class="error" id="tt-err" role="alert"></p>` : ""}</section>
    ${can("staff") ? `<section class="panel"><div class="panel-head"><h2>Registrations (${regs.filter(r => r.status !== "cancelled").length})</h2>
      ${regs.length ? `<button class="ghost small" id="csv">Export CSV</button>` : ""}</div>
      ${regs.length ? `<div class="table-wrap"><table><thead><tr><th>Attendee</th><th>Ticket</th><th>Qty</th><th>Total</th><th>Status</th><th>Payment</th><th></th></tr></thead><tbody>
        ${regs.map(r => `<tr><td>${esc(r.attendee_name)}<br><small class="muted">${esc(r.attendee_email)}</small></td><td>${esc(ttName[r.ticket_type_id] || "")}<br><span class="code">${esc(r.code)}</span></td>
          <td>${r.quantity}</td><td>${money(r.total_cents)}${r.discount_cents ? `<br><small class="muted">−${money(r.discount_cents)} promo</small>` : ""}</td>
          <td><span class="badge ${r.checked_in_at ? "checked" : r.status}">${r.checked_in_at ? "checked in" : r.status}</span></td>
          <td>${payCell(r)}</td>
          <td><div class="actions">
            ${can("admin") && r.payment_status === "awaiting_verification" ? `<button class="small ok" data-upi="${r.payment_id}" data-ok="true">Approve</button><button class="small ghost" data-upi="${r.payment_id}" data-ok="false">Reject</button>` : ""}
            ${can("admin") && r.payment_status === "refund_pending" ? `<button class="small ghost" data-refunded="${r.payment_id}">Mark refunded</button>` : ""}
            ${r.status === "confirmed" && !r.checked_in_at ? `<button class="small" data-checkin="${r.id}">Check in</button>` : ""}
            ${can("admin") && r.status !== "cancelled" && !r.checked_in_at ? `<button class="small danger" data-cancel="${r.id}" data-paid="${r.payment_status === "succeeded"}">Cancel</button>` : ""}</div></td></tr>`).join("")}</tbody></table></div>`
        : `<p class="muted">Nobody has registered yet.</p>`}</section>
      ${waitlist.length ? `<section class="panel"><h2>Waitlist (${waitlist.length})</h2><div class="table-wrap"><table><thead><tr><th>Name</th><th>Ticket</th><th>Joined</th><th>Status</th></tr></thead><tbody>
        ${waitlist.map(w => `<tr><td>${esc(w.name)}<br><small class="muted">${esc(w.email)}</small></td><td>${esc(ttName[w.ticket_type_id] || "")}</td><td>${esc(fmtDate(w.created_at))}</td>
          <td>${w.notified_at ? `<span class="badge confirmed">emailed</span>` : `<span class="badge pending">waiting</span>`}</td></tr>`).join("")}</tbody></table></div>
        <p class="muted" style="margin-top:.6rem">When seats free up (a cancellation or an expired hold), the next people on the list are emailed automatically.</p></section>` : ""}` : ""}`;

  $("#copy-ev") && ($("#copy-ev").onclick = () => navigator.clipboard.writeText(pubLink).then(() => toast("Link copied")));
  $$("[data-st]", v).forEach(b => b.onclick = async () => {
    if (b.dataset.st === "cancelled" && !confirm("Cancel this event? Every booking is cancelled, paid ones are refunded, and attendees are emailed. This can't be undone.")) return;
    act(() => Api.request(orgPath(`/events/${id}`), { method: "PATCH", body: { status: b.dataset.st } }), "Event " + (b.dataset.st === "published" ? "published" : "updated"))();
  });
  if (can("admin")) {
    $("#edit").onclick = () => eventDialog(ev);
    $("#del").onclick = async () => { if (!confirm("Delete this event permanently?")) return;
      try { await Api.request(orgPath(`/events/${id}`), { method: "DELETE" }); toast("Event deleted"); location.hash = "#/events"; } catch (e) { toast(e.message, "bad"); } };
    $("#tt-form").onsubmit = async e => { e.preventDefault();
      try { await Api.request(orgPath(`/events/${id}/ticket-types`), { method: "POST", body: { name: $("#tn").value, price_cents: Math.round(parseFloat($("#tp").value) * 100), capacity: Number($("#tc").value) } }); toast("Ticket type added"); route(); }
      catch (err) { $("#tt-err").textContent = err.message; } };
    $$("[data-tt]", v).forEach(b => b.onclick = () => {
      const t = ev.ticket_types.find(x => x.id === Number(b.dataset.tt));
      dialog(`<h2>Edit ticket type</h2><form><div class="field"><label for="a">Name</label><input id="a" required value="${esc(t.name)}"></div>
        <div class="row"><div class="field"><label for="b">Price (${esc(CURRENCY)})</label><input id="b" type="number" min="0" step="0.01" value="${t.price_cents / 100}"></div>
        <div class="field"><label for="c">Capacity</label><input id="c" type="number" min="${Math.max(1, t.sold)}" value="${t.capacity}"></div></div>
        <p class="error"></p><div class="actions"><button>Save</button><button type="button" class="ghost" data-close>Cancel</button></div></form>`,
        async d => { await Api.request(orgPath(`/events/${id}/ticket-types/${t.id}`), { method: "PATCH", body: { name: $("#a", d).value, price_cents: Math.round(parseFloat($("#b", d).value) * 100), capacity: Number($("#c", d).value) } }); toast("Saved"); route(); });
    });
  }
  $("#csv") && ($("#csv").onclick = () => Api.download(orgPath(`/events/${id}/registrations.csv`), `registrations-${ev.title.replace(/\W+/g, "-").toLowerCase()}.csv`).catch(e => toast(e.message, "bad")));
  $$("[data-checkin]", v).forEach(b => b.onclick = act(() => Api.request(orgPath(`/registrations/${b.dataset.checkin}/check-in`), { method: "POST" }), "Checked in"));
  $$("[data-upi]", v).forEach(b => b.onclick = act(() => Api.request(orgPath(`/payments/${b.dataset.upi}/upi-verify?approve=${b.dataset.ok}`), { method: "POST" }), b.dataset.ok === "true" ? "Payment approved, ticket sent" : "Payment rejected"));
  $$("[data-refunded]", v).forEach(b => b.onclick = async () => { if (!confirm("Confirm you've sent the money back to the attendee?")) return; act(() => Api.request(orgPath(`/payments/${b.dataset.refunded}/mark-refunded`), { method: "POST" }), "Marked refunded")(); });
  $$("[data-cancel]", v).forEach(b => b.onclick = async () => {
    if (!confirm(b.dataset.paid === "true" ? "Cancel this registration? The seats are released and the payment is refunded." : "Cancel this registration and release the seats?")) return;
    act(() => Api.request(orgPath(`/registrations/${b.dataset.cancel}/cancel`), { method: "POST" }), "Registration cancelled")();
  });
}

/* ------------------------------------------------------------ check-in with camera QR scanning */
let CAM = null;
function stopCamera() { if (CAM) { CAM.stream.getTracks().forEach(t => t.stop()); cancelAnimationFrame(CAM.raf); CAM = null; } }

async function viewCheckin(v) {
  const recent = [];
  const hasDetector = "BarcodeDetector" in window;
  v.innerHTML = `<div class="page-head"><h1>Check-in</h1></div>
    <section class="panel"><form class="scan" id="scan"><label class="sr" for="code">Ticket code</label>
      <input id="code" placeholder="EF-XXXXXXXX" autocomplete="off" autocapitalize="characters" spellcheck="false" autofocus><button>Check in</button>
      <button type="button" class="ghost" id="cam">${hasDetector ? "Scan QR with camera" : "Camera scan unavailable"}</button></form>
      <div id="camwrap"></div>
      <div id="res" aria-live="polite"></div></section>
    <section class="panel"><h2>This session</h2><div id="recent"><p class="muted">Checked-in guests appear here.</p></div></section>`;
  const submit = async code => {
    try {
      const r = await Api.request(orgPath("/check-in"), { method: "POST", body: { code } });
      $("#res").innerHTML = `<div class="result ok"><h3>${esc(r.attendee_name)} is in</h3><p style="margin:0">${r.quantity} ticket${r.quantity > 1 ? "s" : ""}, code <span class="code">${esc(r.code)}</span></p></div>`;
      navigator.vibrate?.(80);
      recent.unshift(r); $("#recent").innerHTML = `<table><tbody>${recent.map(x => `<tr><td>${esc(x.attendee_name)}</td><td><span class="code">${esc(x.code)}</span></td><td>${x.quantity}</td></tr>`).join("")}</tbody></table>`;
    } catch (err) { $("#res").innerHTML = `<div class="result bad"><h3>Not admitted</h3><p style="margin:0">${esc(err.message)}</p></div>`; navigator.vibrate?.([60, 40, 60]); }
  };
  $("#scan").onsubmit = async e => {
    e.preventDefault(); const code = $("#code").value.trim(); if (!code) return;
    await submit(code); $("#code").value = ""; $("#code").focus();
  };
  $("#cam").disabled = !hasDetector;
  $("#cam").onclick = async () => {
    if (CAM) { stopCamera(); $("#camwrap").innerHTML = ""; $("#cam").textContent = "Scan QR with camera"; return; }
    try {
      const stream = await navigator.mediaDevices.getUserMedia({ video: { facingMode: "environment" } });
      $("#camwrap").innerHTML = `<div class="camera"><video playsinline muted></video></div>`;
      const video = $("#camwrap video"); video.srcObject = stream; await video.play();
      const detector = new BarcodeDetector({ formats: ["qr_code"] });
      CAM = { stream, raf: 0, last: "", lastAt: 0 };
      $("#cam").textContent = "Stop camera";
      const tick = async () => {
        if (!CAM) return;
        try {
          const [hit] = await detector.detect(video);
          const now = Date.now();
          if (hit && (hit.rawValue !== CAM.last || now - CAM.lastAt > 4000)) { CAM.last = hit.rawValue; CAM.lastAt = now; await submit(hit.rawValue); }
        } catch {}
        if (CAM) CAM.raf = requestAnimationFrame(tick);
      };
      tick();
    } catch (e) { toast("Couldn't open the camera: " + e.message, "bad"); }
  };
}

/* ------------------------------------------------------------ promo codes */
async function viewPromos(v) {
  const [promos, events] = await Promise.all([Api.request(orgPath("/promo-codes")), Api.request(orgPath("/events"))]);
  const evName = Object.fromEntries(events.map(e => [e.id, e.title]));
  v.innerHTML = `<div class="page-head"><h1>Promo codes</h1></div>
    <section class="panel"><h2>New code</h2><form id="pf">
      <div class="row"><div><label for="pc">Code</label><input id="pc" required placeholder="EARLYBIRD" pattern="[A-Za-z0-9_\\-]{3,40}"></div>
        <div><label for="pk">Discount</label><select id="pk"><option value="pct">Percent off</option><option value="amt">Fixed amount off</option></select></div>
        <div><label for="pv">Value</label><input id="pv" type="number" min="0.01" step="0.01" required placeholder="20"></div></div>
      <div class="row" style="margin-top:.75rem"><div><label for="pe">Event</label><select id="pe"><option value="">All events</option>${events.map(e => `<option value="${e.id}">${esc(e.title)}</option>`).join("")}</select></div>
        <div><label for="pm">Max uses (optional)</label><input id="pm" type="number" min="1"></div>
        <div><label for="px">Expires (optional)</label><input id="px" type="datetime-local"></div></div>
      <p class="error" id="perr" role="alert" style="margin-top:.75rem"></p><button>Create code</button></form></section>
    <section class="panel"><h2>Codes</h2>${promos.length ? `<div class="table-wrap"><table><thead><tr><th>Code</th><th>Discount</th><th>Applies to</th><th>Used</th><th>Expires</th><th></th></tr></thead><tbody>
      ${promos.map(p => `<tr><td><span class="code">${esc(p.code)}</span> ${p.active ? "" : `<span class="badge cancelled">off</span>`}</td>
        <td>${p.percent_off ? p.percent_off + "%" : ""}${p.amount_off_cents ? money(p.amount_off_cents) : ""}</td><td>${p.event_id ? esc(evName[p.event_id] || "Event") : "All events"}</td>
        <td>${p.used}${p.max_uses ? ` / ${p.max_uses}` : ""}</td><td>${p.expires_at ? esc(fmtDate(p.expires_at)) : "Never"}</td>
        <td><div class="actions"><button class="small ghost" data-toggle="${p.id}" data-on="${!p.active}">${p.active ? "Disable" : "Enable"}</button></div></td></tr>`).join("")}</tbody></table></div>`
      : `<p class="muted">No codes yet. Create one for early birds, students or partners.</p>`}</section>`;
  $("#pf").onsubmit = async e => {
    e.preventDefault();
    const val = parseFloat($("#pv").value), pct = $("#pk").value === "pct";
    const body = { code: $("#pc").value.trim(), percent_off: pct ? Math.round(val) : 0, amount_off_cents: pct ? 0 : Math.round(val * 100),
      event_id: $("#pe").value ? Number($("#pe").value) : null, max_uses: $("#pm").value ? Number($("#pm").value) : null, expires_at: fromLocal($("#px").value) };
    try { await Api.request(orgPath("/promo-codes"), { method: "POST", body }); toast("Promo code created"); route(); } catch (err) { $("#perr").textContent = err.message; }
  };
  $$("[data-toggle]", v).forEach(b => b.onclick = act(() => Api.request(orgPath(`/promo-codes/${b.dataset.toggle}`), { method: "PATCH", body: { active: b.dataset.on === "true" } }), "Updated"));
}

/* ------------------------------------------------------------ team */
async function viewTeam(v) {
  const [members, invites] = await Promise.all([Api.request(orgPath("/members")), can("admin") ? Api.request(orgPath("/invitations")) : []]);
  const ownerCount = members.filter(m => m.role === "owner").length;
  v.innerHTML = `<div class="page-head"><h1>Team</h1></div>
    <section class="panel"><div class="table-wrap"><table><thead><tr><th>Member</th><th>Role</th><th></th></tr></thead><tbody>
      ${members.map(m => { const editable = can("admin") && (S.org.role === "owner" || m.role !== "owner");
        return `<tr><td>${esc(m.full_name)}<br><small class="muted">${esc(m.email)}</small></td><td>
        ${editable ? `<select data-role="${m.user_id}" aria-label="Role for ${esc(m.full_name)}">${["owner", "admin", "staff", "viewer"].filter(r => r !== "owner" || S.org.role === "owner").map(r => `<option ${r === m.role ? "selected" : ""}>${r}</option>`).join("")}</select>` : `<span class="badge">${m.role}</span>`}</td>
        <td><div class="actions">${editable && !(m.role === "owner" && ownerCount < 2) ? `<button class="small danger" data-rm="${m.user_id}">Remove</button>` : ""}</div></td></tr>`; }).join("")}</tbody></table></div></section>
    ${can("admin") ? `<section class="panel"><h2>Invite a teammate</h2><p class="muted">They get an email link that works once, for 7 days. No account yet? They create one from the link. Roles: <b>viewer</b> reads, <b>staff</b> checks guests in, <b>admin</b> manages events, payments and people, <b>owner</b> controls everything.</p>
      <form id="add" class="row" style="align-items:end"><div><label for="me">Email</label><input id="me" type="email" required></div>
      <div><label for="mr">Role</label><select id="mr"><option>staff</option><option>viewer</option><option>admin</option>${S.org.role === "owner" ? "<option>owner</option>" : ""}</select></div>
      <div style="flex:0 0 auto"><button>Send invite</button></div></form><p class="error" id="add-err" role="alert"></p>
      ${invites.length ? `<h3 style="margin:1rem 0 .5rem">Pending invitations</h3><table><tbody>${invites.map(i => `<tr><td>${esc(i.email)}</td><td><span class="badge">${i.role}</span></td><td class="muted">expires ${esc(fmtDate(i.expires_at))}</td>
        <td><div class="actions"><button class="small danger" data-revoke="${i.id}">Revoke</button></div></td></tr>`).join("")}</tbody></table>` : ""}</section>` : ""}`;
  $$("[data-role]", v).forEach(s => s.onchange = async () => { try { await Api.request(orgPath(`/members/${s.dataset.role}`), { method: "PATCH", body: { role: s.value } }); toast("Role updated"); route(); } catch (e) { toast(e.message, "bad"); route(); } });
  $$("[data-rm]", v).forEach(b => b.onclick = async () => { if (!confirm("Remove this member?")) return; act(() => Api.request(orgPath(`/members/${b.dataset.rm}`), { method: "DELETE" }), "Member removed")(); });
  $$("[data-revoke]", v).forEach(b => b.onclick = act(() => Api.request(orgPath(`/invitations/${b.dataset.revoke}`), { method: "DELETE" }), "Invitation revoked"));
  if (can("admin")) $("#add").onsubmit = async e => {
    e.preventDefault();
    try {
      const r = await Api.request(orgPath("/invitations"), { method: "POST", body: { email: $("#me").value, role: $("#mr").value } });
      dialog(`<h2>Invitation sent</h2><p>We emailed <b>${esc(r.email)}</b>. You can also share this link with them directly:</p>
        <div class="copyrow"><input readonly value="${esc(r.invite_link)}"><button type="button" class="ghost" id="cp">Copy</button></div>
        <div class="actions" style="margin-top:1rem"><button type="button" data-close>Done</button></div>`, null, () => route());
      $("#cp").onclick = () => navigator.clipboard.writeText(r.invite_link).then(() => toast("Link copied"));
    } catch (err) { $("#add-err").textContent = err.message; }
  };
}

/* ------------------------------------------------------------ branding + payment settings */
async function viewSettings(v) {
  const o = S.org;
  let picked = o.theme || "brutal-aurora";
  const cfg = await Api.request("/api/config");
  v.innerHTML = `<div class="page-head"><h1>Branding & payments</h1></div>
    <form id="sf">
    <section class="panel"><h2>Design theme</h2><p class="muted">Used on your console and your public ticket page. Click to preview, then save.</p>
      <div class="themes">${THEMES.map(t => `<button type="button" class="theme-card" data-theme-id="${t.id}" aria-pressed="${t.id === picked}">
        <div class="sw"><span style="background:${t.sw[0]};color:${t.sw[1]}">Aa</span><span style="background:${t.sw[1]}"></span><span style="background:${t.sw[2]}"></span></div>
        <div class="meta"><b>${t.name}</b><small>${t.note}</small></div></button>`).join("")}</div>
      <div class="row" style="margin-top:1rem"><div class="field"><label for="bc">Brand color (optional, overrides the theme accent)</label>
        <div class="row"><input id="bc" type="color" value="${esc(o.brand_color || "#5b3ff2")}" style="flex:0 0 70px"><label style="display:flex;gap:.4rem;align-items:center;font-weight:500"><input type="checkbox" id="bcon" style="width:auto" ${o.brand_color ? "checked" : ""}> Use my brand color</label></div></div>
        <div class="field"><label for="lg">Logo URL (https)</label><input id="lg" type="url" placeholder="https://…/logo.png" value="${esc(o.logo_url)}"></div></div>
      <div class="row"><div class="field"><label for="nm">Organization name</label><input id="nm" required minlength="2" value="${esc(o.name)}"></div>
        <div class="field"><label for="se">Support email shown to attendees</label><input id="se" type="email" value="${esc(o.support_email)}"></div></div>
    </section>
    <section class="panel"><h2>Payments</h2>
      <div class="row"><div class="field"><label for="cu">Currency</label><select id="cu">${["INR", "USD", "EUR", "GBP", "AED", "SGD"].map(c => `<option ${c === o.currency ? "selected" : ""}>${c}</option>`).join("")}</select></div>
        <div class="field"><label>Card / netbanking / wallets via Razorpay</label><p style="margin:.4rem 0 0">${cfg.razorpay ? `<span class="badge confirmed">connected</span>` : `<span class="badge">off</span> <small class="muted"></small>`}</p></div></div>
      <h3 style="margin:.5rem 0">Direct UPI (no gateway fees)</h3>
      <p class="muted">Attendees pay straight to your UPI ID from GPay, PhonePe, Paytm or BHIM, then enter the UTR. You approve each one after checking your bank app. INR only.</p>
      <div class="row"><div class="field"><label for="vpa">Your UPI ID</label><input id="vpa" placeholder="yourname@okaxis" value="${esc(o.upi_vpa)}"></div>
        <div class="field"><label for="pn">Payee name</label><input id="pn" placeholder="${esc(o.name)}" value="${esc(o.upi_payee_name)}"></div></div>
      ${cfg.payment_mode === "demo" ? `<p class="notice">Demo payments are on (PAYMENT_MODE=demo): the public page shows a simulated "Pay" option. No money moves.</p>` : ""}
    </section>
    <p class="error" id="serr" role="alert"></p>
    <div class="actions"><button>Save settings</button><button type="button" class="ghost" id="reset">Discard changes</button></div></form>`;
  const preview = () => applyTheme(picked, $("#bcon").checked ? $("#bc").value : null);
  $$(".theme-card", v).forEach(b => b.onclick = () => { picked = b.dataset.themeId; $$(".theme-card", v).forEach(x => x.setAttribute("aria-pressed", x === b)); preview(); });
  $("#bc").oninput = () => { $("#bcon").checked = true; preview(); };
  $("#bcon").onchange = preview;
  $("#reset").onclick = () => { applyTheme(o.theme, o.brand_color); route(); };
  $("#sf").onsubmit = async e => {
    e.preventDefault(); $("#serr").textContent = "";
    const body = { name: $("#nm").value.trim(), theme: picked, brand_color: $("#bcon").checked ? $("#bc").value : "", logo_url: $("#lg").value.trim(),
      currency: $("#cu").value, upi_vpa: $("#vpa").value.trim(), upi_payee_name: $("#pn").value.trim(), support_email: $("#se").value.trim() || null };
    try { await Api.request(orgPath(""), { method: "PATCH", body }); await loadOrgs(); toast("Settings saved"); renderShell(); location.hash = "#/settings"; }
    catch (err) { $("#serr").textContent = err.message; }
  };
}

async function viewActivity(v) {
  if (!can("admin")) { v.innerHTML = `<div class="empty"><h3>Admins only</h3><p>Ask an admin to review activity.</p></div>`; return; }
  const rows = await Api.request(orgPath("/audit?limit=100"));
  v.innerHTML = `<div class="page-head"><h1>Activity</h1></div><section class="panel"><div class="table-wrap"><table><thead><tr><th>When</th><th>Who</th><th>What</th></tr></thead><tbody>
    ${rows.map(r => `<tr><td>${esc(fmtDate(r.created_at))}</td><td>${esc(r.actor_label)}</td><td><span class="code">${esc(r.action)}</span> ${r.meta && Object.keys(r.meta).length ? `<small class="muted">${esc(JSON.stringify(r.meta))}</small>` : ""}</td></tr>`).join("")}</tbody></table></div></section>`;
}

boot();
