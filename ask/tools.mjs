// Ask GEMS data tools: read-only. Every number comes from the same published data as the dashboards (this repo's productivity and
// Business tab data, and the marketing audit), opened with the Ask GEMS service login's key, or live from the CRM with GET requests.
// Each tool filters to the asker's login first (scopeOf below), so a campus login never sees another campus. Physical form / bulk
// import leads are already out of every lead count in the dashboard data, and the live CRM tool leaves them out too.

const PROD = process.env.ASK_PROD_BASE || "https://gemseducationindia.github.io/gems-team-productivity/";   // overridable for local tests
const MKT = process.env.ASK_MKT_BASE || "https://gemseducationindia.github.io/gems-marketing-audit/";
const CRM = "https://gemseducation.m.frappe.cloud";
export const PROD_FILE = "d-c934c530fd324d2a.enc", MKT_FILE = "d-466ffbad73a01c42.enc";   // the service login's files (logins.json "service": "ask-gems")

export const SHORT = {
  "GEMS Millennium School - Gurugram": "GMS Gurugram", "GEMS Millennium School - Indirapuram": "GMS Indirapuram",
  "GEMS School of Excellence - Jodhpur": "GSE Jodhpur", "GEMS School of Excellence - Lucknow": "GSE Lucknow",
  "GEMS Millennium School - Varanasi": "GMS Varanasi", "GEMS Modern Academy - Kochi": "GMA Kochi",
  "GEMS Millennium School - Kochi": "GMS Kochi", "Little GEMS - Kochi": "Little GEMS Kochi",
  "GEMS Millennium School - Vikhroli": "GMS Vikhroli", "GEMS Millennium School - Kalyan": "GMS Kalyan",
  "GEMS Modern Academy - Coimbatore": "GMA Coimbatore", "GEMS Millennium School - Raipur": "GMS Raipur", "GR8 School - Kochi": "GR8 Kochi",
};
const short = (c) => SHORT[c] || c;
const b64 = (s) => Uint8Array.from(atob(s), (c) => c.charCodeAt(0));

// ---------- loading (once per run) ----------
const cache = new Map();
const once = (key, load) => cache.get(key) || cache.set(key, load()).get(key);
let pk;
const serviceKey = () => pk ||= crypto.subtle.importKey("pkcs8", b64(process.env.ASK_SERVICE_KEY), { name: "RSA-OAEP", hash: "SHA-256" }, false, ["decrypt"]);
export async function openBlob(b, key) {
  // the dashboards' file format: RSA-OAEP-wrapped AES key (256 bytes) + IV (12) + AES-GCM(gzip(JSON))
  const raw = await crypto.subtle.decrypt({ name: "RSA-OAEP" }, key, b.slice(0, 256));
  const k = await crypto.subtle.importKey("raw", raw, "AES-GCM", false, ["decrypt"]);
  const plain = await crypto.subtle.decrypt({ name: "AES-GCM", iv: b.slice(256, 268) }, k, b.slice(268));
  return JSON.parse(await new Response(new Blob([plain]).stream().pipeThrough(new DecompressionStream("gzip"))).text());
}
async function openFile(url) {
  const r = await fetch(url + "?t=" + Date.now(), { cache: "no-store" });
  if (!r.ok) throw new Error("couldn't load the dashboard data (" + r.status + ")");
  return openBlob(new Uint8Array(await r.arrayBuffer()), await serviceKey());
}
export const prod = () => once("prod", () => openFile(PROD + PROD_FILE));
export const mkt = () => once("mkt", () => openFile(MKT + MKT_FILE));

// ---------- scope of a login (its logins.json entry) ----------
export function scopeOf(entry) {
  const c = entry.campuses, all = c === "all";
  return {
    all, admin: !!entry.admin,
    campuses: Array.isArray(c) ? c : null,                 // null = all (when all) or none (central desk logins)
    central: all || c === "central",                       // the whole central desk
    person: c === "counsellor" ? entry.person : null,      // one central counsellor: own numbers only
    school: all || Array.isArray(c),
    biz: all || (Array.isArray(c) && !!entry.business),    // Business tab and marketing numbers
  };
}
const campusOk = (S, name) => S.all || (S.campuses || []).includes(name);
export function describeScope(S) {
  if (S.all) return "all campuses and the central desk";
  if (S.person) return "only their own central desk calls and visits (a central counsellor login)";
  if (S.central) return "the central desk only (no campus business or marketing numbers)";
  return (S.campuses || []).map(short).join(", ") + (S.biz ? "" : " (calling and visits only, no business or marketing numbers)");
}

