// GEMS Pulse learning: after the full AI answers a question that the Reports Hub could not answer instantly, Claude rewrites it
// into a form the hub's instant engine (gems-report-hub pulse.js) understands. The rewrite is checked against that engine and the
// real dashboard data before it is kept. Kept rewrites go in learned.enc on the ask-answers branch, sealed to every login (and the
// service key), so the next time anyone asks the same question it is answered instantly in their browser. Questions no rewrite can
// express (e.g. "why…") are remembered too, so they are not tried again. Nothing readable reaches the public run log.
import { spawn } from "node:child_process";
import { mkdtempSync, readFileSync } from "node:fs";
import { tmpdir } from "node:os";
import { dirname, join } from "node:path";
import { fileURLToPath } from "node:url";
import vm from "node:vm";
import { mkt, prod } from "./tools.mjs";

const HERE = dirname(fileURLToPath(import.meta.url));
const OAEP = { name: "RSA-OAEP", hash: "SHA-256" };
const b64 = (s) => Uint8Array.from(Buffer.from(s, "base64"));
const toB64 = (b) => Buffer.from(b).toString("base64");
const HUB = process.env.PULSE_JS || "https://gemseducationindia.github.io/gems-report-hub/pulse.js";
const FACTS = "https://gemseducationindia.github.io/gems-counsellor-training/campus-fact-files/campuses.js";
export const norm = (q) => String(q || "").toLowerCase().replace(/[’']/g, "").replace(/[^a-z0-9₹%]+/g, " ").trim();

async function engine() {
  const ctx = {}; ctx.globalThis = ctx; vm.createContext(ctx);
  vm.runInContext(await (await fetch(HUB + "?t=" + Date.now())).text(), ctx);
  return ctx.Pulse;
}

// ---------- learned.enc: {w: {login id or "service": RSA(k)}, c: AES-GCM(JSON)} ----------
const logins = () => JSON.parse(readFileSync(join(HERE, "..", "logins.json"), "utf8"));
async function seal(obj) {
  const k = crypto.getRandomValues(new Uint8Array(32)), iv = crypto.getRandomValues(new Uint8Array(12)), w = {};
  for (const [u, e] of Object.entries(logins())) if (e.pub) {
    const pub = await crypto.subtle.importKey("spki", b64(e.pub), OAEP, false, ["encrypt"]);
    w[e.service ? "service" : u] = toB64(await crypto.subtle.encrypt({ name: "RSA-OAEP" }, pub, k));
  }
  const key = await crypto.subtle.importKey("raw", k, "AES-GCM", false, ["encrypt"]);
  const ct = new Uint8Array(await crypto.subtle.encrypt({ name: "AES-GCM", iv }, key, new TextEncoder().encode(JSON.stringify(obj))));
  const c = new Uint8Array(12 + ct.length); c.set(iv); c.set(ct, 12);
  return { w, c: toB64(c) };
}
async function open(s) {
  const pk = await crypto.subtle.importKey("pkcs8", b64(process.env.ASK_SERVICE_KEY), OAEP, false, ["decrypt"]);
  const k = await crypto.subtle.importKey("raw", await crypto.subtle.decrypt({ name: "RSA-OAEP" }, pk, b64(s.w.service)), "AES-GCM", false, ["decrypt"]);
  const c = b64(s.c);
  return JSON.parse(new TextDecoder().decode(await crypto.subtle.decrypt({ name: "AES-GCM", iv: c.slice(0, 12) }, k, c.slice(12))));
}
const api = (method, p, body) => fetch(`https://api.github.com/repos/${process.env.GITHUB_REPOSITORY}/${p}`, { method, body: body && JSON.stringify(body),
  headers: { Authorization: "Bearer " + process.env.GITHUB_TOKEN, Accept: "application/vnd.github+json", "User-Agent": "gems-pulse" } });
async function load() {
  const r = await api("GET", `contents/learned.enc?ref=ask-answers&t=${Date.now()}`);
  if (r.status === 404) return { data: { map: {}, miss: {} }, sha: null };
  const j = await r.json();
  return { data: await open(JSON.parse(Buffer.from(j.content, "base64").toString())), sha: j.sha };
}

// ---------- the rewrite ----------
const SYSTEM = `You turn a school admissions question into ONE short question that a simple keyword-based answering engine understands,
or say it can't be done. Reply with JSON only: {"rewrite": "..."} or {"rewrite": null}.

The engine understands questions made of these parts (use these exact words):
- Measures: dials, connects, connect rate, talk time, unique numbers, incoming, outgoing (Exotel calling); walk-ins, visits booked;
  leads, hot leads, warm leads, applications, new admissions, revenue, billing, discount; target (admissions vs target);
  spend, impressions, clicks, cost per lead, cost per enrolment, roi, enrolments (marketing, with "channel" or "meta"/"google"/"website");
  untouched leads (right now); fees / bus fees / facilities for a campus (and a grade like "grade 5" or "nursery").
- Periods: today, yesterday, this week, last week, this month, last month, last 7 days (any number of days/weeks), a month name
  like "november", a date like "3 dec", or "since launch". Keep the person's period as relative words: NEVER turn it into dates.
- Breakdowns: by campus, by channel, by grade, by counsellor, by team, daily, weekly, monthly.
- Rankings: "which campus has the highest/lowest <measure>", "who made the most calls".
- Campus names: GMS Gurugram, GMS Indirapuram, GMS Vikhroli, GMS Kalyan, GMS Varanasi, GMS Kochi, GMA Kochi, GMA Coimbatore,
  GSE Jodhpur, GSE Lucknow, GMS Raipur, Little GEMS Kochi.
Examples: "how did gurgaon do on footfall last wk" -> "walk-ins at GMS Gurugram last week";
"which school is converting best" -> "which campus has the highest new admissions since launch";
"what's our CAC on fb" -> "cost per enrolment from meta since launch"; "why are calls low in kalyan" -> null (a "why" needs analysis);
"list the parents who visited today" -> null (names are not available).
Return null if the rewrite would change what was asked, needs several measures from different sources, or needs judgement.`;

function claude(q) {
  const dir = mkdtempSync(join(tmpdir(), "learn-"));
  const args = ["-p", "--output-format", "json", "--system-prompt", SYSTEM, "--tools", "", "--disable-slash-commands", "--no-session-persistence", "--setting-sources", "",
    ...(process.env.ASK_MODEL ? ["--model", process.env.ASK_MODEL] : [])];
  const env = { PATH: process.env.PATH, HOME: dir, CLAUDE_CODE_OAUTH_TOKEN: process.env.CLAUDE_CODE_OAUTH_TOKEN };
  return new Promise((resolve, reject) => {
    const p = spawn("claude", args, { cwd: dir, env, stdio: ["pipe", "pipe", "pipe"] });
    let out = ""; p.stdout.on("data", (d) => (out += d));
    const timer = setTimeout(() => p.kill("SIGTERM"), 90e3);
    p.on("close", () => {
      clearTimeout(timer);
      try { const r = JSON.parse(out).result; const m = String(r).match(/\{[\s\S]*\}/); resolve(m ? JSON.parse(m[0]).rewrite ?? null : null); } catch (e) { reject(new Error("no rewrite")); }
    });
    p.stdin.end("Question: " + q);
  });
}

// learn one question (the full AI has just answered it). Returns "learned", "known" or "missed".
export async function learn(q) {
  const key = norm(q);
  if (!key || key.length > 300) return "missed";
  let { data, sha } = await load();
  if (data.map[key] || data.miss[key]) return "known";
  let rewrite = null;
  try { rewrite = await claude(q); } catch (e) { rewrite = null; }
  let ok = false;
  if (rewrite && typeof rewrite === "string" && rewrite.length < 200) {
    const Pulse = await engine();
    const t = await (await fetch(FACTS)).text();
    const ctx = { prod: await prod(), mkt: await mkt().catch(() => null), facts: JSON.parse(t.slice(t.indexOf("["), t.lastIndexOf("]") + 1)) };
    try { const r = Pulse.answer(rewrite, ctx, null); ok = !!(r && r.md && !/isn't on your login/.test(r.md)); } catch (e) { ok = false; }
  }
  for (let i = 0; i < 4; i++) {   // another question may have saved meanwhile: reload and retry
    if (ok) data.map[key] = rewrite; else data.miss[key] = new Date().toISOString().slice(0, 10);
    const r = await api("PUT", "contents/learned.enc", { message: "GEMS Pulse learned", branch: "ask-answers", ...(sha ? { sha } : {}),
      content: toB64(new TextEncoder().encode(JSON.stringify(await seal(data)))) });
    if (r.ok) return ok ? "learned" : "missed";
    await new Promise((res) => setTimeout(res, 1000 * (i + 1)));
    ({ data, sha } = await load());
  }
  throw new Error("couldn't save learned.enc");
}

// run directly by .github/workflows/pulse-learn.yml: the Reports Hub's Pulse questions tab sends the AI-answered questions it has not
// learned yet (ASK_Q, sealed to the service key: {"qs": [...]}) so the backlog is taught too, not only questions from now on.
if (process.argv[1] && process.argv[1].endsWith("learn.mjs")) {
  const b = b64(process.env.ASK_Q || "");
  const pk = await crypto.subtle.importKey("pkcs8", b64(process.env.ASK_SERVICE_KEY), OAEP, false, ["decrypt"]);
  const k = await crypto.subtle.importKey("raw", await crypto.subtle.decrypt({ name: "RSA-OAEP" }, pk, b.slice(0, 256)), "AES-GCM", false, ["decrypt"]);
  const { qs } = JSON.parse(new TextDecoder().decode(await crypto.subtle.decrypt({ name: "AES-GCM", iv: b.slice(256, 268) }, k, b.slice(268))));
  const n = { learned: 0, known: 0, missed: 0 };
  for (const q of (qs || []).slice(0, 40)) { try { n[await learn(String(q).slice(0, 500))]++; } catch (e) { n.missed++; } }
  console.log(`pulse: ${n.learned} learned, ${n.missed} can't be instant, ${n.known} already known`);
}
