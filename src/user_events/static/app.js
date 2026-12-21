// User Events Monitor UI. Relative URLs only (CAI serves the app under its own host/prefix).
// Every value from the database is written with textContent / createTextNode, never innerHTML.
"use strict";

const $ = (id) => document.getElementById(id);
const FILTER_KEYS = ["event", "ip", "ua", "from", "to"]; // users: the picker, as repeated user=
const MAX_USERS = 50; // the server refuses more
const SERIES = "#257de0"; // dataviz reference palette, categorical slot 1 (single series: no legend)
// the browser's zone: the server filters, buckets per day and shows times in it
const TZ = Intl.DateTimeFormat().resolvedOptions().timeZone || "UTC";
const state = { page: 1, size: 50, total: 0, filters: new URLSearchParams() }; // filters = last applied
const picker = { all: [], selected: new Set() }; // users from api/users; the form's selection
const PII_KEYS = ["ip", "ua"]; // with the users, the filters a viewer without personal-data access can't use
let pii = false; // from api/config: may this viewer see personal data? The server masks either way
const charts = {};

function el(tag, opts = {}, ...children) {
  const node = document.createElement(tag);
  if (opts.className) node.className = opts.className;
  if (opts.title) node.title = opts.title;
  if (opts.text !== undefined && opts.text !== null) node.textContent = String(opts.text);
  for (const c of children) if (c) node.append(c);
  return node;
}

// ---- filters <-> URL ---------------------------------------------------------------------------
// ---- range dropdown <-> date pickers -----------------------------------------------------------
const RANGE_DAYS = { "7d": 7, "30d": 30, "1y": 365 }; // as the server: the last N days in TZ, ending today
const ymd = (d) => new Intl.DateTimeFormat("en-CA", { timeZone: TZ }).format(d); // YYYY-MM-DD in TZ
function rangeDates(range) {
  const now = new Date();
  if (range === "24h") return [ymd(new Date(now - 24 * 3600e3)), ymd(now)];
  const today = new Date(ymd(now) + "T12:00:00Z"); // noon UTC: day arithmetic without DST edges
  return [new Date(today - (RANGE_DAYS[range] - 1) * 86400e3).toISOString().slice(0, 10), ymd(now)];
}
function syncDates() { // a chosen range fills the pickers
  const r = $("f-range").value;
  if (!r) return;
  [$("f-from").value, $("f-to").value] = rangeDates(r);
}

function readForm() {
  const p = new URLSearchParams();
  const range = $("f-range").value;
  if (range) p.set("range", range);
  for (const k of FILTER_KEYS) {
    if (range && (k === "from" || k === "to")) continue; // the range decides; the pickers only show it
    if (!pii && PII_KEYS.includes(k)) continue;
    const v = $("f-" + k).value.trim();
    if (v) p.set(k, v);
  }
  if (pii) for (const u of [...picker.selected].sort()) p.append("user", u);
  return p;
}

function writeForm(p) {
  const sel = $("f-event");
  const ev = p.get("event");
  // the event list loads asynchronously: add the option so the value from the URL sticks
  if (ev && ![...sel.options].some((o) => o.value === ev)) sel.append(el("option", { text: ev }));
  for (const k of FILTER_KEYS) $("f-" + k).value = p.get(k) || "";
  // no range and no dates: the default, the last 7 days
  $("f-range").value = p.get("range") || (p.get("from") || p.get("to") ? "" : "7d");
  syncDates();
  picker.selected = new Set(p.getAll("user").filter(Boolean));
  renderUserPicker();
}

