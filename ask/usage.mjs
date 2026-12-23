// Reports Hub usage log: who signs in to the hub, which report tiles they open and when, and Pulse questions asked.
// The hub batches a login's events, seals them to the Ask GEMS service key (as it does Pulse questions) and dispatches
// .github/workflows/hub-usage.yml with them, so this public run log never shows what anyone did.
// Stored on the ask-answers branch as one file per month, usage/<YYYY-MM>.json (IST), in the {w, c} form of a login's "meta":
// the AES key is RSA-wrapped to every admin in logins.json (and to the service key, "svc", so this job can append to it).
// Admins read it on the Reports Hub (Admin → Usage). Event: {at: ISO time, u: login id, e: "in"|"visit"|"open"|"ask"|"active"|"out", r?: report, ip?: public IP, loc?: rough place "City, State · provider" (from 21 Dec 2026),
// d?: device "Computer · Chrome", to?: ISO end time of an "active" stretch (both from 23 Dec 2026)}. Stretches less than 20 minutes apart are joined into one row.
import { readFileSync } from "node:fs";
import { dirname, join } from "node:path";
import { fileURLToPath } from "node:url";

const HERE = dirname(fileURLToPath(import.meta.url));
const OAEP = { name: "RSA-OAEP", hash: "SHA-256" };
const b64 = (s) => Uint8Array.from(Buffer.from(s, "base64"));
const toB64 = (b) => Buffer.from(b).toString("base64");
const KINDS = new Set(["in", "visit", "open", "ask", "active", "out"]);
const IPRE = /^(?:\d{1,3}(?:\.\d{1,3}){3}|[0-9a-f:.]{2,45})$/i;   // public IPv4 or IPv6 the hub saw for the event

async function serviceKeys(pkcs8B64) {
  const pk = await crypto.subtle.importKey("pkcs8", b64(pkcs8B64), OAEP, true, ["decrypt"]);
  const { n, e } = await crypto.subtle.exportKey("jwk", pk);
  const pub = await crypto.subtle.importKey("jwk", { kty: "RSA", n, e, alg: "RSA-OAEP-256", ext: true }, OAEP, false, ["encrypt"]);
  return { pk, pub };
}
async function openSealed(pk, sealedB64) {   // hub sealQ form: RSA(256) + IV(12) + AES-GCM
  const b = b64(sealedB64);
  const k = await crypto.subtle.importKey("raw", await crypto.subtle.decrypt({ name: "RSA-OAEP" }, pk, b.slice(0, 256)), "AES-GCM", false, ["decrypt"]);
  return JSON.parse(new TextDecoder().decode(await crypto.subtle.decrypt({ name: "AES-GCM", iv: b.slice(256, 268) }, k, b.slice(268))));
}
async function openMonth(pk, f) {
  const k = await crypto.subtle.importKey("raw", await crypto.subtle.decrypt({ name: "RSA-OAEP" }, pk, b64(f.w.svc)), "AES-GCM", false, ["decrypt"]);
  const c = b64(f.c);
  return JSON.parse(new TextDecoder().decode(await crypto.subtle.decrypt({ name: "AES-GCM", iv: c.slice(0, 12) }, k, c.slice(12))));
}
async function sealMonth(L, svcPub, obj) {
  const k = crypto.getRandomValues(new Uint8Array(32)), iv = crypto.getRandomValues(new Uint8Array(12));
  const w = { svc: toB64(await crypto.subtle.encrypt({ name: "RSA-OAEP" }, svcPub, k)) };
  for (const [u, e] of Object.entries(L)) if (e.admin && e.pub) {
    const pub = await crypto.subtle.importKey("spki", b64(e.pub), OAEP, false, ["encrypt"]);
    w[u] = toB64(await crypto.subtle.encrypt({ name: "RSA-OAEP" }, pub, k));
  }
  const key = await crypto.subtle.importKey("raw", k, "AES-GCM", false, ["encrypt"]);
  const ct = new Uint8Array(await crypto.subtle.encrypt({ name: "AES-GCM", iv }, key, new TextEncoder().encode(JSON.stringify(obj))));
  const c = new Uint8Array(12 + ct.length); c.set(iv); c.set(ct, 12);
  return { w, c: toB64(c) };
}

