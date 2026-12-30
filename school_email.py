"""Daily school admissions team calling emails, one per school team, from the live CRM. Same counting rules as the
productivity dashboard (build.py) and the central desk email (central_email.py).

Usage: python3 school_email.py [YYYY-MM-DD] [--send] [--force] [--team KEY] [--test-to EMAIL] [--slot HH:MM|auto]
  date defaults to today IST; without --send it only writes school-<team>.html files.
  --send       sends each team's email once a day (skips a team whose email for that day was already sent).
  --force      sends even outside the window / when already sent.
  --team KEY   only that team (key from the teams file).
  --test-to X  sends every team's email to X only, no CC, subject starts "TEST - " (never trips the once-a-day guard).
  --slot S     intraday progress email (Jay, 24 Dec 2026): same email, the day so far, at 10:00, 11:00, 13:00, 15:00, 16:00 IST.
               auto = latest slot that has begun. Sends each slot once a day, only Mon-Sat, only within 90 min of the slot.
               Recipients come from /private/files/school_intraday_teams.json (same shape as the evening file).

Teams and recipients are NOT in this public repo: they come from the private CRM file /private/files/school_email_teams.json
(read with CRM_TOKEN), shaped {"<key>": {"label": "...", "campuses": ["<CRM Territory>", ...], "to": [...], "cc": [...]}}.

Format (Mayur, 14 Dec 2026: written for the whole school, leadership + counsellors): headline tiles, a short summary and one
counsellor table for the day. Per counsellor (school users with a campus permission and the Sales User role; managers and
principals are left out):
- Calling hours: earliest and latest Exotel call (incoming or outgoing) that day, IST.
- Calls: incoming + outgoing Exotel call logs that day (whole day), as on the dashboard. Parents reached = Completed with talk time.
- Visits booked / done: the dashboard's school visit rules (build.py), for that day.
- Enrolments: Business tab new-admission rule (blocking fee paid or enrolled), per deal owner for the day; the school's
  tiles also show the month so far and the whole season so far.
Only sends Mon-Sat 7-10 pm IST, never on Sundays (unless --force). All-zero days are sent too (Jay, 18 Dec).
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
args = [a for i, a in enumerate(argv) if not a.startswith("--") and (i == 0 or argv[i - 1] not in ("--team", "--test-to", "--slot"))]
DAY = date.fromisoformat(args[0]) if args else datetime.now(IST).date()
D, M = DAY.isoformat(), DAY.isoformat()[:7]
SEND, FORCE = "--send" in argv or bool(TEST_TO), "--force" in argv or bool(TEST_TO)
SLOTS = ["10:00", "11:00", "13:00", "15:00", "16:00"]
SLOT, NOW = opt("--slot"), datetime.now(IST)
if SLOT == "auto": SLOT = max((x for x in SLOTS if x <= f"{NOW:%H:%M}"), default=SLOTS[0])
if SLOT and SLOT not in SLOTS: sys.exit(f"--slot must be auto or one of {', '.join(SLOTS)}")
if SLOT and SEND and not FORCE:
    start = datetime.combine(NOW.date(), datetime.strptime(SLOT, "%H:%M").time(), IST)
    if args or NOW.weekday() == 6 or not (start <= NOW < start + timedelta(minutes=90)):
        print(f"outside the {SLOT} send window ({NOW:%a %d %b %H:%M} IST), not sending"); sys.exit(0)
if SEND and not FORCE and not args and not SLOT:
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


TEAMS_FILE = "school_intraday_teams.json" if SLOT else "school_email_teams.json"
TEAMS = json.load(open(os.environ["SCHOOL_TEAMS_FILE"])) if os.environ.get("SCHOOL_TEAMS_FILE") else json.loads(call(f"{HOST}/private/files/{TEAMS_FILE}"))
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

def hm(sec):
    m = round(sec / 60)
    return f"{m // 60}h {m % 60:02d}m" if m >= 60 else f"{m}m"
pct = lambda a, b: f"{a / b * 100:.0f}%" if b else "–"
t12 = lambda s: datetime.strptime(s, "%H:%M").strftime("%-I:%M %p") if s else "–"
BRAND = {"GEMS Millennium School": "#751e2e", "GEMS School of Excellence": "#1b2a5c", "GEMS Modern Academy": "#a07c2c"}


# Enrolments (Mayur, 14 Dec): the Business tab's "new admission" rule (business.py): deal Blocking Fee Paid or Enrolled, not a
# duplicate or test, dated by blocking_fee_paid_on, else enrolled_on, else creation. Credited to the campus, and to the deal owner.
has_test = lambda *xs: "test" in " ".join(x for x in xs if x is not None).lower()
ENROL = [(d["territory"], d["deal_owner"], (d["blocking_fee_paid_on"] or d["enrolled_on"] or d["creation"])[:10])
         for d in get("CRM Deal", ["name", "territory", "deal_owner", "is_duplicate", "creation", "blocking_fee_paid_on", "enrolled_on",
                                   "student_name", "lead_name", "lost_notes"], [["status", "in", ["Blocking Fee Paid", "Enrolled"]]])
         if not d["is_duplicate"] and not has_test(d["name"], d["student_name"], d["lead_name"], d["lost_notes"])]


def stats(ids, users, cs, own=False):
    """today's numbers for build.py person indices ids / CRM users / campuses cs"""
    s = {"dials": 0, "conn": 0, "tt": 0, "vb": 0, "vd": 0}
    for d, p, dials, conn, talk, nums, inc, intalk in P["days"]:
        if p in ids and d == D: s["dials"] += dials; s["conn"] += conn; s["tt"] += talk
    for sched, done, owners in P["svis"]:
        if ids & set(owners): s["vb"] += sched == D; s["vd"] += done == D
    times = sorted(t for u in users for t in first_last.get(u, []))
    s.update(first=times[0] if times else None, last=times[-1] if times else None,
             en=sum(1 for c, o, d in ENROL if c in cs and d == D and (o in users or not own)),
             en_m=sum(1 for c, o, d in ENROL if c in cs and d[:7] == M and d <= D), en_t=sum(1 for c, o, d in ENROL if c in cs and d <= D))
    return s