// ---------- helpers ----------
const inRange = (d, a, b) => !!d && d >= a && d <= b;
const pct = (n, d) => (d ? Math.round((1000 * n) / d) / 10 : null);
const r0 = (x) => Math.round(x);
function matchCampus(names, q) {
  if (!q) return null;
  const k = String(q).toLowerCase();
  return names.filter((n) => n.toLowerCase().includes(k) || short(n).toLowerCase().includes(k));
}
function weekOf(d) {   // the Monday of d's week
  const t = new Date(d + "T00:00:00Z"); t.setUTCDate(t.getUTCDate() - ((t.getUTCDay() + 6) % 7));
  return t.toISOString().slice(0, 10);
}
const bucket = (by, d) => (!d ? null : by === "day" ? d : by === "week" ? "week of " + weekOf(d) : by === "month" ? d.slice(0, 7) : null);
function table(map, key) {
  return [...map.entries()].sort((a, b) => String(a[0]).localeCompare(String(b[0]))).map(([k, v]) => ({ [key]: k, ...v }));
}
function check(from, to) {
  if (!/^\d{4}-\d{2}-\d{2}$/.test(from || "") || !/^\d{4}-\d{2}-\d{2}$/.test(to || "")) throw new Error("from and to must be YYYY-MM-DD dates");
  if (from > to) throw new Error("from is after to");
}

// ---------- calling (productivity data) ----------
export async function calling(S, { from, to, group_by = "campus", campus, team = "both" }) {
  check(from, to);
  const D = await prod();
  const want = matchCampus(D.campuses, campus);
  const label = (p) => (p.t === "c" ? "Central desk" : short(D.campuses[p.c]));
  const ok = (p) => {
    if (S.person) return p.t === "c" && p.u === S.person;
    if (p.t === "c") return S.central && team !== "school" && !want;
    return S.school && team !== "central" && campusOk(S, D.campuses[p.c]) && (!want || want.includes(D.campuses[p.c]));
  };
  const agg = new Map();
  for (const [d, pi, dials, conn, talk, nums, inc] of D.days) {
    const p = D.people[pi];
    if (!inRange(d, from, to) || !p || !ok(p)) continue;
    const key = group_by === "person" ? `${p.n} (${label(p)})` : group_by === "team" ? (p.t === "c" ? "Central desk" : "School teams")
      : group_by === "campus" ? label(p) : bucket(group_by, d) || "total";
    const a = agg.get(key) || { dials: 0, connects: 0, talk_sec: 0, incoming: 0, nums: new Set() };
    a.dials += dials; a.connects += conn; a.talk_sec += talk; a.incoming += inc; nums.forEach((n) => a.nums.add(n));
    agg.set(key, a);
  }
  const rows = table(agg, group_by).map(({ nums, talk_sec, ...a }) => ({ ...a, outgoing: a.dials - a.incoming,
    connect_rate_pct: pct(a.connects, a.dials), talk_minutes: r0(talk_sec / 60), unique_numbers: nums.size }));
  return { data_as_of: D.generated + " IST", from, to, grouped_by: group_by, rows,
    notes: "Exotel calls only. Dials = all calls, incoming + outgoing. Connect = status Completed with duration > 0. Connect rate = connects / dials. A school counsellor's calls sit under their campus (the campus of the lead dialled when they cover several). Campuses with no calls in the range have no row." };
}

