"""Intraday counsellor inputs email for Mayur (asked 22 Dec 2026): one email per slot, central desk + every school team.

Usage: python3 intraday_email.py SLOT [YYYY-MM-DD] [--send] [--force] [--test-to EMAIL]
  SLOT is the report time, HH:MM IST (or auto = latest slot started), one of 10:00, 11:30, 13:00, 15:00, 16:00 (10:00 = login / first report).
  Without --send it only writes intraday.html.
  --send       sends once per slot per day (skips if that slot's email already went out), only Mon-Sat, only from the slot
               time until 90 minutes after it (so a late start never sends an out-of-date report).
  --force      sends anyway (outside the window, or a second time).
  --test-to X  sends to X only, no CC, subject starts "TEST - " (never trips the once-per-slot guard).

Counting rules are the same as the 7:30 pm central email and the 7:35 pm school emails:
- Calls = Exotel CRM Call Logs, incoming + outgoing, started from 9:00 am IST up to the slot time. Incoming calls count for the
  receiver. Parents reached = status Completed with talk time. Unique leads = distinct numbers.
- First call = first call of the day from 9 am (the "login" check on the 10 am report). Last call = latest call before the slot.
- Since last report = calls since the previous slot (blank on the 10 am report).
- Visits booked = the dashboard's visit rules (build.py), booked today so far.
- Central desk = role GEMS Central Counsellor, minus System Managers. School counsellors = Sales User role with a campus
  permission (managers and principals left out), as in the school emails.
Recipients: env INTRA_TO (default Mayur), optional INTRA_CC.
"""
import json, os, subprocess, sys, tempfile, urllib.parse, urllib.request
from collections import defaultdict
from datetime import datetime, timedelta, timezone, date

HOST = "https://gemseducation.m.frappe.cloud"
TOKEN = (os.environ.get("CRM_TOKEN") or f"{os.environ['FRAPPE_API_KEY']}:{os.environ['FRAPPE_API_SECRET']}").strip()
AUTH = TOKEN if TOKEN.startswith("token ") else f"token {TOKEN}"
IST = timezone(timedelta(hours=5, minutes=30))
SLOTS = ["10:00", "11:30", "13:00", "15:00", "16:00"]
argv = sys.argv[1:]
opt = lambda k: argv[argv.index(k) + 1] if k in argv and argv.index(k) + 1 < len(argv) else None
TEST_TO = opt("--test-to")
args = [a for i, a in enumerate(argv) if not a.startswith("--") and (i == 0 or argv[i - 1] != "--test-to")]
if args and args[0] == "auto":   # backup starts: the latest slot that has begun (the window check below stops a stale one)
    _now = datetime.now(IST).strftime("%H:%M")
    args[0] = max((x for x in SLOTS if x <= _now), default=SLOTS[0])
if not args or args[0] not in SLOTS: sys.exit(f"usage: intraday_email.py SLOT [YYYY-MM-DD] [--send]; SLOT one of {', '.join(SLOTS)}")
SLOT = args[0]
DAY = date.fromisoformat(args[1]) if len(args) > 1 else datetime.now(IST).date()
D = DAY.isoformat()
SEND, FORCE = "--send" in argv or bool(TEST_TO), "--force" in argv or bool(TEST_TO)
PREV = SLOTS[SLOTS.index(SLOT) - 1] if SLOT != SLOTS[0] else None
t12 = lambda s: datetime.strptime(s, "%H:%M").strftime("%-I:%M %p") if s else "–"
if SEND and not FORCE:
    now = datetime.now(IST)
    start = datetime.combine(DAY, datetime.strptime(SLOT, "%H:%M").time(), IST)
    if DAY.weekday() == 6: print(f"{D} is a Sunday, no email on Sundays"); sys.exit(0)
    if not (start - timedelta(minutes=2) <= now <= start + timedelta(minutes=90)):
        print(f"outside the {t12(SLOT)} send window ({now:%a %d %b %H:%M} IST), not sending"); sys.exit(0)


def call(url, data=None):
    req = urllib.request.Request(url, data=data, headers={"Authorization": AUTH, **({"Content-Type": "application/x-www-form-urlencoded"} if data else {})})
    with urllib.request.urlopen(req, timeout=120) as r: return r.read()


def get(doctype, fields, filters):
    q = {"fields": json.dumps(fields), "filters": json.dumps(filters), "limit_page_length": 0}
    return json.loads(call(f"{HOST}/api/resource/{urllib.parse.quote(doctype)}?{urllib.parse.urlencode(q)}"))["data"]