// ---- user picker -------------------------------------------------------------------------------
function renderUserPicker() {
  const sel = [...picker.selected].sort();
  const btn = $("f-users-btn");
  btn.textContent = !sel.length ? "All users" : sel.length === 1 ? sel[0] : `${sel.length} users`;
  btn.title = sel.join(", ");
  $("f-users-count").textContent = sel.length ? `${sel.length} of max ${MAX_USERS} selected` : "";
  const q = $("f-users-search").value.trim().toLowerCase();
  // selected users first (also ones from the URL that the list doesn't have), then the rest
  const known = new Map(picker.all.map((u) => [u.username, u]));
  const items = [...sel.map((n) => known.get(n) || { username: n, name: null }),
                 ...picker.all.filter((u) => !picker.selected.has(u.username))];
  const list = $("f-users-list");
  list.replaceChildren();
  let shown = 0;
  for (const u of items) {
    if (q && !u.username.toLowerCase().includes(q) && !(u.name || "").toLowerCase().includes(q)) continue;
    if (++shown > 200 && !picker.selected.has(u.username)) continue; // keep the DOM small; search narrows it
    const box = el("input", { className: "form-check-input" });
    box.type = "checkbox";
    box.value = u.username;
    box.checked = picker.selected.has(u.username);
    box.disabled = !box.checked && picker.selected.size >= MAX_USERS;
    list.append(el("label", { className: "form-check user-picker-item" }, box,
      el("span", { className: "form-check-label", text: u.username }),
      u.name ? el("span", { className: "small text-body-secondary ms-1", text: u.name }) : null));
  }
  if (!shown) list.append(el("div", { className: "small text-body-secondary py-1", text: "No matching users" }));
  else if (shown > 200) list.append(el("div", { className: "small text-body-secondary py-1",
    text: `${(shown - 200).toLocaleString()} more: search to narrow` }));
}

async function loadUsers() {
  try {
    picker.all = await getJson("api/users");
    renderUserPicker();
  } catch (e) {
    showError("Could not load users: " + e.message);
  }
}

// API query: the applied filters plus the viewer's zone (kept out of the page URL)
function apiParams() {
  const p = new URLSearchParams(state.filters);
  p.set("tz", TZ);
  return p;
}

function syncUrl() {
  const p = new URLSearchParams(state.filters);
  if (state.page > 1) p.set("page", state.page);
  if (state.size !== 50) p.set("size", state.size);
  const qs = p.toString();
  history.replaceState(null, "", qs ? "?" + qs : location.pathname);
}

// ---- data --------------------------------------------------------------------------------------
async function getJson(url) {
  const res = await fetch(url, { headers: { Accept: "application/json" } });
  let body = null;
  try { body = await res.json(); } catch { /* not JSON */ }
  if (!res.ok) throw new Error((body && body.error) || `${res.status} ${res.statusText}`);
  return body;
}

function showError(msg) {
  $("error").textContent = msg || "";
  $("error").hidden = !msg;
}

async function loadAll() {
  showError("");
  state.filters = readForm();
  syncUrl();
  await Promise.all([loadSummary(), loadEvents()]);
}

async function loadEvents() {
  const p = apiParams();
  p.set("page", state.page);
  p.set("size", state.size);
  $("loading").hidden = false;
  try {
    const data = await getJson("api/events?" + p);
    state.total = data.total;
    renderEvents(data);
  } catch (e) {
    showError("Could not load events: " + e.message);
    $("events").replaceChildren();
  } finally {
    $("loading").hidden = true;
  }
}

async function loadSummary() {
  try {
    renderSummary(await getJson("api/summary?" + apiParams()));
  } catch (e) {
    showError("Could not load summary: " + e.message);
  }
}

async function loadEventNames() {
  try {
    const names = await getJson("api/event-names");
    const sel = $("f-event");
    const current = new URLSearchParams(location.search).get("event") || sel.value;
    sel.replaceChildren(el("option", { text: "All events" }));
    sel.firstChild.value = "";
    for (const n of names) sel.append(el("option", { text: n }));
    if (current && !names.includes(current)) sel.append(el("option", { text: current }));
    sel.value = current || "";
  } catch (e) {
    showError("Could not load event names: " + e.message);
  }
}

async function loadConfig() {
  try {
    const c = await getJson("api/config");
    $("dbinfo").textContent = `${c.db_user}@${c.db_host}/${c.db_name} (read-only)`;
    $("whoami").textContent = c.user ? "Signed in as " + c.user : "";
    pii = c.pii === true;
  } catch { /* stays masked */ }
  for (const col of document.querySelectorAll(".pii-filter")) col.hidden = !pii;
  $("pii-note").hidden = pii;
}