// ---------- visits (productivity lead books) ----------
export async function visits(S, { from, to, group_by = "campus", campus }) {
  check(from, to);
  const D = await prod();
  if (!S.school && !S.central) throw new Error("this login can't see visits");
  const want = matchCampus(D.campuses, campus);
  const agg = new Map();
  const add = (key, sched, done) => {
    const a = agg.get(key) || { visits_booked: 0, walk_ins: 0 };
    if (inRange(sched, from, to)) a.visits_booked++;
    if (inRange(done, from, to)) a.walk_ins++;
    agg.set(key, a);
  };
  if (S.school) {
    for (const [sched, done, ps] of D.svis) {   // every campus lead once, under its campus
      const c = D.campuses[D.people[ps[0]].c];
      if (!campusOk(S, c) || (want && !want.includes(c))) continue;
      if (!inRange(sched, from, to) && !inRange(done, from, to)) continue;
      add(group_by === "campus" ? short(c) : bucket(group_by, inRange(done, from, to) ? done : sched) || "total", sched, done);
    }
  } else {
    for (const [sched, done, ps] of D.cvis) {   // central desk logins: visits on the desk's own leads
      const names = ps.map((i) => D.people[i]).filter((p) => !S.person || p.u === S.person);
      if (!names.length || (!inRange(sched, from, to) && !inRange(done, from, to))) continue;
      add(group_by === "person" ? names.map((p) => p.n).join(" + ") : bucket(group_by, inRange(done, from, to) ? done : sched) || "Central desk", sched, done);
    }
  }
  return { data_as_of: D.generated + " IST", from, to, grouped_by: group_by, rows: table(agg, group_by),
    notes: "Each lead counted once. Visit booked is dated by the first visit entry; walk-in = visit done, dated by visit done on. Same numbers as the dashboards' Visits sched. / Visits done and the Business tab's Walk-Ins." };
}

// ---------- business (Business tab) ----------
export async function business(S, { from, to, group_by = "campus", campus, grade }) {
  check(from, to);
  if (!S.biz) throw new Error("this login has no Business tab");
  const B = (await prod()).biz;
  const want = matchCampus(B.campuses, campus);
  const okC = (ci) => campusOk(S, B.campuses[ci]) && (!want || want.includes(B.campuses[ci]));
  const okG = (gi) => !grade || B.grades[gi].toLowerCase().includes(String(grade).toLowerCase());
  const keyOf = (ci, gi, d) => group_by === "campus" ? short(B.campuses[ci]) : group_by === "grade" ? B.grades[gi]
    : group_by === "campus_grade" ? short(B.campuses[ci]) + " · " + B.grades[gi] : bucket(group_by, d) || "total";
  const agg = new Map();
  const A = (k) => agg.get(k) || agg.set(k, { leads: 0, visits_booked: 0, walk_ins: 0, warm: 0, hot: 0, applications: 0, new_admissions: 0,
    normal: 0, rte: 0, revenue: 0, discount: 0, billing: 0 }).get(k);
  for (const [ci, gi, ld, vb, vd, pipe] of B.leads) {
    if (!okC(ci) || !okG(gi)) continue;
    if (inRange(ld, from, to)) { const a = A(keyOf(ci, gi, ld)); a.leads++; if (pipe === "H") a.hot++; if (pipe === "W") a.warm++; }
    if (inRange(vb, from, to)) A(keyOf(ci, gi, vb)).visits_booked++;
    if (inRange(vd, from, to)) A(keyOf(ci, gi, vd)).walk_ins++;
  }
  for (const [ci, gi, d] of B.wait) if (okC(ci) && okG(gi) && inRange(d, from, to)) A(keyOf(ci, gi, d)).applications++;
  for (const [ci, gi, type, d, fees] of B.deals) {
    if (!okC(ci) || !okG(gi) || !inRange(d, from, to)) continue;
    const a = A(keyOf(ci, gi, d)); a.new_admissions++; if (type === "RTE") a.rte++; else a.normal++;
    for (const [p, x] of fees) { a.revenue += p; a.discount += x; a.billing += p - x; }
  }
  return { data_as_of: (await prod()).generated + " IST", from, to, grouped_by: group_by,
    rows: table(agg, group_by).map((a) => ({ ...a, revenue: r0(a.revenue), discount: r0(a.discount), billing: r0(a.billing) })),
    notes: "Business tab rules. Leads by enquiry date (no duplicates, tests or Physical form / bulk imports). Walk-ins = visits done, by visit done date. Hot / Warm = leads from the range still in the pipeline. Applications = submitted and not yet admitted, by submission date. New admissions = Blocking Fee Paid or Enrolled, by blocking fee date. Revenue = published fees, billing = revenue - discount, in rupees." };
}

export async function targets(S, { campus }) {
  if (!S.biz) throw new Error("this login has no Business tab");
  const B = (await prod()).biz;
  const want = matchCampus(B.campuses, campus);
  const ok = (ci) => campusOk(S, B.campuses[ci]) && (!want || want.includes(B.campuses[ci]));
  const cap = new Map();
  for (const [ci, , c, cf] of B.cap) if (ok(ci)) {
    const a = cap.get(short(B.campuses[ci])) || { capacity: 0, current_strength: 0 }; a.capacity += c; a.current_strength += cf; cap.set(short(B.campuses[ci]), a);
  }
  return { targets_2027_28: B.tgt.filter(([ci]) => ok(ci)).map(([ci, n]) => ({ campus: short(B.campuses[ci]), target_admissions: n })),
    monthly_phasing_pct: Object.fromEntries(B.phase), capacity_and_current_strength: table(cap, "campus") };
}