# school teams (labels + campuses) from the same private CRM file the school emails use; recipients there are not used here
TEAMS = json.load(open(os.environ["SCHOOL_TEAMS_FILE"])) if os.environ.get("SCHOOL_TEAMS_FILE") else json.loads(call(f"{HOST}/private/files/school_email_teams.json"))

# dashboard data, for visits booked (same rules as the dashboard and the evening emails)
BUILD = os.environ.get("BUILD_PY", os.path.join(os.path.dirname(os.path.abspath(__file__)), "build.py"))
tmp = os.path.join(tempfile.mkdtemp(), "p.json")
subprocess.run([sys.executable, BUILD, tmp], check=True, stdout=subprocess.DEVNULL)
P = json.load(open(tmp))
campuses = P["campuses"]

users = get("User", ["name", "full_name", "roles.role"], [["enabled", "=", 1]])
roles, full = defaultdict(set), {}
for u in users: roles[u["name"]].add(u.get("role")); full[u["name"]] = u["full_name"] or u["name"]
central = sorted(u for u, r in roles.items() if "GEMS Central Counsellor" in r and "System Manager" not in r)
central_set = set(central)
perms = get("User Permission", ["user", "for_value"], [["allow", "=", "CRM Territory"]])
counsellor = lambda u: u in roles and "Sales User" in roles[u] and not roles[u] & {"GEMS Central Counsellor", "System Manager"}

# calls 9:00 -> slot
calls = get("CRM Call Log", ["type", "caller", "receiver", "from", "to", "status", "duration", "start_time", "creation"],
            [["telephony_medium", "=", "Exotel"], ["start_time", ">=", f"{D} 09:00:00"], ["start_time", "<", f"{D} {SLOT}:00"]])
S = lambda: {"calls": 0, "conn": 0, "tt": 0, "nums": set(), "times": [], "since": 0}
st = defaultdict(S)
for c in calls:
    out = c["type"] == "Outgoing"
    who, num = (c["caller"], c["to"]) if out else (c["receiver"], c["from"] or c["caller"])
    if not who: continue
    du, hhmm = int(c["duration"] or 0), (c["start_time"] or c["creation"])[11:16]
    a = st[who]; a["calls"] += 1; a["tt"] += du; a["conn"] += 1 if c["status"] == "Completed" and du > 0 else 0
    a["nums"].add((num or "")[-10:]); a["times"].append(hhmm)
    if PREV and hhmm >= PREV: a["since"] += 1

# visits booked today, per CRM user
first = lambda u: full[u].split(" ")[0]
cpid = {i: u for i, p in enumerate(P["people"]) if p["t"] == "c" for u in central if p["n"] == first(u)}
spid = {}
for p in perms:
    if counsellor(p["user"]):
        for i, q in enumerate(P["people"]):
            if q["t"] == "s" and not q.get("x") and q["n"] == first(p["user"]) and campuses[q["c"]] == p["for_value"]: spid[i] = (p["user"], p["for_value"])
vb = defaultdict(set)
for i, (sched, done, owners) in enumerate(P["cvis"]):
    if sched == D:
        for o in owners:
            if o in cpid: vb[("central", cpid[o])].add(i)
for i, (sched, done, owners) in enumerate(P["svis"]):
    if sched == D:
        for o in owners:
            if o in spid: vb[(spid[o][1], spid[o][0])].add(i)


def hm(sec):
    m = round(sec / 60)
    return f"{m // 60}h {m % 60:02d}m" if m >= 60 else f"{m}m"


def row(u, key):
    a = st.get(u) or S()
    t = sorted(a["times"])
    return {"name": full[u], "calls": a["calls"], "conn": a["conn"], "tt": a["tt"], "nums": len(a["nums"]), "since": a["since"],
            "first": t[0] if t else None, "last": t[-1] if t else None, "vb": len(vb[(key, u)])}


def total(rows, uniq):
    return {"calls": sum(r["calls"] for r in rows), "conn": sum(r["conn"] for r in rows), "tt": sum(r["tt"] for r in rows),
            "nums": len(uniq), "since": sum(r["since"] for r in rows), "vb": sum(r["vb"] for r in rows),
            "active": sum(1 for r in rows if r["calls"]), "n": len(rows)}