// keep only well-formed events from the last 2 days (a batch left in a browser overnight still counts), at most 200
export function clean(u, events, now = Date.now()) {
  return (Array.isArray(events) ? events : []).slice(0, 200).map((x) => {
    const t = Date.parse(x && x.at);
    if (!x || !KINDS.has(x.e) || !(t > now - 2 * 864e5 && t < now + 5 * 60e3)) return null;
    const ip = typeof x.ip === "string" && IPRE.test(x.ip.trim()) ? x.ip.trim().toLowerCase() : null;
    const to = x.e === "active" ? Date.parse(x.to) : null, d = typeof x.d === "string" ? x.d.replace(/[\u0000-\u001f<>]/g, "").trim().slice(0, 40) : "";
    if (x.e === "active" && !(to >= t && to < now + 5 * 60e3 && to - t < 864e5)) return null;
    return { at: new Date(t).toISOString(), u, e: x.e, ...(to ? { to: new Date(to).toISOString() } : {}), ...(d ? { d } : {}), ...(x.r ? { r: String(x.r).slice(0, 60) } : {}), ...(ip ? { ip } : {}), ...(ip && typeof x.loc === "string" && x.loc.trim() ? { loc: x.loc.replace(/[\u0000-\u001f<>]/g, "").trim().slice(0, 80) } : {}) };
  }).filter(Boolean);
}
// add events to the month's rows; an active stretch that carries on from this login's last one (same IP, under 20 minutes apart) extends it
export function merge(rows, evs) {
  for (const ev of evs) {
    if (ev.e !== "active") { if (!rows.some((r) => r.u === ev.u && r.at === ev.at && r.e === ev.e)) rows.push(ev); continue; }   // a page that closed while sending sends again next time
    const last = rows.findLast((r) => r.u === ev.u && r.e === "active");
    if (last && ev.at >= last.at && Date.parse(ev.at) - Date.parse(last.to) < 20 * 60e3 && (last.ip === ev.ip || ev.at < last.to)) { if (ev.to > last.to) last.to = ev.to; }
    else rows.push(ev);
  }
  return rows;
}
const monthOf = (iso) => new Date(Date.parse(iso) + 330 * 60e3).toISOString().slice(0, 7);

export async function append(u, events, { repo = process.env.GITHUB_REPOSITORY, token = process.env.GITHUB_TOKEN, svcKey = process.env.ASK_SERVICE_KEY } = {}) {
  const L = JSON.parse(readFileSync(join(HERE, "..", "logins.json"), "utf8"));
  const { pk, pub } = await serviceKeys(svcKey);
  const api = (method, p, body) => fetch(`https://api.github.com/repos/${repo}/${p}`, { method, body: body && JSON.stringify(body),
    headers: { Authorization: "Bearer " + token, Accept: "application/vnd.github+json", "User-Agent": "gems-hub-usage" } });
  if ((await api("GET", "git/ref/heads/ask-answers")).status === 404) {
    const main = await (await api("GET", "git/ref/heads/main")).json();
    await api("POST", "git/refs", { ref: "refs/heads/ask-answers", sha: main.object.sha });
  }
  const byMonth = {};
  for (const ev of events) (byMonth[monthOf(ev.at)] ||= []).push(ev);
  for (const [m, evs] of Object.entries(byMonth)) {
    const path = `usage/${m}.json`;
    for (let i = 0; ; i++) {   // several runs can save at once: a lost race on the file starts again from the new version
      const g = await api("GET", `contents/${path}?ref=ask-answers`);
      let sha, rows = [];
      if (g.ok) { const f = await g.json(); sha = f.sha; rows = (await openMonth(pk, JSON.parse(Buffer.from(f.content, "base64").toString()))).rows || []; }
      else if (g.status !== 404) throw new Error("read " + path + ": " + g.status);
      merge(rows, evs);
      if (process.env.ASK_DRY) return console.log(path, rows.length, "rows");
      const sealed = await sealMonth(L, pub, { rows });
      const r = await api("PUT", "contents/" + path, { message: "Reports Hub usage", branch: "ask-answers", sha,
        content: toB64(new TextEncoder().encode(JSON.stringify(sealed))) });
      if (r.ok) break;
      if (i >= 9) throw new Error("couldn't save " + path + ": " + r.status);
      await new Promise((res) => setTimeout(res, 800 * (i + 1) + Math.random() * 800));
    }
  }
}

// run by .github/workflows/hub-usage.yml: ASK_U (login id) + ASK_E (events sealed to the service key)
if (process.argv[1] && process.argv[1].endsWith("usage.mjs")) {
  const { ASK_U: u, ASK_E: sealed } = process.env;
  if (!/^[a-f0-9]{32}$/.test(u || "")) throw new Error("bad login");
  const L = JSON.parse(readFileSync(join(HERE, "..", "logins.json"), "utf8"));
  if (!L[u] || L[u].service) throw new Error("unknown login");
  const { pk } = await serviceKeys(process.env.ASK_SERVICE_KEY);
  const evs = clean(u, (await openSealed(pk, sealed)).ev);
  if (evs.length) await append(u, evs);
  console.log("logged", evs.length);
}