// ---------- marketing funnel (marketing audit) ----------
export async function marketing(S, { from, to, group_by = "channel", campus, channel }) {
  check(from, to);
  if (!S.biz) throw new Error("this login has no marketing numbers");
  const M = await mkt();
  const want = matchCampus(M.campuses, campus);
  const okC = (ci) => campusOk(S, M.campuses[ci]) && (!want || want.includes(M.campuses[ci]));
  const okCh = (ch) => !channel || M.channels[ch].toLowerCase() === String(channel).toLowerCase();
  const keyOf = (ci, ch, camp, d) => group_by === "campus" ? short(M.campuses[ci]) : group_by === "channel" ? M.channels[ch]
    : group_by === "campus_channel" ? short(M.campuses[ci]) + " · " + M.channels[ch]
    : group_by === "campaign" ? short(M.campuses[ci]) + " · " + M.channels[ch] + " · " + (M.labels[camp] ?? "?") : bucket(group_by, d) || "total";
  const agg = new Map();
  const A = (k) => agg.get(k) || agg.set(k, { spend: 0, impressions: 0, clicks: 0, crm_leads: 0, contacted: 0, visits_done: 0, junk_lost: 0,
    applications: 0, enrolments: 0, billing: 0 }).get(k);
  for (const [d, ci, ch, sp, im, cl, , , camp] of M.spend) if (okC(ci) && okCh(ch) && inRange(d, from, to)) {
    const a = A(keyOf(ci, ch, camp, d)); a.spend += sp; a.impressions += im; a.clicks += cl;
  }
  // leads: [created on, campus, channel, contacted, dials, connects, visit scheduled, visit done, junk/lost, reason, source, campaign, ad, grade, ...]
  for (const l of M.leads) if (okC(l[1]) && okCh(l[2]) && inRange(l[0], from, to)) {
    const a = A(keyOf(l[1], l[2], l[11], l[0])); a.crm_leads++; a.contacted += l[3] ? 1 : 0; a.visits_done += l[7] ? 1 : 0; a.junk_lost += l[8] ? 1 : 0;
  }
  // students: [campus, channel, application date, enrolment date, source, campaign, ad]
  for (const [ci, ch, app, enr, , camp] of M.students) if (okC(ci) && okCh(ch)) {
    if (inRange(app, from, to)) A(keyOf(ci, ch, camp, app)).applications++;
    if (inRange(enr, from, to)) A(keyOf(ci, ch, camp, enr)).enrolments++;
  }
  for (const [d, ci, ch, amt, , camp] of M.billing || []) if (okC(ci) && okCh(ch) && inRange(d, from, to)) A(keyOf(ci, ch, camp, d)).billing += amt;
  const rows = table(agg, group_by).map((a) => ({ ...a, spend: r0(a.spend), billing: r0(a.billing),
    cost_per_lead: a.crm_leads && a.spend ? r0(a.spend / a.crm_leads) : null,
    cost_per_enrolment: a.enrolments && a.spend ? r0(a.spend / a.enrolments) : null,
    roi_pct: a.spend ? r0((100 * a.billing) / a.spend) : null }));
  return { data_as_of: M.taken, spend_sheets_up_to: M.spend_upto, from, to, grouped_by: group_by, rows,
    notes: "Marketing audit rules. Spend in rupees: Meta from Meta's ad accounts, Google from the agencies' sheets. CRM leads, contacted, visits done and junk/lost count the leads CREATED in the range (duplicates and Physical form / bulk imports left out). Applications and enrolments count what was PAID in the range (enrolment = admission fee paid, or tuition where it was waived). Cost per enrolment (CAC) = spend / enrolments. Website and Others carry no ad spend. Billing = students whose blocking fee was paid in the range. Channels: Meta, Google, Website, Others." };
}

