// Ask GEMS sign-ins: renew them from the Reports Hub (Admin only) and keep their expiry dates in ask/status.json.
// Run by .github/workflows/ask-admin.yml:
//   - from the hub: ADM_P is a request sealed to the Ask GEMS service key, {kind: "status" | "update", proof, claude?, pat?}.
//     "proof" must match the secret in ask/admin-proof.json that only Admin logins (and this service) can open, so another
//     login can't swap the keys even though every login can start workflows.
//   - daily (no ADM_P): checks that the Claude sign-in still works and records when it was set.
// The hub shows Admin a warning 15 days before either key expires, until the key is renewed.
import { createHash, randomBytes, publicEncrypt, constants } from "node:crypto";
import { spawnSync } from "node:child_process";
import { mkdtempSync } from "node:fs";
import { tmpdir } from "node:os";
import { join } from "node:path";

const REPO = process.env.GITHUB_REPOSITORY, ANSWERS = "ask-answers";
const { ADM_ID: id = "", ADM_P: sealedReq = "" } = process.env;
const b64 = (s) => Uint8Array.from(Buffer.from(s, "base64"));
const toB64 = (b) => Buffer.from(b).toString("base64");
const utf8 = (b) => new TextDecoder().decode(b);
const OAEP = { name: "RSA-OAEP", hash: "SHA-256" };
// logins.json is written by Python with sort_keys: keep the same order so diffs stay small
const sortKeys = (o) => Array.isArray(o) ? o.map(sortKeys) : o && typeof o === "object" ? Object.fromEntries(Object.keys(o).sort().map((k) => [k, sortKeys(o[k])])) : o;
const h12 = (s) => createHash("sha256").update(s).digest("hex").slice(0, 12);
const istDate = (d = new Date()) => new Date(d.getTime() + 330 * 60e3).toISOString().slice(0, 10);
const plusDays = (iso, n) => new Date(Date.parse(iso + "T00:00:00Z") + n * 86400e3).toISOString().slice(0, 10);
if (id && !/^[a-f0-9]{16,40}$/.test(id)) throw new Error("bad id");

async function gh(method, path, body, token = process.env.GITHUB_TOKEN) {
  const r = await fetch(`https://api.github.com/repos/${REPO}/${path}`, { method, body: body && JSON.stringify(body),
    headers: { Authorization: "Bearer " + token, Accept: "application/vnd.github+json", "User-Agent": "ask-gems" } });
  if (!r.ok && r.status !== 404) throw new Error(`GitHub ${method} ${path.split("?")[0]}: ${r.status}`);
  return r.status === 404 ? null : r.status === 204 ? {} : r.json();
}
async function getFile(path, ref = "main") {
  const f = await gh("GET", `contents/${path}?ref=${ref}`);
  return f && { text: Buffer.from(f.content, "base64").toString("utf8"), sha: f.sha };
}
const putFile = (path, text, sha, message, branch = "main") =>
  gh("PUT", `contents/${path}`, { message, branch, content: Buffer.from(text).toString("base64"), ...(sha ? { sha } : {}) });

// sealed message = RSA-OAEP(AES key) (256 bytes) + IV (12) + AES-GCM(data), as everywhere else in Ask GEMS
async function seal(text, pubB64) {
  const pub = await crypto.subtle.importKey("spki", b64(pubB64), OAEP, false, ["encrypt"]);
  const k = crypto.getRandomValues(new Uint8Array(32)), iv = crypto.getRandomValues(new Uint8Array(12));
  const key = await crypto.subtle.importKey("raw", k, "AES-GCM", false, ["encrypt"]);
  const ct = await crypto.subtle.encrypt({ name: "AES-GCM", iv }, key, new TextEncoder().encode(text));
  return toB64(Buffer.concat([Buffer.from(await crypto.subtle.encrypt({ name: "RSA-OAEP" }, pub, k)), iv, Buffer.from(ct)]));
}
async function unseal(sealedB64) {
  const b = b64(sealedB64);
  const pk = await crypto.subtle.importKey("pkcs8", b64(process.env.ASK_SERVICE_KEY), OAEP, false, ["decrypt"]);
  const k = await crypto.subtle.importKey("raw", await crypto.subtle.decrypt({ name: "RSA-OAEP" }, pk, b.slice(0, 256)), "AES-GCM", false, ["decrypt"]);
  return utf8(await crypto.subtle.decrypt({ name: "AES-GCM", iv: b.slice(256, 268) }, k, b.slice(268)));
}
// a login's "ask" field is the token RSA-OAEP-encrypted straight to its public key (the hub and dashboard open it that way)
const sealToLogin = (tok, pubB64) => toB64(publicEncrypt({ key: Buffer.from(pubB64, "base64"), format: "der", type: "spki",
  padding: constants.RSA_PKCS1_OAEP_PADDING, oaepHash: "sha256" }, Buffer.from(tok)));

function claudeWorks(tok) {
  const home = mkdtempSync(join(tmpdir(), "adm-"));
  const r = spawnSync("claude", ["-p", "Reply with just the word OK.", "--tools", "", "--setting-sources", "", "--no-session-persistence"],
    { cwd: home, env: { PATH: process.env.PATH, HOME: home, CLAUDE_CODE_OAUTH_TOKEN: tok }, input: "", encoding: "utf8", timeout: 120e3 });
  return r.status === 0 && /ok/i.test(r.stdout || "");
}

