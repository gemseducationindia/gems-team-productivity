"""Pull the live CRM and write business.json: the CFO business dashboard (leads, visits, new admissions, capacity, revenue).

Same rules as the Insights Business Dashboard it replaces (frj4ta3uje + driqlh66ug, base query br59hj57ib):
- Leads: not duplicate, campus set (not the India root), no 'test' in the lead name. Dated by creation; grade = grade applied
  ('Not set' when blank).
- Bulk-imported leads (source 'Physical form', or tagged 'Bulk import') are not counted as leads; a visit they book still counts.
- Visit booked = visit_attempts > 0, visit_done_on set, status Visit Scheduled / Visit Done, or converted; dated by the first
  GEMS Visit (created on, or its visit date if earlier), else visit_done_on, else modified. Visit done = visit_done_on set, status Visit Done, or converted; dated by
  visit_done_on, else modified.
- New admission = deal Blocking Fee Paid or Enrolled, not duplicate, no 'test' in name / student / lead name / lost notes.
  Dated by blocking_fee_paid_on, else enrolled_on, else creation. Normal / RTE from admission_type (blank = Normal).
- Revenue = published amount of the deal's Fees rows: application, blocking, tuition and Annual Fee rows always, other extras
  (Prospectus) only when ticked. Discount = their discount_amount. Billing = revenue - discount.
- Capacity and carry forward (current strength) per campus and grade come from the capacities CTE in Insights query
  br59hj57ib, so they are edited in one place and both dashboards agree.
- Deals in ESTIMATES (no fee grid for their grade yet) use estimated fees; the dashboard marks billing that includes them with *.
- Pipeline (Jay, 16 Nov 2026) = leads whose intent is Hot or Warm (the application's intent once converted, else the lead's),
  not Junk / Lost, not bulk imports, and with no application submitted yet (submitted / fee paid date set, or status
  Application Submitted or any later stage, Waitlisted, Withdrawn or Rejected). Dated by enquiry date, like Total Leads.
- Applications (Jay, 16 Nov 2026; was In Waitlists) = applications submitted or further (submitted / fee paid date set, or
  status Application Submitted / Application Fee Paid / Documents Submitted / Admission Letter Released / Waitlisted) and not
  yet a new admission, withdrawn or rejected; same exclusions as new admissions. So Warm, Hot, Applications and Enrolled
  never overlap. Dated by application_submitted_on, else application_fee_paid_on, else the application's creation.
- GMS Raipur is left out.
CRM datetimes are stored in IST, so their date part is the IST date.

Env: CRM_TOKEN ("key:secret"), or FRAPPE_API_KEY + FRAPPE_API_SECRET.
"""
import json, os, re, sys, time, urllib.parse, urllib.request
from datetime import datetime, timedelta, timezone

HOST = "https://gemseducation.m.frappe.cloud"
TOKEN = (os.environ.get("CRM_TOKEN") or f"{os.environ['FRAPPE_API_KEY']}:{os.environ['FRAPPE_API_SECRET']}").strip()
AUTH = {"Authorization": TOKEN if TOKEN.startswith("token ") else f"token {TOKEN}"}
IST = timezone(timedelta(hours=5, minutes=30))

EXCLUDED = {"GEMS Millennium School - Raipur"}
CAP_QUERY = "br59hj57ib"
FEES = ["application_fee", "blocking_fee", "tuition", "Annual Fee", "Prospectus"]   # fee types, in the order stored per deal
FEE_ALIASES = {"annual_fee": "Annual Fee", "prospectus_fee": "Prospectus"}   # same fee entered as a built-in charge instead of an extra


def call(path):
    for attempt in range(4):
        try:
            with urllib.request.urlopen(urllib.request.Request(HOST + path, headers=AUTH), timeout=120) as r: return json.load(r)
        except Exception:
            if attempt == 3: raise
            time.sleep(5 * (attempt + 1))


def get(doctype, fields, filters=None):
    out, start = [], 0
    while True:
        q = {"fields": json.dumps(fields), "limit_start": start, "limit_page_length": 5000, "order_by": "name asc"}
        if filters: q["filters"] = json.dumps(filters)
        page = call(f"/api/resource/{urllib.parse.quote(doctype)}?{urllib.parse.urlencode(q)}")["data"]
        out += page
        if len(page) < 5000: return out
        start += 5000


def capacities():
    q = call(f"/api/resource/Insights%20Query%20v3/{CAP_QUERY}")["data"]
    sql = json.loads(q["operations"])[0]["raw_sql"]
    cte = sql[sql.index("WITH cap AS ("):sql.index("),\nt AS")]
    rows = re.findall(r"SELECT\s+'([^']+)'(?:\s+AS territory)?,\s*'([^']+)'(?:\s+AS grade)?,\s*(\d+)(?:\s+AS capacity)?,\s*(\d+)", cte)
    if len(rows) != cte.count("SELECT"): sys.exit(f"capacities: parsed {len(rows)} of {cte.count('SELECT')} rows in {CAP_QUERY}")
    return [(t, g, int(c), int(e)) for t, g, c, e in rows]