def section(cs):
    """counsellor rows + school total for the campuses cs"""
    members = sorted({(p["user"], p["for_value"]) for p in perms if p["for_value"] in cs and counsellor(p["user"])},
                     key=lambda x: (cs.index(x[1]), full[x[0]]))
    key = lambda u, c: (full[u].split(" ")[0], c)
    rows = [(full[u] + (f" ({c.split(' - ')[-1]})" if len(cs) > 1 else ""), stats({pidx[key(u, c)]} if key(u, c) in pidx else set(), [u], [c], own=True))
            for u, c in members]
    rows.sort(key=lambda r: -r[1]["dials"])
    T = stats({pidx[key(u, c)] for u, c in members if key(u, c) in pidx}, [u for u, _ in members], cs)
    return rows, T, len(members)


SHORT = lambda c: c.replace("GEMS Millennium School - ", "GMS ").replace("GEMS School of Excellence - ", "GSE ").replace("GEMS Modern Academy - ", "GMA ")
plural = lambda n, w: f"{n} {w}{'' if n == 1 else 's'}"
COLS = [("Calling hours", lambda s: f"{t12(s['first'])} – {t12(s['last'])}" if s["first"] else "No calls"),
        ("Calls", lambda s: str(s["dials"])), ("Parents reached", lambda s: str(s["conn"])), ("Talk time", lambda s: hm(s["tt"])),
        ("Visits booked", lambda s: str(s["vb"])), ("Visits done", lambda s: str(s["vd"])), ("Enrolments", lambda s: str(s["en"]))]


def table(rows, T, colour):
    th = 'padding:9px 10px;font-weight:600;vertical-align:bottom'
    td = 'padding:9px 10px;border-bottom:1px solid #e5e7eb;white-space:nowrap'
    head = (f'<tr style="background:{colour};color:#ffffff"><th style="{th};text-align:left">Counsellor</th>'
            + "".join(f'<th style="{th};text-align:{"left" if i == 0 else "right"}">{l}</th>' for i, (l, _) in enumerate(COLS)) + "</tr>")
    body = ""
    for n, s in rows + [("School total", T)]:
        w = "font-weight:700;" if n == "School total" else ""
        body += (f'<tr style="background:{"#f3f4f6" if w else "#ffffff"}"><td style="{td};text-align:left;{w}">{n}</td>'
                 + "".join(f'<td style="{td};text-align:{"left" if i == 0 else "right"};{w}">{fn(s)}</td>' for i, (_, fn) in enumerate(COLS)) + "</tr>")
    return f'<table style="border-collapse:collapse;font-size:13px;width:100%;max-width:1000px">{head}{body}</table>'


def tiles(T, colour):
    items = [("Calls today", T["dials"]), ("Parents reached", T["conn"]), ("Visits booked", T["vb"]), ("Visits done", T["vd"]),
             ("Enrolments today", T["en"]), (f"Enrolments in {DAY.strftime('%B')}", T["en_m"]), ("Enrolments so far", T["en_t"])]
    cells = "".join(f'<td style="padding:10px 12px;border:1px solid #e5e7eb;text-align:center;width:14%">'
                    f'<div style="font-size:22px;font-weight:700;color:{colour}">{v}</div><div style="font-size:12px;color:#4b5563">{l}</div></td>'
                    for l, v in items)
    return f'<table style="border-collapse:collapse;width:100%;max-width:1000px;margin:6px 0 14px"><tr>{cells}</tr></table>'


def blurb(T):
    hours = (f"The team called parents from {t12(T['first'])} to {t12(T['last'])}" if T["first"]
             else "No calls logged yet today" if SLOT else "No calls were logged today")
    calls = f", making {plural(T['dials'], 'call')} and speaking with parents on {T['conn']} of them ({hm(T['tt'])} of talk time)" if T["first"] else ""
    return (f"{hours}{calls}. {plural(T['vb'], 'visit')} booked and {T['vd']} completed. "
            f"Enrolments: {T['en']} today, {T['en_m']} this month, {T['en_t']} so far.")