// ---------- live CRM (GET only: nothing here can change the CRM) ----------
async function crmGet(doctype, fields, filters) {
  const out = [];
  for (let start = 0; start < 20000; start += 2000) {
    const q = new URLSearchParams({ fields: JSON.stringify(fields), filters: JSON.stringify(filters), limit_start: String(start), limit_page_length: "2000" });
    const r = await fetch(`${CRM}/api/resource/${encodeURIComponent(doctype)}?${q}`, { headers: { Authorization: "token " + process.env.CRM_TOKEN.replace(/^token /, "") } });
    if (!r.ok) throw new Error("CRM " + r.status);
    const page = (await r.json()).data;
    out.push(...page);
    if (page.length < 2000) break;
  }
  return out;
}
export async function crmLive(S, { what, from, to, group_by = "campus", campus }) {
  check(from, to);
  if ((Date.parse(to) - Date.parse(from)) / 864e5 > 92) throw new Error("live look-ups cover at most 92 days; use the dashboard tools for longer ranges");
  if (!S.school) throw new Error("this login has no campus access for live CRM look-ups");
  const day = (s) => (s ? String(s).slice(0, 10) : null), end = to + " 23:59:59";
  let recs;
  if (what === "new_leads") {
    const ls = await crmGet("CRM Lead", ["territory", "source", "status", "creation", "lead_name", "_user_tags", "is_duplicate"], [["creation", ">=", from], ["creation", "<=", end]]);
    recs = ls.filter((l) => !l.is_duplicate && l.source !== "Physical form" && !/bulk import/i.test(l._user_tags || "") && !/test/i.test(l.lead_name || ""))
      .map((l) => ({ campus: l.territory, day: day(l.creation), source: l.source || "Not set", status: l.status }));
  } else if (what === "visits_done") {   // walk-ins: the lead's visit done on date, the dashboards' rule
    const ls = await crmGet("CRM Lead", ["territory", "source", "status", "visit_done_on", "lead_name", "is_duplicate"], [["visit_done_on", ">=", from], ["visit_done_on", "<=", end]]);
    recs = ls.filter((l) => !l.is_duplicate && !/test/i.test(l.lead_name || "")).map((l) => ({ campus: l.territory, day: day(l.visit_done_on), source: l.source || "Not set", status: l.status }));
  } else if (what === "visits_scheduled") {   // visits booked FOR these days (the visit date), from the visit entries
    const vs = await crmGet("GEMS Visit", ["campus", "status", "scheduled_on"], [["scheduled_on", ">=", from], ["scheduled_on", "<=", end]]);
    recs = vs.map((v) => ({ campus: v.campus, day: day(v.scheduled_on), status: v.status }));
  } else if (what === "applications_started") {
    const ds = await crmGet("CRM Deal", ["territory", "status", "creation", "is_duplicate", "student_name", "lead_name"], [["creation", ">=", from], ["creation", "<=", end]]);
    recs = ds.filter((d) => !d.is_duplicate && !/test/i.test(`${d.student_name || ""} ${d.lead_name || ""}`)).map((d) => ({ campus: d.territory, day: day(d.creation), status: d.status }));
  } else throw new Error("what must be new_leads, visits_done, visits_scheduled or applications_started");
  const want = campus ? String(campus).toLowerCase() : null;
  const agg = new Map();
  for (const r of recs) {
    if (!r.campus || !campusOk(S, r.campus)) continue;
    if (want && !r.campus.toLowerCase().includes(want) && !short(r.campus).toLowerCase().includes(want)) continue;
    const k = group_by === "campus" ? short(r.campus) : group_by === "source" ? r.source || "—" : group_by === "status" ? r.status || "—" : bucket(group_by, r.day) || "total";
    agg.set(k, (agg.get(k) || 0) + 1);
  }
  return { live: true, fetched_at_utc: new Date().toISOString(), what, from, to, grouped_by: group_by,
    rows: [...agg.entries()].sort().map(([k, n]) => ({ [group_by]: k, count: n })),
    notes: "Straight from the CRM this minute. New leads leave out duplicates, tests and Physical form / bulk imports. Visits done = leads whose visit done date is in the range (the dashboards' walk-ins rule). Visits scheduled = visit entries whose visit DATE is in the range (a lead can have more than one)." };
}