GROUPS = []   # (label, colour, rows, total)
rows = sorted((row(u, "central") for u in central), key=lambda r: -r["calls"])
GROUPS.append(("Central desk", "#1b2a5c", rows, total(rows, set().union(*[st[u]["nums"] for u in central if u in st]))))
BRAND = {"GEMS Millennium School": "#751e2e", "GEMS School of Excellence": "#1b2a5c", "GEMS Modern Academy": "#a07c2c"}
for key, team in TEAMS.items():
    members = sorted({(p["user"], p["for_value"]) for p in perms if p["for_value"] in team["campuses"] and counsellor(p["user"])})
    rows = sorted((row(u, c) for u, c in members), key=lambda r: -r["calls"])
    colour = next((v for k, v in BRAND.items() if team["campuses"][0].startswith(k)), "#1b2a5c")
    GROUPS.append((team["label"], colour, rows, total(rows, set().union(*[st[u]["nums"] for u, _ in members if u in st]))))

slot_dt = datetime.strptime(SLOT, "%H:%M")
quiet = lambda r: r["last"] and (slot_dt - datetime.strptime(r["last"], "%H:%M")).seconds >= 3600
def flag(r):
    if not r["calls"]: return '<span style="color:#b91c1c;font-weight:600">Not started</span>'
    if quiet(r): return f'<span style="color:#b45309;font-weight:600">No call since {t12(r["last"])}</span>'
    return '<span style="color:#15803d">Active</span>'

TH = 'padding:8px 9px;font-weight:600;vertical-align:bottom'
TD = 'padding:8px 9px;border-bottom:1px solid #e5e7eb;white-space:nowrap'
since_lbl = f"Calls since {t12(PREV)}" if PREV else None

# 1) school-wise summary
SUM = [("Counsellors calling", lambda t: f"{t['active']} of {t['n']}"), ("Calls", lambda t: str(t["calls"]))] \
      + ([(since_lbl, lambda t: str(t["since"]))] if PREV else []) \
      + [("Parents reached", lambda t: str(t["conn"])), ("Talk time", lambda t: hm(t["tt"])), ("Unique leads", lambda t: str(t["nums"])),
         ("Visits booked", lambda t: str(t["vb"]))]
G = {"calls": 0, "conn": 0, "tt": 0, "nums": 0, "since": 0, "vb": 0, "active": 0, "n": 0}
for _, _, _, t in GROUPS:
    for k in G: G[k] += t[k]
G["nums"] = len(set().union(*[st[u]["nums"] for u in central_set | {p["user"] for p in perms if counsellor(p["user"])} if u in st]))   # each number once
head = f'<tr style="background:#1b2a5c;color:#fff"><th style="{TH};text-align:left">Team</th>' + "".join(f'<th style="{TH};text-align:right">{l}</th>' for l, _ in SUM) + "</tr>"
body = ""
for label, _, _, t in GROUPS + [("All teams", None, None, G)]:
    w = "font-weight:700;" if label == "All teams" else ""
    red = ";color:#b91c1c" if t["n"] and not t["active"] else ""
    body += (f'<tr style="background:{"#f3f4f6" if w else "#fff"}"><td style="{TD};text-align:left;{w}{red}">{label}</td>'
             + "".join(f'<td style="{TD};text-align:right;{w}">{fn(t)}</td>' for _, fn in SUM) + "</tr>")
summary_table = f'<table style="border-collapse:collapse;font-size:13px;width:100%;max-width:1000px">{head}{body}</table>'

# 2) counsellor-wise, one table per team
COLS = [("Status", flag), ("First call", lambda r: t12(r["first"])), ("Last call", lambda r: t12(r["last"])), ("Calls", lambda r: str(r["calls"]))] \
       + ([(since_lbl, lambda r: str(r["since"]))] if PREV else []) \
       + [("Parents reached", lambda r: str(r["conn"])), ("Talk time", lambda r: hm(r["tt"])), ("Unique leads", lambda r: str(r["nums"])),
          ("Visits booked", lambda r: str(r["vb"]))]
