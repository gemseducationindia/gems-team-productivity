"""Daily central admissions desk stats email, from the live CRM. Same counting rules as the productivity dashboard (build.py).

Usage: python3 central_email.py [YYYY-MM-DD] [--send] [--force]   (--send skips if that day's email was already sent; --force sends anyway)   (date defaults to today IST; without --send it only writes central.html)
- Calls: every Exotel CRM Call Log (Manual popup logs left out, as on the dashboard), incoming + outgoing, started 09:00-19:00 IST that day. Incoming calls count for the receiver.
- Format (Jay, 15 Dec 2026: same as the school emails): headline tiles, a short summary (with the incoming / outbound split) and one
  counsellor table: calling hours, calls, parents reached, talk time, unique leads, follow-ups done / pending, visits booked / done.
  Tiles add group enrolments (Business tab rule: blocking fee paid or enrolled) for the day, month and season.
- Connect = status Completed with duration > 0. Talk time = call durations. Unique dials = distinct numbers.
- Visits booked / done: the dashboard's central desk visit rules (build.py), for that day.
Env: CRM_TOKEN or FRAPPE_API_KEY + FRAPPE_API_SECRET; TT_TO, TT_CC (comma-separated); optional TT_CC_EXTRA.
Sent Mon-Sat by .github/workflows/central-email.yml (started at 7:30 pm IST by a Claude scheduled task, backup schedule 7:45 pm IST); only sends Mon-Sat 7-10 pm IST, never on Sundays, never an all-zero day; recipients come from the TT_TO / TT_CC secrets plus TT_CC_EXTRA in the workflow file.
"""
import json, os, subprocess, sys, tempfile, urllib.parse, urllib.request
from collections import defaultdict
from datetime import datetime, timedelta, timezone, date

HOST = "https://gemseducation.m.frappe.cloud"
TOKEN = (os.environ.get("CRM_TOKEN") or f"{os.environ['FRAPPE_API_KEY']}:{os.environ['FRAPPE_API_SECRET']}").strip()
AUTH = TOKEN if TOKEN.startswith("token ") else f"token {TOKEN}"
IST = timezone(timedelta(hours=5, minutes=30))
args = [a for a in sys.argv[1:] if not a.startswith("--")]
DAY = date.fromisoformat(args[0]) if args else datetime.now(IST).date()
D = DAY.isoformat()
SEND, FORCE = "--send" in sys.argv, "--force" in sys.argv
# 22 Nov: GitHub started Saturday's 7:45 pm backup run 6 hours late (2:03 am IST Sunday), so "today IST" was Sunday and an
# all-zero Sunday email went out. Automatic sends now only happen Mon-Sat between 7 pm and 10 pm IST; anything else exits
# quietly. An explicit date (manual re-run) skips the time window, but never a Sunday (see below) unless --force.
if SEND and not FORCE and not args:
    now = datetime.now(IST)
    if now.weekday() == 6 or not (19 <= now.hour < 22):
        print(f"outside the Mon-Sat 7-10 pm IST send window ({now:%a %d %b %H:%M} IST), not sending"); sys.exit(0)
if SEND and not FORCE and DAY.weekday() == 6:
    print(f"{D} is a Sunday, no email on Sundays"); sys.exit(0)
BUILD = os.environ.get("BUILD_PY", os.path.join(os.path.dirname(os.path.abspath(__file__)), "build.py"))

# dashboard data (people, visits) so the numbers tally with the productivity report
tmp = os.path.join(tempfile.mkdtemp(), "p.json")
subprocess.run([sys.executable, BUILD, tmp], check=True, stdout=subprocess.DEVNULL)
P = json.load(open(tmp))

def get(doctype, fields, filters):
    q = {"fields": json.dumps(fields), "filters": json.dumps(filters), "limit_page_length": 0}
    req = urllib.request.Request(f"{HOST}/api/resource/{urllib.parse.quote(doctype)}?{urllib.parse.urlencode(q)}", headers={"Authorization": AUTH})
    with urllib.request.urlopen(req, timeout=120) as r: return json.load(r)["data"]

