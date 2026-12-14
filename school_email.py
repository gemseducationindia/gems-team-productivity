"""Daily school admissions team calling emails, one per school team, from the live CRM. Same counting rules as the
productivity dashboard (build.py) and the central desk email (central_email.py).

Usage: python3 school_email.py [YYYY-MM-DD] [--send] [--force] [--team KEY] [--test-to EMAIL]
  date defaults to today IST; without --send it only writes school-<team>.html files.
  --send       sends each team's email once a day (skips a team whose email for that day was already sent).
  --force      sends even outside the window / when already sent / on an all-zero day.
  --team KEY   only that team (key from the teams file).
  --test-to X  sends every team's email to X only, no CC, subject starts "TEST - " (never trips the once-a-day guard).

Teams and recipients are NOT in this public repo: they come from the private CRM file /private/files/school_email_teams.json
(read with CRM_TOKEN), shaped {"<key>": {"label": "...", "campuses": ["<CRM Territory>", ...], "to": [...], "cc": [...]}}.

Per counsellor (school users with a campus permission and the Sales User role; managers and principals are left out):
- First / last call: earliest and latest Exotel call (incoming or outgoing) that day, IST.
- Calls: incoming + outgoing Exotel call logs that day (whole day), as on the dashboard. Connected = Completed with talk time.
- Follow-ups done = CRM Tasks assigned to them marked Done that day. Follow-ups pending = their open CRM Tasks
  (not Done / Canceled) due that day or earlier, or with no due date (the CRM's own visit reminders have none).
- Visits booked / done: the dashboard's school visit rules (build.py), for that day and for the month so far.
- Untouched leads: leads they own that are New and were never called (dashboard rule), right now.
Only sends Mon-Sat 7-10 pm IST, never on Sundays, never an all-zero team day (unless --force).
Sent Mon-Sat by .github/workflows/school-email.yml, started at 7:35 pm IST by the CRM scheduler.
"""
import json, os, subprocess, sys, tempfile, urllib.parse, urllib.request
from collections import defaultdict
from datetime import datetime, timedelta, timezone, date

HOST = "https://gemseducation.m.frappe.cloud"
TOKEN = (os.environ.get("CRM_TOKEN") or f"{os.environ['FRAPPE_API_KEY']}:{os.environ['FRAPPE_API_SECRET']}").strip()
AUTH = TOKEN if TOKEN.startswith("token ") else f"token {TOKEN}"
IST = timezone(timedelta(hours=5, minutes=30))
argv = sys.argv[1:]
opt = lambda k: argv[argv.index(k) + 1] if k in argv and argv.index(k) + 1 < len(argv) else None
TEAM, TEST_TO = opt("--team"), opt("--test-to")
args = [a for i, a in enumerate(argv) if not a.startswith("--") and (i == 0 or argv[i - 1] not in ("--team", "--test-to"))]
DAY = date.fromisoformat(args[0]) if args else datetime.now(IST).date()
D, M = DAY.isoformat(), DAY.isoformat()[:7]
SEND, FORCE = "--send" in argv or bool(TEST_TO), "--force" in argv or bool(TEST_TO)
if SEND and not FORCE and not args:
    now = datetime.now(IST)
    if now.weekday() == 6 or not (19 <= now.hour < 22):
        print(f"outside the Mon-Sat 7-10 pm IST send window ({now:%a %d %b %H:%M} IST), not sending"); sys.exit(0)
if SEND and not FORCE and DAY.weekday() == 6:
    print(f"{D} is a Sunday, no email on Sundays"); sys.exit(0)


def call(url, data=None):
    req = urllib.request.Request(url, data=data, headers={"Authorization": AUTH, **({"Content-Type": "application/x-www-form-urlencoded"} if data else {})})
    with urllib.request.urlopen(req, timeout=120) as r: return r.read()


def get(doctype, fields, filters):
    q = {"fields": json.dumps(fields), "filters": json.dumps(filters), "limit_page_length": 0}
    return json.loads(call(f"{HOST}/api/resource/{urllib.parse.quote(doctype)}?{urllib.parse.urlencode(q)}"))["data"]


TEAMS = json.load(open(os.environ["SCHOOL_TEAMS_FILE"])) if os.environ.get("SCHOOL_TEAMS_FILE") else json.loads(call(f"{HOST}/private/files/school_email_teams.json"))
if TEAM: TEAMS = {TEAM: TEAMS[TEAM]}