detail = ""
for label, colour, rows, t in GROUPS:
    if not rows: continue
    h = f'<tr style="background:{colour};color:#fff"><th style="{TH};text-align:left">Counsellor</th>' + "".join(
        f'<th style="{TH};text-align:{"left" if i == 0 else "right"}">{l}</th>' for i, (l, _) in enumerate(COLS)) + "</tr>"
    b = "".join(f'<tr><td style="{TD};text-align:left">{r["name"]}</td>' + "".join(
        f'<td style="{TD};text-align:{"left" if i == 0 else "right"}">{fn(r)}</td>' for i, (_, fn) in enumerate(COLS)) + "</tr>" for r in rows)
    detail += (f'<p style="margin:20px 0 6px;font-size:15px"><b>{label}</b> <span style="color:#6b7280;font-size:13px">'
               f'({t["active"]} of {t["n"]} calling, {t["calls"]} calls, {hm(t["tt"])} talk time)</span></p>'
               f'<table style="border-collapse:collapse;font-size:13px;width:100%;max-width:1000px">{h}{b}</table>')

allrows = [r for _, _, rows, _ in GROUPS for r in rows]
idle = [r["name"] for r in allrows if not r["calls"]]
quiet_n = sum(1 for r in allrows if r["calls"] and quiet(r))
lead = (f"From 9:00 AM to {t12(SLOT)}: <b>{G['active']} of {G['n']}</b> counsellors have started calling, with <b>{G['calls']} calls</b>"
        + (f" (<b>{G['since']}</b> since {t12(PREV)})" if PREV else "")
        + f", <b>{G['conn']}</b> parents reached, <b>{hm(G['tt'])}</b> talk time and <b>{G['vb']}</b> visits booked today. "
        + (f"<b>{len(idle)}</b> not started yet" if idle else "Everyone has started")
        + (f", <b>{quiet_n}</b> with no call in the last hour." if quiet_n else "."))
title = "Login check" if SLOT == SLOTS[0] else "Inputs update"
html = f"""<div style="font-family:Segoe UI,Arial,sans-serif;color:#111827;font-size:14px;line-height:1.55">
<p>Hi Mayur,</p>
<p>Counsellor inputs as of <b>{t12(SLOT)}</b>, {DAY.strftime('%A')}, {DAY.day} {DAY.strftime('%B %Y')}.</p>
<p>{lead}</p>
{detail}
<p style="color:#6b7280;font-size:12px;margin-top:14px">Calls = incoming + outgoing Exotel calls from 9:00 AM. Parents reached = answered calls.
Visits booked = booked today so far. Next update: {t12(SLOTS[SLOTS.index(SLOT) + 1]) if SLOT != SLOTS[-1] else "tomorrow, 10:00 AM"}.</p>
<p>Best regards,<br>Admissions Desk<br><span style="color:#6b7280">GEMS Education India</span></p></div>"""
out = os.path.join(tempfile.gettempdir(), "intraday.html")
open(out, "w").write(html); print("wrote", out, "for", D, SLOT, f"({G['calls']} calls, {G['active']}/{G['n']} calling)")

if SEND:
    subject = f"Counsellor Inputs: {t12(SLOT)} {title}, {DAY.day} {DAY.strftime('%b %Y')}"
    if TEST_TO: to, cc, subject = [TEST_TO], [], "TEST - " + subject
    else:
        to = [e.strip() for e in os.environ.get("INTRA_TO", "").split(",") if e.strip()]   # secret: never print an address, run logs are public
        if not to: sys.exit("INTRA_TO is not set")
        cc = [e.strip() for e in os.environ.get("INTRA_CC", "").split(",") if e.strip() and e.strip() not in to]
        if not FORCE and get("Communication", ["name"], [["subject", "=", subject], ["sent_or_received", "=", "Sent"]]):
            print("already sent, skipping:", subject); sys.exit(0)
    # the CRM silently drops CC addresses of users with "Send Notifications For Email Threads" off (18 Nov), never To: move them
    muted = {u["email"] for u in get("User", ["email"], [["email", "in", cc], ["thread_notify", "=", 0]])} if cc else set()
    if muted: to += sorted(muted); cc = [e for e in cc if e not in muted]
    data = urllib.parse.urlencode({"recipients": ",".join(to), "cc": ",".join(cc), "subject": subject, "content": html,
                                   "send_email": 1, "sender": os.environ.get("TT_FROM", "admissiondesk@gemsedu.in")}).encode()
    msg = json.loads(call(f"{HOST}/api/method/frappe.core.doctype.communication.email.make", data)).get("message") or {}
    print("sent", msg.get("name") if isinstance(msg, dict) else "")
    if isinstance(msg, dict) and msg.get("emails_not_sent_to"):
        print(f"::error::Email sent, but the CRM did not send it to everyone: check the delivery status of {msg.get('name')} in the CRM"); sys.exit(1)