// ---- JSON description as nested tables -----------------------------------------------------------
function renderJson(value) {
  if (value === null) return el("span", { className: "json-null", text: "null" });
  if (Array.isArray(value) || typeof value === "object") {
    const entries = Array.isArray(value) ? value.map((v, i) => [String(i), v]) : Object.entries(value);
    if (!entries.length) return el("span", { className: "json-null", text: Array.isArray(value) ? "[]" : "{}" });
    const tbody = el("tbody");
    for (const [k, v] of entries) tbody.append(el("tr", {}, el("th", { text: k }), el("td", {}, renderJson(v))));
    return el("table", { className: "table table-sm table-bordered json-table" }, tbody);
  }
  if (typeof value === "number") return el("span", { className: "json-num", text: value });
  return el("span", { text: value });
}

function renderDescription(raw) {
  if (raw === null || raw === undefined || raw === "") return el("span", { className: "json-null", text: "—" });
  let parsed;
  try {
    parsed = JSON.parse(raw);
  } catch {
    return el("code", { text: raw, title: "Not valid JSON (may be truncated)" });
  }
  return renderJson(parsed);
}

// ---- rendering ---------------------------------------------------------------------------------
function renderEvents(data) {
  const tbody = $("events");
  tbody.replaceChildren();
  if (!data.rows.length) {
    const td = el("td", { className: "text-center text-body-secondary py-4", text: "No events match these filters." });
    td.colSpan = 6;
    tbody.append(el("tr", {}, td));
  }
  for (const r of data.rows) {
    const user = el("td", {},
      el("div", { text: r.username ?? (r.user_id === null ? "—" : `user #${r.user_id}`) }),
      r.name ? el("div", { className: "small text-body-secondary", text: r.name }) : null);
    tbody.append(el("tr", {},
      // "YYYY-MM-DD HH:MM:SS[.ffffff]+HH:MM" in TZ: show it to the second
      el("td", {
        className: r.time_corrected ? "time-corrected" : "",
        text: (r.created_at || "").slice(0, 19),
        title: r.created_at + " · id " + r.id + (r.time_corrected
          ? `\nCorrected by -${data.api_v2_offset_hours} h: written by CAI's API v2, which stores local time, not UTC.` +
            ` Stored value: ${r.stored_at}`
          : ""),
      }),
      el("td", {}, el("span", { className: "badge text-bg-secondary fw-normal", text: r.event_name ?? "—" })),
      user,
      el("td", { text: r.ipaddr ?? "—" }),
      el("td", { className: "col-ua", text: r.user_agent ?? "—" }),
      el("td", { className: "col-desc" }, renderDescription(r.description))));
  }
  // the server counts only up to its cap (data.more: there are more), and pages no further
  const pages = Math.max(1, Math.ceil(data.total / data.size));
  const first = data.total ? (data.page - 1) * data.size + 1 : 0;
  const last = Math.min(data.total, data.page * data.size);
  const of = data.total.toLocaleString() + (data.more ? "+" : "");
  $("page-info").textContent =
    `${first.toLocaleString()}–${last.toLocaleString()} of ${of} · page ${data.page} of ${pages.toLocaleString()}${data.more ? "+" : ""}`;
  $("page-cap").textContent = data.more
    ? `Only the newest ${data.total.toLocaleString()} can be paged through: narrow the filters or the dates to see older ones.` : "";
  $("page-cap").hidden = !data.more;
  $("prev").disabled = data.page <= 1;
  $("next").disabled = data.page >= pages;
}

function barChart(canvasId, labels, values, horizontal) {
  if (typeof Chart === "undefined") return;
  const grid = "rgba(0,0,0,.08)";
  const cfg = {
    type: "bar",
    data: { labels, datasets: [{ label: "Events", data: values, backgroundColor: SERIES,
      borderRadius: 4, borderSkipped: "start", maxBarThickness: horizontal ? 16 : 28,
      categoryPercentage: 0.9, barPercentage: 0.9 }] },
    options: {
      indexAxis: horizontal ? "y" : "x",
      maintainAspectRatio: false,
      animation: false,
      plugins: { legend: { display: false }, tooltip: { displayColors: false } },
      scales: {
        x: horizontal ? { beginAtZero: true, ticks: { precision: 0 }, grid: { color: grid } } : { grid: { display: false } },
        y: horizontal ? { grid: { display: false }, ticks: { autoSkip: false } } : { beginAtZero: true, ticks: { precision: 0 }, grid: { color: grid } },
      },
    },
  };
  if (charts[canvasId]) charts[canvasId].destroy();
  charts[canvasId] = new Chart($(canvasId), cfg);
}