# dashboard data (people, calls per day, visits, lead books) so the numbers tally with the productivity report
BUILD = os.environ.get("BUILD_PY", os.path.join(os.path.dirname(os.path.abspath(__file__)), "build.py"))
tmp = os.path.join(tempfile.mkdtemp(), "p.json")
subprocess.run([sys.executable, BUILD, tmp], check=True, stdout=subprocess.DEVNULL)
P = json.load(open(tmp))
campuses = P["campuses"]

users = get("User", ["name", "full_name", "roles.role"], [["enabled", "=", 1]])
roles, full = defaultdict(set), {}
for u in users: roles[u["name"]].add(u.get("role")); full[u["name"]] = u["full_name"] or u["name"]
perms = get("User Permission", ["user", "for_value"], [["allow", "=", "CRM Territory"]])
# counsellors = Sales User role (Sonali has Sales User + Sales Manager and takes leads, so she is in; Dip, Shivam, principals are not)
counsellor = lambda u: u in roles and "Sales User" in roles[u] and not roles[u] & {"GEMS Central Counsellor", "System Manager"}

# person index in build.py's people list: (first name, campus)
pidx = {(p["n"], campuses[p["c"]]): i for i, p in enumerate(P["people"]) if p["t"] == "s" and not p.get("x")}

calls = get("CRM Call Log", ["type", "caller", "receiver", "start_time", "creation"],
            [["telephony_medium", "=", "Exotel"], ["start_time", ">=", f"{D} 00:00:00"], ["start_time", "<=", f"{D} 23:59:59"]])
first_last = defaultdict(list)
for c in calls:
    who = c["caller"] if c["type"] == "Outgoing" else c["receiver"]
    if who: first_last[who].append((c["start_time"] or c["creation"])[11:16])

tasks = get("CRM Task", ["assigned_to", "status", "due_date", "modified"], [["assigned_to", "is", "set"]])
fu_done, fu_pending = defaultdict(int), defaultdict(int)
for t in tasks:
    if t["status"] == "Done" and (t["modified"] or "")[:10] == D: fu_done[t["assigned_to"]] += 1
    elif t["status"] not in ("Done", "Canceled") and (not t["due_date"] or t["due_date"][:10] <= D): fu_pending[t["assigned_to"]] += 1

def hm(sec):
    m = round(sec / 60)
    return f"{m // 60}h {m % 60:02d}m" if m >= 60 else f"{m}m"
pct = lambda a, b: f"{a / b * 100:.0f}%" if b else "–"
t12 = lambda s: datetime.strptime(s, "%H:%M").strftime("%-I:%M %p") if s else "–"
BRAND = {"GEMS Millennium School": "#751e2e", "GEMS School of Excellence": "#1b2a5c", "GEMS Modern Academy": "#a07c2c"}


def stats(ids):
    """today + month-to-date numbers for a set of build.py person indices"""
    s = {"in": 0, "out": 0, "dials": 0, "conn": 0, "tt": 0, "nums": set(), "m_dials": 0, "m_conn": 0, "m_tt": 0,
         "vb": 0, "vd": 0, "m_vb": 0, "m_vd": 0, "untouched": 0}
    for d, p, dials, conn, talk, nums, inc, intalk in P["days"]:
        if p not in ids: continue
        if d == D: s["dials"] += dials; s["conn"] += conn; s["tt"] += talk; s["in"] += inc; s["out"] += dials - inc; s["nums"] |= set(nums)
        if d[:7] == M and d <= D: s["m_dials"] += dials; s["m_conn"] += conn; s["m_tt"] += talk
    seen = set()
    for i, (sched, done, owners) in enumerate(P["svis"]):
        if not ids & set(owners) or i in seen: continue
        seen.add(i)
        s["vb"] += sched == D; s["vd"] += done == D
        s["m_vb"] += bool(sched and sched[:7] == M and sched <= D); s["m_vd"] += bool(done and done[:7] == M and done <= D)
    s["untouched"] = sum(1 for st, owners, flags in P["sbook"] if flags & 2 and ids & set(owners))
    return s