day = lambda s: s[:10] if s else None
has_test = lambda *xs: "test" in " ".join(x for x in xs if x is not None).lower()   # CONCAT_WS(' ', ...) LIKE '%test%'
BULK_SOURCES, BULK_TAG = {"Physical form"}, "bulk import"   # same rule as build.py
is_bulk = lambda l: l["source"] in BULK_SOURCES or BULK_TAG in [t.strip().lower() for t in (l["_user_tags"] or "").split(",")]

caps = [r for r in capacities() if r[0] not in EXCLUDED]

first_visit = {}
for v in get("GEMS Visit", ["enquiry", "creation", "scheduled_on"]):
    # booked when created, or on the visit date for a visit entered after the fact (back-filled walk-ins)
    t = min(x for x in (v["creation"], v["scheduled_on"]) if x)
    if v["enquiry"] and (v["enquiry"] not in first_visit or t < first_visit[v["enquiry"]]): first_visit[v["enquiry"]] = t

APPLIED = {"Application Submitted", "Application Fee Paid", "Documents Submitted", "Admission Letter Released", "Waitlisted"}
DONE = {"Blocking Fee Paid", "Enrolled", "Withdrawn", "Rejected"}
PAST_PIPELINE = {"Application Submitted", "Waitlisted", "Application Fee Paid", "Documents Submitted", "Admission Letter Released", "Blocking Fee Paid", "Enrolled", "Withdrawn", "Rejected"}
all_deals = [d for d in get("CRM Deal", ["name", "lead", "territory", "grade_applied", "status", "intent", "is_duplicate", "creation",
                                         "application_submitted_on", "application_fee_paid_on", "student_name", "lead_name", "lost_notes"])
             if not d["is_duplicate"] and not has_test(d["name"], d["student_name"], d["lead_name"], d["lost_notes"])]
deals_of = {}   # lead -> its applications, oldest first
for d in sorted(all_deals, key=lambda d: d["creation"]):
    if d["lead"]: deals_of.setdefault(d["lead"], []).append(d)


def pipeline(l):
    """'H' / 'W' for a Hot / Warm lead still in the pipeline, else None"""
    if l["status"] in ("Junk", "Lost") or is_bulk(l): return None
    ds = deals_of.get(l["name"], [])
    if any(d["application_submitted_on"] or d["application_fee_paid_on"] or d["status"] in PAST_PIPELINE for d in ds): return None
    intent = (ds and ds[-1]["intent"]) or l["intent"]
    return {"Hot": "H", "Warm": "W"}.get(intent)


leads = []
for l in get("CRM Lead", ["name", "territory", "grade_applied", "creation", "modified", "status", "converted", "visit_attempts",
                          "visit_done_on", "is_duplicate", "lead_name", "first_name", "last_name", "source", "_user_tags", "intent"]):
    t = l["territory"]
    if l["is_duplicate"] or not t or t.lower().endswith("india") or t in EXCLUDED or has_test(l["lead_name"], l["first_name"], l["last_name"]): continue
    booked = (l["visit_attempts"] or 0) > 0 or l["visit_done_on"] or l["status"] in ("Visit Scheduled", "Visit Done") or l["converted"]
    done = l["visit_done_on"] or l["status"] == "Visit Done" or l["converted"]
    if is_bulk(l) and not booked: continue
    leads.append([t, l["grade_applied"] or "Not set", None if is_bulk(l) else day(l["creation"]),   # no lead date: not a lead
                  day(first_visit.get(l["name"]) or l["visit_done_on"] or l["modified"]) if booked else None,
                  day(l["visit_done_on"] or l["modified"]) if done else None, pipeline(l)])

fees = {}   # deal -> [[published, discount] per fee type]
q = {"doctype": "GEMS Application Fee", "parent": "CRM Deal", "limit_page_length": 0,
     "fields": json.dumps(["parent", "parentfield", "charge", "extra_fee_type", "taken", "published", "discount_amount"])}
for f in call("/api/method/frappe.client.get_list?" + urllib.parse.urlencode(q))["message"]:
    if f["parentfield"] != "fees" or f["published"] is None: continue
    kind = f["extra_fee_type"] if f["charge"] == "extra" else f["charge"]
    kind = FEE_ALIASES.get(kind, kind)
    if f["charge"] == "extra" and kind != "Annual Fee" and not f["taken"]: continue
    if kind not in FEES: sys.exit(f"unknown fee type {kind!r} on {f['parent']}")
    row = fees.setdefault(f["parent"], [[0, 0] for _ in FEES])[FEES.index(kind)]
    row[0] += f["published"]; row[1] += f["discount_amount"] or 0