function renderSummary(s) {
  const t = s.timeline;
  const total = t.points.reduce((a, d) => a + d.count, 0);
  $("total-count").textContent = total.toLocaleString();
  $("total-count").title = "Events in range";
  $("timeline-title").textContent = { month: "Events per month", hour: "Events per hour" }[t.bucket] || "Events per day";
  const range = t.from ? `${t.from} → ${t.to}`.replaceAll("T", " ") : "no events";
  $("range-label").textContent = range;
  // days within one year read fine as MM-DD; across years keep the year
  const sameYear = t.from && t.from.slice(0, 4) === t.to.slice(0, 4);
  // hours: HH:00, with the date at the first point and at midnight
  const label = (p, i) => (t.bucket === "hour" ? (i === 0 || p.slice(11, 13) === "00" ? `${p.slice(5, 10)} ${p.slice(11)}` : p.slice(11))
    : t.bucket === "day" && sameYear ? p.slice(5) : p);
  barChart("chart-days", t.points.map((d, i) => label(d.period, i)), t.points.map((d) => d.count), false);
  barChart("chart-events", s.top_events.map((e) => e.event_name ?? "(none)"), s.top_events.map((e) => e.count), true);
  const tbody = $("top-users");
  tbody.replaceChildren();
  for (const u of s.top_users) {
    tbody.append(el("tr", {},
      el("td", { className: "ps-3", text: u.username ?? "(no user)" }),
      el("td", { className: "text-end pe-3 json-num", text: u.count.toLocaleString() })));
  }
  if (!s.top_users.length) {
    const td = el("td", { className: "text-center text-body-secondary", text: "No events" });
    td.colSpan = 2;
    tbody.append(el("tr", {}, td));
  }
}

// ---- wiring ------------------------------------------------------------------------------------
async function init() {
  await loadConfig(); // first: it says which filters this viewer has
  const p = new URLSearchParams(location.search);
  writeForm(p);
  state.page = Math.max(1, parseInt(p.get("page"), 10) || 1);
  const size = parseInt(p.get("size"), 10);
  if ([25, 50, 100, 200].includes(size)) state.size = size;
  $("size").value = String(state.size);

  $("filters").addEventListener("submit", (ev) => {
    ev.preventDefault(); $("f-users").open = false; state.page = 1; loadAll();
  });
  $("f-users-list").addEventListener("change", (ev) => {
    const box = ev.target;
    if (box.checked) picker.selected.add(box.value); else picker.selected.delete(box.value);
    renderUserPicker();
  });
  $("f-users-search").addEventListener("input", renderUserPicker);
  // Enter in the search box would submit the form: keep it in the picker
  $("f-users-search").addEventListener("keydown", (ev) => { if (ev.key === "Enter") ev.preventDefault(); });
  $("f-users-clear").addEventListener("click", () => { picker.selected.clear(); renderUserPicker(); });
  $("f-users").addEventListener("toggle", () => { if ($("f-users").open) $("f-users-search").focus(); });
  document.addEventListener("click", (ev) => { if (!$("f-users").contains(ev.target)) $("f-users").open = false; });
  document.addEventListener("keydown", (ev) => { if (ev.key === "Escape") $("f-users").open = false; });
  $("f-range").addEventListener("change", syncDates);
  // a date picked by hand means custom dates
  for (const id of ["f-from", "f-to"]) $(id).addEventListener("input", () => { $("f-range").value = ""; });
  $("reset").addEventListener("click", () => { writeForm(new URLSearchParams()); state.page = 1; loadAll(); });
  $("size").addEventListener("change", () => { state.size = parseInt($("size").value, 10); state.page = 1; syncUrl(); loadEvents(); });
  $("prev").addEventListener("click", () => { if (state.page > 1) { state.page--; syncUrl(); loadEvents(); } });
  $("next").addEventListener("click", () => { state.page++; syncUrl(); loadEvents(); });

  for (const id of ["tz-from", "tz-to", "tz-time"]) $(id).textContent = TZ;
  loadEventNames();
  if (pii) loadUsers();
  loadAll();
}

init();