ASOF = t12(f"{NOW:%H:%M}") if SLOT and not args else t12(SLOT) if SLOT else None
WHEN = f"{DAY.strftime('%A')}, {DAY.day} {DAY.strftime('%B %Y')}"
HEAD = (f"Here is today's admissions progress so far for <b>{{label}}</b>, as of <b>{ASOF}</b>, {WHEN}." if SLOT
        else f"Here is today's admissions update for <b>{{label}}</b>, {WHEN}.")
NEXT = (f"Next update: {t12(SLOTS[SLOTS.index(SLOT) + 1])}; the full-day summary follows at 7:35 PM." if SLOT and SLOT != SLOTS[-1]
        else "The full-day summary follows at 7:35 PM." if SLOT else "")
FAILED = False
for key, team in TEAMS.items():
    secs = [[c] for c in team["campuses"]] if team.get("split") else [team["campuses"]]
    blocks, totals, nmem = "", [], 0
    for cs in secs:
        rows, T, n = section(cs)
        totals.append(T); nmem += n
        colour = next((v for k, v in BRAND.items() if cs[0].startswith(k)), "#1b2a5c")
        title = f'<p style="margin:22px 0 4px;font-size:15px"><b>{SHORT(cs[0])}</b></p><p style="margin:0 0 6px">{blurb(T)}</p>' if team.get("split") else ""
        blocks += title + tiles(T, colour) + table(rows, T, colour)
    colour = next((v for k, v in BRAND.items() if team["campuses"][0].startswith(k)), "#1b2a5c")
    T = totals[0] if len(totals) == 1 else {k: sum(t[k] for t in totals) for k in ("dials", "vb", "vd", "en")}
    intro = "" if team.get("split") else f"<p>{blurb(T)}</p>"
    html = f"""<div style="font-family:Segoe UI,Arial,sans-serif;color:#111827;font-size:14px;line-height:1.55">
<p>Dear All,</p>
<p>{HEAD.format(label=team['label'])}</p>
{intro}{blocks}
<p style="color:#6b7280;font-size:12px;margin-top:14px">Calls = incoming + outgoing. Parents reached = answered calls.
Enrolments = blocking fee paid or enrolled; "so far" counts the whole admissions season.</p>
{f'<p style="color:#6b7280;font-size:12px">{NEXT}</p>' if NEXT else ""}
<p>More detail is on the <a href="https://gemseducationindia.github.io/gems-team-productivity/" style="color:{colour}">team productivity dashboard</a>.</p>
<p>Best regards,<br>Admissions Desk<br><span style="color:#6b7280">GEMS Education India</span></p></div>"""
    out = os.path.join(tempfile.gettempdir(), f"school-{key}.html")
    open(out, "w").write(html); print("wrote", out, "for", D, f"({nmem} counsellors, {T['dials']} calls)")

    if not SEND: continue
    subject = (f"{team['label']} Admissions: {t12(SLOT)} Progress, {DAY.day} {DAY.strftime('%b %Y')}" if SLOT
               else f"{team['label']} Admissions: Daily Update, {DAY.day} {DAY.strftime('%b %Y')}")
    if TEST_TO: to, cc, subject = [TEST_TO], [], "TEST - " + subject
    else: to, cc = list(team["to"]), [e for e in team.get("cc", []) if e.lower() not in {t.lower() for t in team["to"]}]
    if not TEST_TO and not FORCE and get("Communication", ["name"], [["subject", "in", [subject, subject.replace("Admissions: Daily Update", "Admissions Team: Daily Calling Summary")]], ["sent_or_received", "=", "Sent"]]):
        print(f"{key}: already sent, skipping: {subject}"); continue
    # the CRM silently drops CC addresses of users with "Send Notifications For Email Threads" off (18 Nov), never To: move them
    muted = {u["email"] for u in get("User", ["email"], [["email", "in", cc], ["thread_notify", "=", 0]])} if cc else set()
    if muted: to += sorted(muted); cc = [e for e in cc if e not in muted]
    data = urllib.parse.urlencode({"recipients": ",".join(to), "cc": ",".join(cc), "subject": subject, "content": html,
                                   "send_email": 1, "sender": os.environ.get("TT_FROM", "admissiondesk@gemsedu.in")}).encode()
    msg = json.loads(call(f"{HOST}/api/method/frappe.core.doctype.communication.email.make", data)).get("message") or {}
    print(f"{key}: sent", msg.get("name") if isinstance(msg, dict) else "")   # never print an address, run logs are public
    if isinstance(msg, dict) and msg.get("emails_not_sent_to"):
        print(f"::error::{key}: email sent, but the CRM did not send it to everyone: check the delivery status of {msg.get('name')} in the CRM"); FAILED = True

if FAILED: sys.exit(1)