# Estimated fees for enrolled deals whose grade has no fee grid yet (Jay, 4 Nov 2026): GMS Kochi 2027-28 plan has no
# Grade 6/7, so tuition uses the plan's highest rate (Grade 5, 1,75,450) as a floor. Used only while the deal has no Fees rows,
# so the estimate drops out by itself once alignd adds the grid. Order = FEES: [published, discount].
ESTIMATES = {
    "CRM-DEAL-2026-00090": [[10000, 10000], [100000, 50000], [175450, 0], [25000, 0], [0, 0]],   # Rebecca Ann Jacob, Grade 6
    "CRM-DEAL-2026-00091": [[10000, 10000], [100000, 0], [175450, 0], [25000, 0], [0, 0]],       # Dev Ranjith, Grade 7
}
estimated = {k for k in ESTIMATES if k not in fees}   # shown with an asterisk on the dashboard
for k, v in ESTIMATES.items(): fees.setdefault(k, v)

deals = []
for d in get("CRM Deal", ["name", "territory", "grade_applied", "admission_type", "status", "is_duplicate", "creation",
                          "blocking_fee_paid_on", "enrolled_on", "student_name", "lead_name", "lost_notes", "curriculum"],
             [["status", "in", ["Blocking Fee Paid", "Enrolled"]]]):
    if not d["territory"]: sys.exit(f"{d['name']} is a new admission with no campus")
    if d["is_duplicate"] or d["territory"] in EXCLUDED or has_test(d["name"], d["student_name"], d["lead_name"], d["lost_notes"]): continue
    deals.append([d["territory"], d["grade_applied"] or "Not set", d["admission_type"] or "Normal",
                  day(d["blocking_fee_paid_on"] or d["enrolled_on"] or d["creation"]), fees.get(d["name"], [[0, 0] for _ in FEES])]
                 + [1 if d["name"] in estimated else 0, d["curriculum"] or "Not set"])   # 1 = fees are an estimate; board (curriculum)

wait = [[d["territory"], d["grade_applied"] or "Not set", day(d["application_submitted_on"] or d["application_fee_paid_on"] or d["creation"])]
        for d in all_deals if (d["application_submitted_on"] or d["application_fee_paid_on"] or d["status"] in APPLIED) and d["status"] not in DONE
        and d["territory"] and d["territory"] not in EXCLUDED]

# compact: campuses and grades as indexes
campuses = sorted({r[0] for r in caps} | {r[0] for r in leads} | {r[0] for r in deals} | {r[0] for r in wait})
GRADES = ["Pre-Kindergarten", "Nursery", "Junior KG", "Senior KG"] + [f"Grade {n}" for n in range(1, 13)] + ["Not set"]
grades = GRADES + sorted({r[1] for r in leads + deals + wait} - set(GRADES))
BOARDS = ["CBSE", "ICSE", "Cambridge IGCSE", "IB", "Montessori"]
boards = [b for b in BOARDS if any(r[-1] == b for r in deals)] + sorted({r[-1] for r in deals} - set(BOARDS) - {"Not set"}) + ["Not set"]
ci, gi, bi = campuses.index, grades.index, boards.index
now = datetime.now(IST)
out = {"generated": now.strftime("%Y-%m-%dT%H:%M"), "today": now.strftime("%Y-%m-%d"), "campuses": campuses, "grades": grades, "fees": FEES, "boards": boards,
       "cap": [[ci(t), gi(g), c, e] for t, g, c, e in caps],
       "leads": [[ci(t), gi(g), a, b, c, p] for t, g, a, b, c, p in leads],
       "wait": [[ci(t), gi(g), d] for t, g, d in wait],
       "deals": [[ci(t), gi(g), *r[:-1], bi(r[-1])] for t, g, *r in deals]}   # last item = index into boards
# 2027-28 admission targets (targets.json): annual target per campus + monthly phasing; edit that file to change them
T = json.load(open(os.path.join(os.path.dirname(os.path.abspath(__file__)), "targets.json")))
if sum(T["phasing"].values()) != 100: sys.exit("targets.json: phasing must add to 100")
for t in T["targets"]:
    if t not in campuses: sys.exit(f"targets.json: {t} is not a Business tab campus")
out["phase"] = sorted(T["phasing"].items())
out["tgt"] = [[ci(t), n] for t, n in T["targets"].items()]
json.dump(out, open(sys.argv[1] if len(sys.argv) > 1 else "business.json", "w"), separators=(",", ":"))
rev = sum(p for d in deals for p, _ in d[4]); disc = sum(x for d in deals for _, x in d[4])
print(f"business: {sum(1 for r in leads if r[2])} leads, {sum(1 for r in leads if r[5] == 'H')} hot + {sum(1 for r in leads if r[5] == 'W')} warm in pipeline, {len(wait)} applications, {len(deals)} new admissions, revenue {rev:,.0f}, discount {disc:,.0f}, billing {rev - disc:,.0f}")