def section(team, cs):
    """rows (counsellors + total) for the campuses cs"""
    members = sorted({(p["user"], p["for_value"]) for p in perms if p["for_value"] in cs and counsellor(p["user"])},
                     key=lambda x: (cs.index(x[1]), full[x[0]]))
    rows = []
    for u, c in members:
        i = pidx.get((full[u].split(" ")[0], c))
        s = stats({i} if i is not None else set())
        times = sorted(first_last.get(u, []))
        s.update(first=times[0] if times else None, last=times[-1] if times else None, fd=fu_done[u], fp=fu_pending[u])
        rows.append((full[u] + (f" ({c.split(' - ')[-1]})" if len(cs) > 1 else ""), s))
    ids = {pidx[(full[u].split(" ")[0], c)] for u, c in members if (full[u].split(" ")[0], c) in pidx}
    T = stats(ids)
    allt = sorted(t for u, _ in members for t in first_last.get(u, []))
    T.update(first=allt[0] if allt else None, last=allt[-1] if allt else None,
             fd=sum(fu_done[u] for u, _ in members), fp=sum(fu_pending[u] for u, _ in members))
    rows.sort(key=lambda r: -r[1]["dials"])
    return rows + [("Team total", T)], T, len(members)


SHORT = lambda c: c.replace("GEMS Millennium School - ", "GMS ").replace("GEMS School of Excellence - ", "GSE ").replace("GEMS Modern Academy - ", "GMA ")
for key, team in TEAMS.items():
    # "split": one table pair per campus in the same email (schools with no manager, collated for Mayur)
    secs = [[c] for c in team["campuses"]] if team.get("split") else [team["campuses"]]
    built = [(cs, *section(team, cs)) for cs in secs]
    T = {}
    T.update(first=min((b[2]["first"] for b in built if b[2]["first"]), default=None),
             last=max((b[2]["last"] for b in built if b[2]["last"]), default=None),
             fd=sum(b[2]["fd"] for b in built), fp=sum(b[2]["fp"] for b in built))
    T["in"], T["out"], T["dials"], T["conn"], T["tt"] = (sum(b[2][k] for b in built) for k in ("in", "out", "dials", "conn", "tt"))
    T["nums"] = set().union(*[b[2]["nums"] for b in built]); T["vb"] = sum(b[2]["vb"] for b in built); T["vd"] = sum(b[2]["vd"] for b in built)
    nmem = sum(b[3] for b in built)

    def table(cols, rows, colour):
        cell = 'padding:8px 9px;border-bottom:1px solid #e5e7eb;text-align:right;white-space:nowrap'
        head = (f'<tr style="background:{colour};color:#ffffff"><th style="padding:8px 9px;text-align:left;font-weight:600">Counsellor</th>'
                + "".join(f'<th style="padding:8px 9px;text-align:right;font-weight:600;vertical-align:bottom">{l}</th>' for l, _ in cols) + "</tr>")
        body = ""
        for n, s in rows:
            tot = n == "Team total"; w = "font-weight:700;" if tot else ""
            body += (f'<tr style="background:{"#f3f4f6" if tot else "#ffffff"}"><td style="padding:8px 9px;border-bottom:1px solid #e5e7eb;text-align:left;white-space:nowrap;{w}">{n}</td>'
                     + "".join(f'<td style="{cell};{w}">{fn(s)}</td>' for _, fn in cols) + "</tr>")
        return f'<table style="border-collapse:collapse;font-size:13px;width:100%;max-width:1100px">{head}{body}</table>'
    today_cols = [("First call", lambda s: t12(s["first"])), ("Last call", lambda s: t12(s["last"])),
                  ("Incoming calls", lambda s: str(s["in"])), ("Outbound dials", lambda s: str(s["out"])),
                  ("Total calls", lambda s: str(s["dials"])), ("Connected", lambda s: str(s["conn"])),
                  ("Not connected", lambda s: str(s["dials"] - s["conn"])), ("Talk time", lambda s: hm(s["tt"])),
                  ("Unique leads", lambda s: str(len(s["nums"]))), ("Follow-ups done", lambda s: str(s["fd"])),
                  ("Follow-ups pending", lambda s: str(s["fp"])), ("Visits booked", lambda s: str(s["vb"])),
                  ("Visits done", lambda s: str(s["vd"]))]
    month_cols = [("Total calls", lambda s: str(s["m_dials"])), ("Connect %", lambda s: pct(s["m_conn"], s["m_dials"])),
                  ("Talk time", lambda s: hm(s["m_tt"])), ("Visits booked", lambda s: str(s["m_vb"])),
                  ("Visits done", lambda s: str(s["m_vd"])), ("Untouched leads now", lambda s: str(s["untouched"]))]
    blocks = ""
    for cs, rows, _, _ in built:
        colour = next((v for k, v in BRAND.items() if cs[0].startswith(k)), "#1b2a5c")
        title = f"{SHORT(cs[0])}: " if team.get("split") else ""
        blocks += (f'<p style="margin:18px 0 6px"><b>{title}Today, counsellor-wise</b></p>{table(today_cols, rows, colour)}'
                   f'<p style="margin:14px 0 6px"><b>{title}Progress this month (1 {DAY.strftime("%b")} to {DAY.day} {DAY.strftime("%b")})</b></p>{table(month_cols, rows, colour)}')
    colour = next((v for k, v in BRAND.items() if team["campuses"][0].startswith(k)), "#1b2a5c")
    dtext = f"{DAY.day} {DAY.strftime('%B %Y')}"
    window = f"The team was on calls from <b>{t12(T['first'])}</b> to <b>{t12(T['last'])}</b>, handling" if T["first"] else "The team logged no calls, handling"
    summary = (f"{window} <b>{T['dials']} calls</b> (<b>{T['in']}</b> incoming, <b>{T['out']}</b> outbound) "
               f"across <b>{len(T['nums'])} unique leads</b>: <b>{T['conn']}</b> connected and <b>{T['dials'] - T['conn']}</b> not connected, "
               f"with <b>{hm(T['tt'])}</b> of talk time. <b>{T['fd']}</b> follow-up{'s were' if T['fd'] != 1 else ' was'} completed and "
               f"<b>{T['fp']}</b> {'are' if T['fp'] != 1 else 'is'} pending. <b>{T['vb']}</b> visit{'s were' if T['vb'] != 1 else ' was'} booked and "
               f"<b>{T['vd']}</b> completed.")
    html = f"""<div style="font-family:Segoe UI,Arial,sans-serif;color:#111827;font-size:14px;line-height:1.55">
<p>Dear Team,</p>
<p>Please find below the {team['label']} admissions team's daily calling summary for <b>{DAY.strftime('%A')}, {dtext}</b>.</p>
<p>{summary}</p>
{blocks}
<p style="color:#6b7280;font-size:12px">Calls are incoming + outgoing. Follow-ups pending = open CRM tasks due today or earlier.</p>
<p>The detailed view is available on the <a href="https://gemseducationindia.github.io/gems-team-productivity/" style="color:{colour}">team productivity dashboard</a>.</p>
<p>Best regards,<br>Admissions Desk<br><span style="color:#6b7280">GEMS Education India</span></p></div>"""
    out = os.path.join(tempfile.gettempdir(), f"school-{key}.html")
    open(out, "w").write(html); print("wrote", out, "for", D, f"({nmem} counsellors, {T['dials']} calls)")

    if not SEND: continue
    if not FORCE and T["dials"] == 0 and not T["vb"] and not T["vd"]:
        print(f"::warning::{key}: no calls or visits for {D}, not sending an all-zero email"); continue
    subject = f"{team['label']} Admissions Team: Daily Calling Summary, {DAY.day} {DAY.strftime('%b %Y')}"
    if TEST_TO: to, cc, subject = [TEST_TO], [], "TEST - " + subject
    else: to, cc = list(team["to"]), [e for e in team.get("cc", []) if e.lower() not in {t.lower() for t in team["to"]}]
    if not TEST_TO and not FORCE and get("Communication", ["name"], [["subject", "=", subject], ["sent_or_received", "=", "Sent"]]):
        print(f"{key}: already sent, skipping: {subject}"); continue
    # the CRM silently drops CC addresses of users with "Send Notifications For Email Threads" off (18 Nov), never To: move them
    muted = {u["email"] for u in get("User", ["email"], [["email", "in", cc], ["thread_notify", "=", 0]])} if cc else set()
    if muted: to += sorted(muted); cc = [e for e in cc if e not in muted]
    data = urllib.parse.urlencode({"recipients": ",".join(to), "cc": ",".join(cc), "subject": subject, "content": html,
                                   "send_email": 1, "sender": os.environ.get("TT_FROM", "admissiondesk@gemsedu.in")}).encode()
    msg = json.loads(call(f"{HOST}/api/method/frappe.core.doctype.communication.email.make", data)).get("message") or {}
    print(f"{key}: sent", msg)
    if isinstance(msg, dict) and msg.get("emails_not_sent_to"):
        print(f"::error::{key}: email sent, but the CRM did not send it to: {msg['emails_not_sent_to']}"); FAILED = True

if globals().get("FAILED"): sys.exit(1)
