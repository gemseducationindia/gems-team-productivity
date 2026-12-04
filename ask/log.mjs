// GEMS Pulse question log: one small file per question on the ask-answers branch (log/<IST date>/<time>-<id>.json), sealed to
// every Admin login in logins.json in the same {w, c} form as a login's "meta" (AES key RSA-wrapped per admin + AES-GCM JSON),
// so only an admin can read it, on the Reports Hub (Users → Pulse questions). It records the question, who asked (login id) and
// whether GEMS Pulse answered it instantly in the browser or needed the full AI run. Questions the browser missed are the ones
// to teach it next. Answers and numbers are never logged.
import { readFileSync } from "node:fs";
import { dirname, join } from "node:path";
import { fileURLToPath } from "node:url";

const HERE = dirname(fileURLToPath(import.meta.url));
const OAEP = { name: "RSA-OAEP", hash: "SHA-256" };
const b64 = (s) => Uint8Array.from(Buffer.from(s, "base64"));
const toB64 = (b) => Buffer.from(b).toString("base64");

async function sealForAdmins(obj) {
  const L = JSON.parse(readFileSync(join(HERE, "..", "logins.json"), "utf8"));
  const k = crypto.getRandomValues(new Uint8Array(32)), iv = crypto.getRandomValues(new Uint8Array(12)), w = {};
  for (const [u, e] of Object.entries(L)) if (e.admin && e.pub) {
    const pub = await crypto.subtle.importKey("spki", b64(e.pub), OAEP, false, ["encrypt"]);
    w[u] = toB64(await crypto.subtle.encrypt({ name: "RSA-OAEP" }, pub, k));
  }
  const key = await crypto.subtle.importKey("raw", k, "AES-GCM", false, ["encrypt"]);
  const ct = new Uint8Array(await crypto.subtle.encrypt({ name: "AES-GCM", iv }, key, new TextEncoder().encode(JSON.stringify(obj))));
  const c = new Uint8Array(12 + ct.length); c.set(iv); c.set(ct, 12);
  return { w, c: toB64(c) };
}

// entry: {u: login id, q: question, how: "instant" | "ai", ok?, secs?}
export async function logQuestion(entry, { repo = process.env.GITHUB_REPOSITORY, token = process.env.GITHUB_TOKEN } = {}) {
  const now = new Date(), ist = new Date(now.getTime() + 330 * 60e3).toISOString();
  const rec = { at: now.toISOString(), u: entry.u, q: String(entry.q || "").slice(0, 500), how: entry.how, ...(entry.ok === false ? { ok: false } : {}), ...(entry.secs ? { secs: entry.secs } : {}) };
  const sealed = await sealForAdmins(rec);
  if (process.env.ASK_DRY) return console.log("log", rec.how, Object.keys(sealed.w).length, "admins");
  const path = `log/${ist.slice(0, 10)}/${ist.slice(11, 19).replace(/:/g, "")}-${toB64(crypto.getRandomValues(new Uint8Array(6))).replace(/[+/=]/g, "x")}.json`;
  const api = (method, p, body) => fetch(`https://api.github.com/repos/${repo}/${p}`, { method, body: body && JSON.stringify(body),
    headers: { Authorization: "Bearer " + token, Accept: "application/vnd.github+json", "User-Agent": "gems-pulse" } });
  if ((await api("GET", "git/ref/heads/ask-answers")).status === 404) {
    const main = await (await api("GET", "git/ref/heads/main")).json();
    await api("POST", "git/refs", { ref: "refs/heads/ask-answers", sha: main.object.sha });
  }
  for (let i = 0; i < 5; i++) {   // several questions at once can race on the branch head: retry
    const r = await api("PUT", "contents/" + path, { message: "GEMS Pulse log", branch: "ask-answers", content: toB64(new TextEncoder().encode(JSON.stringify(sealed))) });
    if (r.ok) return;
    await new Promise((res) => setTimeout(res, 800 * (i + 1) + Math.random() * 800));
  }
  throw new Error("couldn't save the log entry");
}

// run directly by .github/workflows/pulse-log.yml for a question the hub answered instantly: ASK_U + ASK_Q (sealed to the service key)
if (process.argv[1] && process.argv[1].endsWith("log.mjs")) {
  const { ASK_U: u, ASK_Q: sealedQ } = process.env;
  if (!/^[a-f0-9]{32}$/.test(u || "")) throw new Error("bad login");
  const L = JSON.parse(readFileSync(join(HERE, "..", "logins.json"), "utf8"));
  if (!L[u] || L[u].service) throw new Error("unknown login");
  const b = b64(sealedQ);
  const pk = await crypto.subtle.importKey("pkcs8", b64(process.env.ASK_SERVICE_KEY), OAEP, false, ["decrypt"]);
  const k = await crypto.subtle.importKey("raw", await crypto.subtle.decrypt({ name: "RSA-OAEP" }, pk, b.slice(0, 256)), "AES-GCM", false, ["decrypt"]);
  const Q = JSON.parse(new TextDecoder().decode(await crypto.subtle.decrypt({ name: "AES-GCM", iv: b.slice(256, 268) }, k, b.slice(268))));
  await logQuestion({ u, q: Q.q, how: "instant" });
  console.log("logged");
}
