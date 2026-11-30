"""Central Team Manager: turn a central desk agent on or off for new enquiries, in the CRM and in Exotel together.

    python team.py status                          # read only: who is in the round robin and who takes Exotel calls
    python team.py set arya.suresh@gemsedu.in off  # take Arya out of the CRM round robin and make her Exotel phone unavailable
    python team.py set arya.suresh@gemsedu.in on   # put her back in both

"On" means: in the CRM Assignment Rule (team.json "rule", round robin for new leads) AND the agent's Exotel Primary Device
is available, so inbound calls ring them. "Off" means neither. The agents are listed in team.json.

Needs CRM_TOKEN (or FRAPPE_API_KEY + FRAPPE_API_SECRET) and EXOTEL_API_KEY + EXOTEL_API_TOKEN. Writes the live state to the
file named by --out (the Actions run publishes it to the team-status branch, which the Central Team Manager page reads).
"""
import base64, json, os, sys, time, urllib.parse, urllib.request
from datetime import datetime, timedelta, timezone

HERE = os.path.dirname(os.path.abspath(__file__))
CFG = json.load(open(os.path.join(HERE, "team.json")))
CRM = "https://gemseducation.m.frappe.cloud"
EXO = "https://ccm-api.in.exotel.com/v2/accounts/gemsedu2m"
IST = timezone(timedelta(hours=5, minutes=30))
tok = os.environ.get("CRM_TOKEN") or f"{os.environ.get('FRAPPE_API_KEY', '')}:{os.environ.get('FRAPPE_API_SECRET', '')}"
exo_auth = "Basic " + base64.b64encode(f"{os.environ.get('EXOTEL_API_KEY', '')}:{os.environ.get('EXOTEL_API_TOKEN', '')}".encode()).decode()
HAS_EXO = bool(os.environ.get("EXOTEL_API_KEY") and os.environ.get("EXOTEL_API_TOKEN"))


def http(method, url, body=None, auth=None):
    data = json.dumps(body).encode() if body is not None else None
    for i in range(4):
        req = urllib.request.Request(url, data=data, method=method, headers={"Authorization": auth, "Content-Type": "application/json", "Accept": "application/json"})
        try:
            with urllib.request.urlopen(req, timeout=30) as r: return json.loads(r.read() or b"{}")
        except urllib.error.HTTPError as e:
            msg = e.read().decode(errors="replace")[:400]
            if e.code < 500 or i == 3: raise RuntimeError(f"{method} {url.split('?')[0]} -> {e.code}: {msg}")
        except urllib.error.URLError:
            if i == 3: raise
        time.sleep(2 ** i)


crm = lambda m, p, b=None: http(m, CRM + p, b, "token " + tok)
exo = lambda m, p, b=None: http(m, EXO + p, b, exo_auth)
RULE_PATH = "/api/resource/Assignment%20Rule/" + urllib.parse.quote(CFG["rule"])


def rule(): return crm("GET", RULE_PATH)["data"]


def in_rule(r): return set() if r.get("disabled") else {u["user"] for u in r.get("users", [])}


def primary(user_id):
    # the agent's phone: the device named "Primary Device", else the first non-SIP one
    devs = exo("GET", f"/users/{user_id}?fields=devices")["response"]["data"].get("devices", [])
    for d in devs:
        if d.get("name") == "Primary Device": return d
    return next((d for d in devs if not str(d.get("contact_uri", "")).startswith("sip:")), None)


def status():
    r = rule(); on = in_rule(r)
    out = []
    for a in CFG["agents"]:
        row = {"name": a["name"], "email": a["email"], "crm": a["email"] in on, "exotel": None, "exotel_busy": None}
        if HAS_EXO:
            try:
                d = primary(a["exotel_user"])
                if d: row["exotel"] = bool(d.get("available")); row["exotel_busy"] = d.get("status") == "busy"
            except Exception as e: row["exotel_error"] = str(e)[:200]
        out.append(row)
    return {"rule": CFG["rule"], "rule_disabled": bool(r.get("disabled")), "exotel_connected": HAS_EXO, "agents": out}


def set_crm(email, want):
    # read, change, save with the doc's modified stamp so a clash with another save fails instead of overwriting it
    for attempt in range(3):
        r = rule(); users = [u for u in r.get("users", [])]
        current = in_rule(r)
        if (email in current) == want: return "unchanged"
        if want:
            if r.get("disabled"):   # the rule was switched off because nobody was on: start again with just this agent
                users = [u for u in users if u["user"] not in {a["email"] for a in CFG["agents"]}]
            if email not in {u["user"] for u in users}: users.append({"user": email})
            r["disabled"] = 0
        else:
            left = [u for u in users if u["user"] != email]
            if left: users = left
            else: r["disabled"] = 1   # the CRM needs at least one user on the rule, so switch the rule off instead
        r["users"] = [{k: v for k, v in u.items() if k in ("name", "user", "weight", "doctype")} or {"user": u["user"]} for u in users]
        for u in r["users"]: u.setdefault("doctype", "Assignment Rule User")
        try:
            crm("POST", "/api/method/frappe.client.save", {"doc": r}); return "changed"
        except RuntimeError as e:
            if "TimestampMismatch" not in str(e) or attempt == 2: raise
    return "changed"


def set_exotel(user_id, want):
    d = primary(user_id)
    if not d: raise RuntimeError("no Exotel phone device found for this agent")
    if bool(d.get("available")) == want: return "unchanged"
    exo("PUT", f"/users/{user_id}/devices/{d['id']}", {"available": want})
    return "changed"


def main():
    args = [a for a in sys.argv[1:] if not a.startswith("--")]
    out = sys.argv[sys.argv.index("--out") + 1] if "--out" in sys.argv else None
    by = sys.argv[sys.argv.index("--by") + 1] if "--by" in sys.argv else os.environ.get("TEAM_BY", "")
    req = sys.argv[sys.argv.index("--req") + 1] if "--req" in sys.argv else os.environ.get("TEAM_REQ", "")
    prev = {}
    if out and os.path.exists(out):
        try: prev = json.load(open(out))
        except Exception: prev = {}
    log = prev.get("log", [])
    now = datetime.now(IST)
    result = None
    if args and args[0] == "set":
        email, want = args[1].strip().lower(), args[2].strip().lower() in ("on", "true", "1", "yes", "available")
        agent = next((a for a in CFG["agents"] if a["email"] == email), None)
        if not agent: sys.exit(f"{email} is not a central team agent in team.json")
        result = {"agent": agent["name"], "on": want, "crm": None, "exotel": None, "errors": []}
        try: result["crm"] = set_crm(email, want)
        except Exception as e: result["errors"].append(f"CRM: {e}")
        if HAS_EXO:
            try: result["exotel"] = set_exotel(agent["exotel_user"], want)
            except Exception as e: result["errors"].append(f"Exotel: {e}")
        else: result["errors"].append("Exotel: not connected yet (EXOTEL_API_KEY / EXOTEL_API_TOKEN secrets missing)")
        log.insert(0, {"at": now.isoformat(timespec="seconds"), "by": by[:80], "agent": agent["name"], "on": want, "errors": result["errors"]})
    st = status()
    st.update(updated=now.isoformat(timespec="seconds"), req=req, log=log[:60], last=result)
    print(json.dumps({k: v for k, v in st.items() if k != "log"}, indent=1))
    if out: json.dump(st, open(out, "w"), indent=1)
    if result and result["errors"]: sys.exit(1)


if __name__ == "__main__": main()