async function result(obj) {
  if (!id) return;
  await putFile(`admin/${id}.json`, JSON.stringify({ ...obj, at: new Date().toISOString() }), null, "Ask GEMS admin result", ANSWERS);
}

const logins = await getFile("logins.json");
const L = JSON.parse(logins.text);
const servicePub = Object.values(L).find((e) => e.service === "ask-gems").pub;
const statusF = await getFile("ask/status.json");
const status = statusF ? JSON.parse(statusF.text) : {};
const claudeF = await getFile("ask/claude.enc");
const today = istDate();
const wrote = [];

try {
  let req = { kind: "daily" };
  if (sealedReq) {
    req = JSON.parse(await unseal(sealedReq));
    const proofF = await getFile("ask/admin-proof.json");
    if (!proofF || !req.proof || req.proof !== (await unseal(JSON.parse(proofF.text).service))) throw new Error("Only an Admin login can do this.");
  }

  // GitHub tokens: the real expiry comes back in a response header. pat = Ask GEMS token (every login), gh = the dashboards'
  // admin token (Users tab), ghm = the marketing audit's admin token. Only "pat" is stored here; the others are just checked.
  const CHECK = { pat: `${REPO}/actions/workflows/ask.yml`, gh: REPO, ghm: "gemseducationindia/gems-marketing-audit" };
  for (const k of Object.keys(CHECK)) {
    if (!req[k]) continue;
    const tok = String(req[k]).trim();
    if (!/^(github_pat_|ghp_|gho_)\w+$/.test(tok)) throw new Error("That doesn't look like a GitHub token (it starts with github_pat_).");
    const r = await fetch(`https://api.github.com/repos/${CHECK[k]}`, { headers: { Authorization: "Bearer " + tok, "User-Agent": "ask-gems" } });
    if (!r.ok) throw new Error(`GitHub didn't accept that token (${r.status}).` + (k === "pat" ? " It must be for gems-team-productivity, with Actions read and write and Contents read." : ""));
    const exp = r.headers.get("github-authentication-token-expiration");   // "2027-12-02 10:00:00 UTC", absent if it never expires
    status[k] = { h: h12(tok), expires: exp ? new Date(exp.replace(" UTC", "Z").replace(" ", "T")).toISOString() : null, checked: new Date().toISOString() };
  }
  if (req.kind === "update" && req.pat) {
    const pat = String(req.pat).trim();
    for (const e of Object.values(L)) if (!e.service) e.ask = sealToLogin(pat, e.pub);
    await putFile("logins.json", JSON.stringify(sortKeys(L), null, 1) + "\n", logins.sha, "Ask GEMS: new GitHub token for every login");
    wrote.push("GitHub token");
  }

  // Claude sign-in: a new one must work before it replaces the old one
  if (req.claude) {
    const tok = String(req.claude).trim();
    if (!/^sk-ant-\w+/.test(tok)) throw new Error("That doesn't look like a Claude token from `claude setup-token` (it starts with sk-ant-).");
    if (!claudeWorks(tok)) throw new Error("Claude didn't accept that token. Run `claude setup-token` again and paste the whole token.");
    await putFile("ask/claude.enc", await seal(tok, servicePub) + "\n", claudeF && claudeF.sha, "Ask GEMS: new Claude sign-in");
    status.claude = { h: h12(tok), since: today, expires: plusDays(today, 365), ok: true, checked: new Date().toISOString() };
    wrote.push("Claude sign-in");
  } else {
    const cur = claudeF ? await unseal(claudeF.text.trim()) : process.env.CLAUDE_CODE_OAUTH_TOKEN || "";
    if (cur) {
      const h = h12(cur), c = status.claude && status.claude.h === h ? status.claude : { h, since: today, expires: plusDays(today, 365) };
      status.claude = { ...c, ok: req.kind === "daily" ? claudeWorks(cur) : c.ok !== false, checked: new Date().toISOString() };
    }
  }

  // save only real changes (a new key, a new expiry date, or the Claude sign-in starting or stopping to work), not every check time
  const strip = (o) => JSON.stringify(o, (k, v) => (k === "checked" ? undefined : v));
  const fresh = await getFile("ask/status.json");
  if (!fresh || strip(JSON.parse(fresh.text)) !== strip(status)) await putFile("ask/status.json", JSON.stringify(status, null, 1) + "\n", fresh && fresh.sha, "Ask GEMS: sign-in status");
  if (wrote.length) {
    // new proof each time keys change, sealed to every Admin login and to the service
    const N = randomBytes(24).toString("hex"), P = { service: await seal(N, servicePub) };
    for (const [u, e] of Object.entries(L)) if (e.admin) P[u] = await seal(N, e.pub);
    const pf = await getFile("ask/admin-proof.json");
    await putFile("ask/admin-proof.json", JSON.stringify(P, null, 1) + "\n", pf && pf.sha, "Ask GEMS: new admin proof");
  }
  if (wrote.includes("GitHub token")) await gh("POST", "actions/workflows/refresh.yml/dispatches", { ref: "main" });   // copies it into users.json
  await result({ ok: true, updated: wrote, status });
  console.log("ok", wrote.join(", ") || "status only");
} catch (e) {
  console.log("failed:", String(e.message || e).replace(/[A-Za-z0-9_+/=-]{30,}/g, "…"));
  await result({ ok: false, msg: String(e.message || e).replace(/[A-Za-z0-9_+/=-]{30,}/g, "…"), status });
  process.exitCode = 1;
}