users = get("User", ["name", "full_name", "enabled", "roles.role"], [["enabled", "=", 1]])
roles, full = defaultdict(set), {}
for u in users: roles[u["name"]].add(u.get("role")); full[u["name"]] = u["full_name"] or u["name"]
central = sorted(u for u, r in roles.items() if "GEMS Central Counsellor" in r and "System Manager" not in r)
pid = {u: i for i, p in enumerate(P["people"]) if p["t"] == "c" for u in central if p["n"] == full[u].split(" ")[0]}

calls = get("CRM Call Log", ["type", "caller", "receiver", "from", "to", "status", "duration", "start_time"],
            [["start_time", ">=", f"{D} 09:00:00"], ["start_time", "<", f"{D} 19:00:00"], ["telephony_medium", "=", "Exotel"]])
S = lambda: {"dials": 0, "conn": 0, "tt": 0, "nums": set(), "in": 0, "out": 0, "tt_in": 0, "tt_out": 0}
st = defaultdict(S)
for c in calls:
    out = c["type"] == "Outgoing"
    who, num = (c["caller"], c["to"]) if out else (c["receiver"], c["from"] or c["caller"])
    if who not in central: continue
    du = int(c["duration"] or 0)
    for k in (who, "team"):
        a = st[k]; a.setdefault("times", []).append((c["start_time"] or "")[11:16]); a["dials"] += 1; a["tt"] += du; a["conn"] += 1 if c["status"] == "Completed" and du > 0 else 0
        d = "out" if out else "in"; a[d] += 1; a["tt_" + d] += du
        a["nums"].add((num or "")[-10:])

vb, vd = defaultdict(set), defaultdict(set)
for i, (sched, done, owners) in enumerate(P["cvis"]):
    for o in owners:
        u = next((u for u, p in pid.items() if p == o), None)
        if not u: continue
        for k in (u, "team"):
            if sched == D: vb[k].add(i)
            if done == D: vd[k].add(i)

def hm(sec):
    m = round(sec / 60)
    return f"{m // 60}h {m % 60:02d}m" if m >= 60 else f"{m}m"
t12 = lambda x: datetime.strptime(x, "%H:%M").strftime("%-I:%M %p")
plural = lambda n, w: f"{n} {w}{'' if n == 1 else 's'}"

# follow-ups (CRM Tasks): done that day, and open ones due that day or earlier (or with no due date), as in school_email.py
fu_done, fu_pending = defaultdict(int), defaultdict(int)
for t in get("CRM Task", ["assigned_to", "status", "due_date", "modified"], [["assigned_to", "in", central]]):
    k = t["assigned_to"]
    if t["status"] == "Done" and (t["modified"] or "")[:10] == D: fu_done[k] += 1; fu_done["team"] += 1
    elif t["status"] not in ("Done", "Canceled") and (not t["due_date"] or t["due_date"][:10] <= D): fu_pending[k] += 1; fu_pending["team"] += 1
# group enrolments (Business tab new-admission rule: blocking fee paid or enrolled), day / month / season so far
has_test = lambda *xs: "test" in " ".join(x for x in xs if x is not None).lower()
edays = [(d["blocking_fee_paid_on"] or d["enrolled_on"] or d["creation"])[:10]
         for d in get("CRM Deal", ["name", "is_duplicate", "creation", "blocking_fee_paid_on", "enrolled_on", "student_name", "lead_name", "lost_notes", "territory"],
                      [["status", "in", ["Blocking Fee Paid", "Enrolled"]]])
         if not d["is_duplicate"] and d["territory"] != "GEMS Millennium School - Raipur" and not has_test(d["name"], d["student_name"], d["lead_name"], d["lost_notes"])]