// ---------- campus fact files: fees 2027-28, transport, facilities (public counsellor material, so every login may ask) ----------
// Source: gems-counsellor-training campus-fact-files/campuses.js, kept in line with "GEMS Fee Structure 2027-28.xlsx".
const FACTS = process.env.ASK_FACTS_URL || "https://gemseducationindia.github.io/gems-counsellor-training/campus-fact-files/campuses.js";
const facts = () => once("facts", async () => {
  const r = await fetch(FACTS + "?t=" + Date.now(), { cache: "no-store" });
  if (!r.ok) throw new Error("campus fact files unavailable (" + r.status + ")");
  const t = await r.text(), a = t.indexOf("["), b = t.lastIndexOf("]");
  return JSON.parse(t.slice(a, b + 1));
});
const norm = (s) => String(s || "").toLowerCase().replace(/junior/g, "jr").replace(/senior/g, "sr").replace(/[^a-z0-9]/g, "");
function findCampus(C, q) {   // every campus that matches, e.g. "Kochi" gives GMS Kochi and GMA Kochi
  const n = norm(q).replace(/^(gms|gma|gse|gems|littlegems)/, "");
  const hits = C.filter((c) => [c.slug, c.short, c.city].some((x) => norm(x).includes(n) || n.includes(norm(x).replace(/^(gms|gma|gse)/, ""))));
  const exact = hits.filter((c) => norm(c.short) === norm(q) || norm(c.slug) === norm(q));
  if (exact.length) return exact;
  if (!hits.length) throw new Error(`no campus matches "${q}". Campuses: ${C.map((c) => c.short).join(", ")}`);
  return hits;
}
const BOARDS = ["cambridge", "igcse", "icse", "cbse", "ib"];
function gradeRows(rows, grade) {
  const q = norm(grade), num = (String(grade).match(/\d+/) || [])[0], board = BOARDS.find((x) => q.includes(x));
  let out = num ? rows.filter((r) => (String(r.grade).match(/\d+/) || [])[0] === num)
    : rows.filter((r) => { const x = norm(r.grade), y = BOARDS.reduce((s, b) => s.replace(b, ""), q).replace(/grade/, ""); return x.includes(y) || y.includes(x); });
  if (board && out.some((r) => norm(r.grade).includes(board))) out = out.filter((r) => norm(r.grade).includes(board));
  return out;
}
const feeRow = (c, r) => ({ grade: r.grade, tuition: r.tuition, annual_term_fee: r.annual ?? null, total_per_year: r.tuition != null ? r.tuition + (r.annual || 0) : null,
  class_size_max: r.max, ratio: r.ratio, timings: r.timings,
  extras: Object.fromEntries(Object.entries(r.ex || {}).filter(([, v]) => v && v.cell && v.cell !== "–").map(([k, v]) => [k, v.cell])) });

export async function campusInfo(S, { campus, topic = "fees", grade, area }) {
  const C = await facts();
  const list = campus ? findCampus(C, campus) : C;
  const out = list.map((c) => {
    const base = { campus: c.short, school: c.name, city: c.city, board: c.board, grades_offered: c.grades, fact_file_updated: c.updated };
    if (topic === "fees") {
      let rows = c.feeRows || [];
      if (grade) rows = gradeRows(rows, grade);
      return { ...base, academic_year: "2027-28", registration_fee_one_time: c.applicationFee, admission_fee_one_time: c.admissionFee,
        other_costs: (c.extraFees || []).filter((x) => x.cell).map((x) => `${x.key}: ${x.cell}`), fees_by_grade: rows.map((r) => feeRow(c, r)),
        notes: c.keyNotes, ...(grade && !rows.length ? { note: `no fee row for "${grade}"; grades listed: ${(c.feeRows || []).map((r) => r.grade).join(", ")}` } : {}) };
    }
    if (topic === "transport") {
      let rows = (c.routes && c.routes.rows) || [];
      if (area) { const a = norm(area); rows = rows.filter((r) => norm(r.area + " " + r.landmark).includes(a)); }
      return { ...base, transport_fee_per_year_by_distance: c.transport, bus: c.bus, routes_total: c.routes && (c.routes.routes || c.routes.rows.length),
        route_rows: rows.slice(0, 15).map((r) => ({ route: r.route, areas: r.area, landmarks: r.landmark, pickup: r.pick, drop: r.drop, ride: r.ride, distance: r.dist, fee: r.fee })),
        ...(rows.length > 15 ? { more_routes: rows.length - 15 } : {}) };
    }
    if (topic === "facilities") return { ...base, facilities: c.facilities, technology: c.technology, tie_ups: c.tieups, curriculum: c.curriculum, notes: c.keyNotes };
    return { ...base, registration_fee: c.applicationFee, admission_fee: c.admissionFee, notes: c.keyNotes };
  });
  return { source: "Campus fact files (fees are the 2027-28 fee structure)", campuses: out };
}