EN = {"day": sum(d == D for d in edays), "month": sum(d[:7] == D[:7] and d <= D for d in edays), "all": sum(d <= D for d in edays)}

hours = lambda a: f"{t12(min(a['times']))} – {t12(max(a['times']))}" if a.get("times") else "No calls"
COLS = [("Calling hours", lambda a, k: hours(a)), ("Calls", lambda a, k: str(a["dials"])),
        ("Parents reached", lambda a, k: str(a["conn"])), ("Talk time", lambda a, k: hm(a["tt"])),
        ("Unique leads", lambda a, k: str(len(a["nums"]))), ("Follow-ups done", lambda a, k: str(fu_done[k])),
        ("Follow-ups pending", lambda a, k: str(fu_pending[k])), ("Visits booked", lambda a, k: str(len(vb[k]))),
        ("Visits done", lambda a, k: str(len(vd[k])))]
rows = sorted(central, key=lambda u: -st[u]["dials"]) + ["team"]
name = lambda k: "Central desk total" if k == "team" else full[k]
colour = "#1b2a5c"
th = 'padding:9px 10px;font-weight:600;vertical-align:bottom'
tdc = 'padding:9px 10px;border-bottom:1px solid #e5e7eb;white-space:nowrap'
head = (f'<tr style="background:{colour};color:#ffffff"><th style="{th};text-align:left">Counsellor</th>'
        + "".join(f'<th style="{th};text-align:{"left" if i == 0 else "right"}">{l}</th>' for i, (l, _) in enumerate(COLS)) + "</tr>")
def tr(k):
    w = "font-weight:700;" if k == "team" else ""
    return (f'<tr style="background:{"#f3f4f6" if w else "#ffffff"}"><td style="{tdc};text-align:left;{w}">{name(k)}</td>'
            + "".join(f'<td style="{tdc};text-align:{"left" if i == 0 else "right"};{w}">{fn(st[k], k)}</td>' for i, (_, fn) in enumerate(COLS)) + "</tr>")
table = f'<table style="border-collapse:collapse;font-size:13px;width:100%;max-width:1000px">{head}{"".join(tr(k) for k in rows)}</table>'

t = st["team"]
items = [("Calls today", t["dials"]), ("Parents reached", t["conn"]), ("Visits booked", len(vb["team"])), ("Visits done", len(vd["team"])),
         ("Enrolments today", EN["day"]), (f"Enrolments in {DAY.strftime('%B')}", EN["month"]), ("Enrolments so far", EN["all"])]
tiles = ('<table style="border-collapse:collapse;width:100%;max-width:1000px;margin:6px 0 14px"><tr>'
         + "".join(f'<td style="padding:10px 12px;border:1px solid #e5e7eb;text-align:center;width:14%"><div style="font-size:22px;font-weight:700;color:{colour}">{v}</div>'
                   f'<div style="font-size:12px;color:#4b5563">{l}</div></td>' for l, v in items) + "</tr></table>")
dtext = f"{DAY.day} {DAY.strftime('%B %Y')}"
called = (f"The team called parents from {t12(min(t['times']))} to {t12(max(t['times']))}, making {plural(t['dials'], 'call')} "
          f"({t['in']} incoming, {t['out']} outbound) to {plural(len(t['nums']), 'unique lead')} and speaking with parents on {t['conn']} of them "
          f"({hm(t['tt'])} of talk time)") if t.get("times") else "No calls were logged today"
summary = (f"{called}. {plural(len(vb['team']), 'visit')} booked and {len(vd['team'])} completed. "
           f"{plural(fu_done['team'], 'follow-up')} done, {fu_pending['team']} still pending. "
           f"Group enrolments: {EN['day']} today, {EN['month']} this month, {EN['all']} so far.")
html = f"""<div style="font-family:Segoe UI,Arial,sans-serif;color:#111827;font-size:14px;line-height:1.55">
<p>Dear All,</p>
<p>Here is today's update for the <b>central admissions desk</b>, {DAY.strftime('%A')}, {dtext}.</p>
<p>{summary}</p>
{tiles}{table}
<p style="color:#6b7280;font-size:12px;margin-top:14px">Calls between 9 am and 7 pm, incoming + outgoing. Parents reached = answered calls. Follow-ups pending = open CRM follow-up tasks due today or earlier.
Enrolments = blocking fee paid or enrolled across all schools; "so far" counts the whole admissions season.</p>
<p>More detail, including school teams, is on the <a href="https://gemseducationindia.github.io/gems-team-productivity/" style="color:{colour}">team productivity dashboard</a>.</p>
<p>Best regards,<br>Admissions Desk<br><span style="color:#6b7280">GEMS Education India</span></p></div>"""
out = os.path.join(tempfile.gettempdir(), "central.html")
open(out, "w").write(html); print("wrote", out, "for", D)

if SEND:
    if not FORCE and t["dials"] == 0 and not vb["team"] and not vd["team"]:
        # an all-zero day means a holiday, a broken data pull or a wrong date: never mail zeros to the team
        print(f"::warning::No calls or visits for {D}, not sending an all-zero email"); sys.exit(0)
    to = os.environ.get("TT_TO", "")
    if not to: sys.exit("TT_TO is not set")
    subject = f"Central Admissions Team: Daily Summary, {DAY.day} {DAY.strftime('%b %Y')}"
    subject = os.environ.get("TT_SUBJECT_PREFIX", "") + subject   # "TEST - " for a test send (never trips the guard below)
    # send once a day at most: skip if today's email already exists in the CRM (another run or a manual send)
    if not FORCE and get("Communication", ["name"], [["subject", "=", subject], ["sent_or_received", "=", "Sent"]]):
        print("already sent today, skipping:", subject); sys.exit(0)
    # The CRM silently drops CC addresses of users whose "Send Notifications For Email Threads" is off (18 Nov: Jay's copy
    # was lost this way), but never drops To addresses. So any such CC address is moved to To.
    # TT_CC_EXTRA (set in the workflow file) adds CC addresses without changing the TT_CC secret
    # TT_CC_EXCLUDE (workflow file) takes addresses off without editing the secret (Jay, 15 Dec 2026: himself)
    skip = {e.strip().lower() for e in (to + "," + os.environ.get("TT_CC_EXCLUDE", "")).split(",") if e.strip()}
    cc = list(dict.fromkeys(e.strip() for e in (os.environ.get("TT_CC", "") + "," + os.environ.get("TT_CC_EXTRA", "")).split(",")
                            if e.strip() and e.strip().lower() not in skip))
    muted = {u["email"] for u in get("User", ["email"], [["email", "in", cc], ["thread_notify", "=", 0]])} if cc else set()
    if muted:
        print("moving to To (thread notifications off):", ", ".join(sorted(muted)))
        to = ",".join([to] + sorted(muted)); cc = [e for e in cc if e not in muted]
    data = urllib.parse.urlencode({"recipients": to, "cc": ",".join(cc), "subject": subject,
                                   "content": html, "send_email": 1, "sender": os.environ.get("TT_FROM", "admissiondesk@gemsedu.in")}).encode()
    req = urllib.request.Request(f"{HOST}/api/method/frappe.core.doctype.communication.email.make", data=data,
                                 headers={"Authorization": AUTH, "Content-Type": "application/x-www-form-urlencoded"})
    with urllib.request.urlopen(req, timeout=120) as r: msg = json.load(r).get("message") or {}
    print("sent", msg)
    if isinstance(msg, dict) and msg.get("emails_not_sent_to"):
        # the email went out, but someone was left off: fail the run so it shows red (a rerun skips, as the email exists)
        print(f"::error::Email sent, but the CRM did not send it to: {msg['emails_not_sent_to']}"); sys.exit(1)
