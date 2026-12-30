"""Predictive admissions model: pull the live CRM, learn what moves a family through the funnel, and write predict.json
(the Predictive model page, predict/, admin logins only).

    python predict.py business.json predict.json

Three models, re-trained from scratch on every refresh (L2 logistic regression, numpy only):
- Book:  enquiry -> visit booked within 30 days. Trained on real enquiries (no bulk imports) at least 30 days old.
- Show:  visit booked -> family attended. Trained on GEMS Visits whose date has passed. Attended = visit Done, or the lead has
         visit_done_on within a day of the visit. A past visit still 'Scheduled' (never marked) has no known outcome: it is left
         out and reported as stale. Visits entered on the day or after it (back-filled walk-ins) are not bookings and are left out.
- Admit: visit attended -> new admission (deal Blocking Fee Paid / Enrolled). Trained on leads whose first attended visit is at
         least 21 days old.
Each model is checked on a 25% hold-out (AUC) before its numbers are used. Factor effects are shown as lift: the average
predicted chance with the factor set, divided by the average with the reference level, holding everything else as it is.

Forecast to the season end (SEASON_END) per campus = admissions so far + expected admissions from every open lead (its chance
of booking x showing x admitting, from the stage it is at now) + expected admissions from enquiries still to come (last 28 days'
weekly enquiry rate x weeks left x the recent cohort's average chance). The range is the 10th-90th percentile of 4,000
simulations. Same lead, visit and admission rules as the Business tab (business.py); bulk imports are not enquiries.

Env: CRM_TOKEN ("key:secret"), or FRAPPE_API_KEY + FRAPPE_API_SECRET. PREDICT_RAW=file.json reuses a saved pull (testing).
"""
import json, os, sys, time, urllib.parse, urllib.request
from collections import Counter, defaultdict
from datetime import datetime, timedelta, timezone

import numpy as np

HOST = "https://gemseducation.m.frappe.cloud"
IST = timezone(timedelta(hours=5, minutes=30))
EXCLUDED = {"GEMS Millennium School - Raipur"}
SEASON_END = "2027-04-30"   # last month of the targets phasing (targets.py)
BOOK_DAYS, ADMIT_DAYS = 30, 21
REBOOK = (0.25, 0.10, 0.03)   # chance a family who missed a visit books and comes again: missed within 30 / 60 / older days
SPREAD = 0.20                  # forecast range: +-20% (1 sd, log scale) on every campus's conversion rates, on top of chance
APPLIED = {"Application Submitted", "Application Fee Paid", "Documents Submitted", "Admission Letter Released", "Waitlisted", "Blocking Fee Paid", "Enrolled"}
ADMITTED = {"Blocking Fee Paid", "Enrolled"}
CRM = HOST + "/crm/leads/"


def pull():
    if os.environ.get("PREDICT_RAW"): return json.load(open(os.environ["PREDICT_RAW"]))
    token = (os.environ.get("CRM_TOKEN") or f"{os.environ['FRAPPE_API_KEY']}:{os.environ['FRAPPE_API_SECRET']}").strip()
    auth = {"Authorization": token if token.startswith("token ") else f"token {token}"}

    def get(dt, fields, filters=None):
        out, s = [], 0
        while True:
            q = {"fields": json.dumps(fields), "limit_start": s, "limit_page_length": 5000, "order_by": "name asc"}
            if filters: q["filters"] = json.dumps(filters)
            for a in range(4):
                try:
                    with urllib.request.urlopen(urllib.request.Request(f"{HOST}/api/resource/{urllib.parse.quote(dt)}?{urllib.parse.urlencode(q)}", headers=auth), timeout=180) as r:
                        page = json.load(r)["data"]; break
                except Exception:
                    if a == 3: raise
                    time.sleep(5 * (a + 1))
            out += page
            if len(page) < 5000: return out
            s += 5000

    return {
        "leads": get("CRM Lead", ["name", "territory", "grade_applied", "creation", "modified", "status", "converted", "visit_attempts", "visit_done_on",
                                  "is_duplicate", "lead_name", "first_name", "last_name", "source", "_user_tags", "lead_owner", "mobile_digits", "desk",
                                  "sibling_in_school", "previous_enquiries"]),
        "deals": get("CRM Deal", ["name", "lead", "territory", "status", "is_duplicate", "creation", "application_submitted_on", "application_fee_paid_on",
                                  "blocking_fee_paid_on", "enrolled_on", "student_name", "lead_name", "lost_notes"]),
        "visits": get("GEMS Visit", ["name", "enquiry", "campus", "creation", "scheduled_on", "status", "attended_on", "outcome"]),
        "calls": get("CRM Call Log", ["type", "from", "to", "status", "duration", "start_time", "creation"], [["telephony_medium", "=", "Exotel"]]),
    }


# ---------------- helpers ----------------
def ts(s):
    return datetime.strptime(s[:19], "%Y-%m-%d %H:%M:%S") if s and len(s) >= 19 else (datetime.strptime(s[:10], "%Y-%m-%d") if s else None)


has_test = lambda *xs: "test" in " ".join(x for x in xs if x).lower()
is_bulk = lambda l: l["source"] == "Physical form" or "bulk import" in [t.strip().lower() for t in (l["_user_tags"] or "").split(",")]
GROUP = {"GEMS Millennium School": "GMS", "GEMS Modern Academy": "GMA", "GEMS School of Excellence": "GSE", "GR8 School": "GR8", "Little GEMS": "Little GEMS"}
SHORT = lambda c: f"{GROUP.get(c.split(' - ')[0], c.split(' - ')[0])} {c.split(' - ')[-1]}" if " - " in c else c


def channel(src):
    s = src or ""
    if s in ("Instagram Ads", "Meta Ads"): return "Meta ads"
    if s == "Google Ads": return "Google ads"
    if s in ("Website Enquiry", "Education Portal", "WhatsApp Enquiry", "Superpower Index"): return "Website / online"
    if s == "Walk-in": return "Walk-in"
    if s == "Inbound Call": return "Inbound call"
    if s in ("Exhibition", "Open House", "School Event", "Residential Communities", "Preschool"): return "Events / activations"
    if "Referral" in s or s == "Sibling / Alumni": return "Referral"
    if s: return "Outdoor / print"
    return "Not set"


def grade_band(g):
    g = g or ""
    if g in ("Pre-Kindergarten", "Nursery", "Junior KG", "Senior KG") or g.startswith(("Pre EY", "EY")): return "Early years"
    if g.startswith("Grade "):
        n = int(g.split()[1]) if g.split()[1].isdigit() else 0
        return "Grades 1-5" if n <= 5 else "Grades 6-8" if n <= 8 else "Grades 9-12"
    return "Grade not set"


def work_minutes(a, b):
    """minutes between a and b that fall in calling hours (9 am-7 pm IST, Mon-Sat): a lead that comes in at night is not late
    if it is dialled first thing next morning"""
    if b <= a: return 0.0
    total, d = 0.0, a.replace(hour=0, minute=0, second=0, microsecond=0)
    while d <= b:
        if d.weekday() < 6:
            lo, hi = max(a, d.replace(hour=9)), min(b, d.replace(hour=19))
            if hi > lo: total += (hi - lo).total_seconds() / 60
        d += timedelta(days=1)
    return total


def speed_bucket(mins):
    if mins is None: return "Never dialled"
    if mins <= 15: return "Dialled in 15 min"
    if mins <= 120: return "Dialled in 2 hours"
    if mins <= 600: return "Dialled same day"
    if mins <= 1800: return "Dialled in 1-3 days"
    return "Dialled after 3 days"


# ---------------- model ----------------
class Logit:
    """L2 logistic regression on one-hot factors (Newton steps). Factors: dict name -> list of levels, first level = reference."""

    def __init__(self, factors, lam=2.0):
        self.factors, self.lam = factors, lam
        self.cols = [(f, lv) for f, lvs in factors.items() for lv in lvs[1:]]

    def X(self, rows):
        idx = {c: i for i, c in enumerate(self.cols)}
        X = np.zeros((len(rows), len(self.cols) + 1)); X[:, -1] = 1
        for r, row in enumerate(rows):
            for f in self.factors:
                j = idx.get((f, row[f]))
                if j is not None: X[r, j] = 1
        return X

    def fit(self, rows, y):
        X, y = self.X(rows), np.asarray(y, float)
        w = np.zeros(X.shape[1]); reg = np.full(X.shape[1], self.lam); reg[-1] = 1e-6
        for _ in range(50):
            p = 1 / (1 + np.exp(-X @ w))
            g = X.T @ (p - y) + reg * w
            H = (X * (p * (1 - p))[:, None]).T @ X + np.diag(reg)
            step = np.linalg.solve(H, g); w -= step
            if np.abs(step).max() < 1e-7: break
        self.w = w
        return self

    def p(self, rows):
        return 1 / (1 + np.exp(-self.X(rows) @ self.w)) if rows else np.zeros(0)

    def lifts(self, rows):
        """per factor level: average chance with every row set to that level / the average chance as things are"""
        out, base = {}, self.p(rows).mean()
        for f, lvs in self.factors.items():
            n = Counter(r[f] for r in rows)
            out[f] = [[lv, round(float(self.p([dict(r, **{f: lv}) for r in rows]).mean() / base), 2), n.get(lv, 0)] for lv in lvs]
        return out


def auc(p, y):
    p, y = np.asarray(p), np.asarray(y)
    pos, neg = p[y == 1], p[y == 0]
    if not len(pos) or not len(neg): return None
    order = np.argsort(np.concatenate([pos, neg]))
    ranks = np.empty(len(order)); ranks[order] = np.arange(1, len(order) + 1)
    return float((ranks[:len(pos)].sum() - len(pos) * (len(pos) + 1) / 2) / (len(pos) * len(neg)))


def train(name, factors, rows, y, rng):
    """fit on 75%, report hold-out AUC, then refit on everything"""
    y = np.asarray(y)
    test = rng.random(len(rows)) < 0.25
    m = Logit(factors).fit([r for r, t in zip(rows, test) if not t], y[~test])
    a = auc(m.p([r for r, t in zip(rows, test) if t]), y[test])
    full = Logit(factors).fit(rows, y)
    print(f"{name}: {len(rows)} rows, {int(y.sum())} positive ({y.mean():.1%}), hold-out AUC {a:.3f}" if a else f"{name}: {len(rows)} rows")
    return full, {"rows": len(rows), "positive": int(y.sum()), "rate": round(float(y.mean()), 4), "auc": round(a, 3) if a else None}


def levels(rows, f, ref, min_n=25):
    """levels of factor f with at least min_n rows, reference first; rarer levels are folded into 'Other'"""
    n = Counter(r[f] for r in rows)
    keep = [ref] + sorted((lv for lv, c in n.items() if c >= min_n and lv != ref), key=lambda lv: -n[lv])
    for r in rows:
        if r[f] not in keep: r[f] = "Other"
    if any(r[f] == "Other" for r in rows): keep.append("Other")
    return keep


# ---------------- data ----------------
def main():
    biz = json.load(open(sys.argv[1]))
    D = pull()
    now = datetime.now(IST).replace(tzinfo=None)
    today = now.strftime("%Y-%m-%d")
    rng = np.random.default_rng(7)

    # calls by the other party's number (last 10 digits): outgoing to, incoming from
    calls = defaultdict(list)   # num -> [(time, connected, seconds, outgoing)]
    for c in D["calls"]:
        out = c["type"] == "Outgoing"
        num = ((c["to"] if out else c["from"]) or "")[-10:]
        t = ts(c["start_time"] or c["creation"])
        if num and t: calls[num].append((t, c["status"] == "Completed" and (c["duration"] or 0) > 0, int(c["duration"] or 0), out))
    for v in calls.values(): v.sort()

    leads = {l["name"]: l for l in D["leads"]
             if not l["is_duplicate"] and l["territory"] and not l["territory"].lower().endswith("india") and l["territory"] not in EXCLUDED
             and not has_test(l["lead_name"], l["first_name"], l["last_name"])}
    deals_of = defaultdict(list)
    for d in D["deals"]:
        if d["is_duplicate"] or has_test(d["name"], d["student_name"], d["lead_name"], d["lost_notes"]) or d["territory"] in EXCLUDED: continue
        if d["lead"]: deals_of[d["lead"]].append(d)
    visits_of = defaultdict(list)
    for v in D["visits"]:
        if v["enquiry"] in leads and v["scheduled_on"]: visits_of[v["enquiry"]].append(v)
    for v in visits_of.values(): v.sort(key=lambda v: v["creation"])

    # one record per lead
    L = []
    for name, l in leads.items():
        created = ts(l["creation"])
        cl = calls.get(l["mobile_digits"] or "", [])
        outs = [c for c in cl if c[3] and c[0] >= created - timedelta(minutes=5)]
        first = work_minutes(created, outs[0][0]) if outs else None   # calling-hours minutes to the first dial
        wk = [c for c in cl if created - timedelta(minutes=5) <= c[0] <= created + timedelta(days=7)]
        dials7 = sum(1 for c in wk if c[3])
        conn3 = any(c[1] for c in cl if created - timedelta(minutes=5) <= c[0] <= created + timedelta(days=3))
        talk7 = sum(c[2] for c in wk if c[1])
        vs = visits_of.get(name, [])
        booked_t = min([min(ts(v["creation"]), ts(v["scheduled_on"])) for v in vs] + ([ts(l["visit_done_on"])] if l["visit_done_on"] else []), default=None)
        booked = bool((l["visit_attempts"] or 0) > 0 or l["visit_done_on"] or l["status"] in ("Visit Scheduled", "Visit Done") or l["converted"])
        if booked and not booked_t: booked_t = ts(l["modified"])
        done = bool(l["visit_done_on"] or l["status"] == "Visit Done" or l["converted"])
        done_t = ts(l["visit_done_on"]) or min([ts(v["attended_on"] or v["scheduled_on"]) for v in vs if v["status"] == "Done"], default=None) or (ts(l["modified"]) if done else None)
        ds = deals_of.get(name, [])
        applied = any(d["application_submitted_on"] or d["application_fee_paid_on"] or d["status"] in APPLIED for d in ds)
        admitted = any(d["status"] in ADMITTED for d in ds)
        closed = l["status"] in ("Junk", "Lost") and not ds or (ds and all(d["status"] in ("Withdrawn", "Rejected") for d in ds))
        outcome = next((v["outcome"] for v in reversed(vs) if v["outcome"]), "") or "Not recorded"
        L.append(dict(
            name=name, campus=l["territory"], bulk=is_bulk(l), created=created, booked=booked, booked_t=booked_t, done=done, done_t=done_t,
            applied=applied, admitted=admitted, closed=bool(closed), status=l["status"], visits=vs, num=l["mobile_digits"] or "",
            first=first,
            f=dict(campus=SHORT(l["territory"]), channel=channel(l["source"]), grade=grade_band(l["grade_applied"]),
                   desk="Central desk" if l["desk"] == "Central" else "School team", speed=speed_bucket(first),
                   connect="Connected in 3 days" if conn3 else "Not connected in 3 days",
                   dials="0 dials in week 1" if not dials7 else "1-2 dials in week 1" if dials7 <= 2 else "3-5 dials in week 1" if dials7 <= 5 else "6+ dials in week 1",
                   talk="2+ min talk in week 1" if talk7 >= 120 else "Under 2 min talk in week 1",
                   arrival="Weekend enquiry" if created.weekday() >= 5 else "Evening enquiry (after 7 pm)" if created.hour >= 19 else "Weekday daytime enquiry",
                   sibling="Sibling in school" if l["sibling_in_school"] else "No sibling",
                   repeat="Enquired before" if (l["previous_enquiries"] or 0) > 0 else "First enquiry",
                   outcome=outcome)))
    real = [r for r in L if not r["bulk"]]

    # ---------- model 1: book ----------
    BOOK_F = ["campus", "channel", "grade", "speed", "connect", "dials", "talk", "arrival", "sibling", "repeat"]
    REF = dict(campus=None, channel="Meta ads", grade="Early years", desk="School team", speed="Dialled after 3 days", connect="Not connected in 3 days",
               dials="0 dials in week 1", talk="Under 2 min talk in week 1", arrival="Weekday daytime enquiry", sibling="No sibling",
               repeat="First enquiry", outcome="Not recorded", lead_time="Same day", vday="Weekday visit", remind="No reminder call",
               follow="No follow-up call in 3 days", vtime="Weekday visit")
    big = Counter(r["f"]["campus"] for r in real).most_common(1)[0][0]
    REF["campus"] = big
    # walk-ins are on campus already, so they are not in the booking model; desk is left out of every model because it changes
    # when a lead is handed over (after the outcome), which would leak the answer
    trainA = [r for r in real if (now - r["created"]).days >= BOOK_DAYS and r["f"]["channel"] != "Walk-in"]
    yA = [1 if r["booked"] and r["booked_t"] and (r["booked_t"] - r["created"]).days <= BOOK_DAYS else 0 for r in trainA]
    rowsA = [dict(r["f"]) for r in trainA]
    facA = {f: levels(rowsA, f, REF[f]) for f in BOOK_F}
    mA, qA = train("book", facA, rowsA, yA, rng)

    # ---------- model 2: show ----------
    V, V_stale = [], []
    lead_of = {r["name"]: r for r in L}
    for r in L:
        for v in r["visits"]:
            sch = ts(v["scheduled_on"])
            if sch.date() >= now.date(): continue
            att = v["status"] == "Done" or bool(r["done_t"] and abs((r["done_t"] - sch).days) <= 1)
            made = ts(v["creation"])
            lead_days = (sch.date() - made.date()).days
            if made >= sch - timedelta(hours=2): continue   # visit entered on the day / after the fact (walk-in back-filled): not a booking
            if v["status"] == "Scheduled" and not att: V_stale.append(r["campus"]); continue   # date passed, never marked: outcome unknown
            pre = [c for c in calls.get(r["num"], []) if sch - timedelta(hours=48) <= c[0] < sch and c[1] and c[0] > made]
            V.append(dict(lead=r["name"], campus=r["campus"], att=att, stale=v["status"] == "Scheduled" and not att, status=v["status"], sch=sch,
                          f=dict(r["f"], lead_time="Same day" if lead_days == 0 else "1-2 days ahead" if lead_days <= 2 else "3-7 days ahead" if lead_days <= 7 else "8+ days ahead",
                                 vday="Weekend visit" if sch.weekday() >= 5 else "Weekday visit",
                                 remind="Reminder call connected" if pre else "No reminder call")))
    SHOW_F = ["campus", "channel", "grade", "speed", "lead_time", "vday", "remind", "sibling"]
    rowsB = [dict(v["f"]) for v in V]
    facB = {f: levels(rowsB, f, REF[f]) for f in SHOW_F}
    mB, qB = train("show", facB, rowsB, [1 if v["att"] else 0 for v in V], rng)

    # ---------- model 3: admit ----------
    for r in L:
        r["follow"] = "No follow-up call in 3 days"
        if r["done_t"]:
            dt = r["done_t"]
            if any(c[1] and dt + timedelta(hours=2) <= c[0] <= dt + timedelta(days=3) for c in calls.get(r["num"], [])): r["follow"] = "Follow-up call in 3 days"
        r["f"]["follow"] = r["follow"]
    trainC = [r for r in L if r["done"] and r["done_t"] and (now - r["done_t"]).days >= ADMIT_DAYS]
    ADMIT_F = ["campus", "channel", "grade", "outcome", "follow", "sibling"]
    rowsC = [dict(r["f"]) for r in trainC]
    facC = {f: levels(rowsC, f, REF[f], 15) for f in ADMIT_F}
    mC, qC = train("admit", facC, rowsC, [1 if r["admitted"] else 0 for r in trainC], rng)

    def fold(row, fac):   # rarer levels the model never saw -> Other / reference
        out = dict(row)
        for f, lvs in fac.items():
            if out.get(f) not in lvs: out[f] = "Other" if "Other" in lvs else lvs[0]
        return out

    pA = lambda rows: mA.p([fold(x, facA) for x in rows])
    pB = lambda rows: mB.p([fold(x, facB) for x in rows])
    pC = lambda rows: mC.p([fold(x, facC) for x in rows])

    # ---------- every open lead: chance of a new admission from where it is now ----------
    open_ = []
    for r in L:
        if r["admitted"] or r["closed"]: continue
        if r["bulk"] and not r["booked"]: continue
        f = dict(r["f"])
        fut = [v for v in r["visits"] if ts(v["scheduled_on"]).date() >= now.date() and v["status"] == "Scheduled"]
        if r["applied"]: stage, p = "Application", None
        elif r["done"]: stage = "Visited"
        elif fut: stage = "Visit booked"
        elif r["booked"]: stage = "Visit missed"
        else: stage = "Enquiry"
        r["stage"], r["fut"] = stage, fut
        open_.append(r)
    # application stage: the group's application -> admission rate from deals that have had 21 days
    app_done = [r for r in L if r["applied"] and (r["admitted"] or r["closed"] or (now - r["created"]).days >= 45)]
    app_rate = sum(r["admitted"] for r in app_done) / max(1, len(app_done))
    rows = [dict(r["f"]) for r in open_]
    a, s, c = pA(rows), pB([dict(x, lead_time="3-7 days ahead", vday="Weekend visit", remind="No reminder call") for x in rows]), pC(rows)
    for i, r in enumerate(open_):
        age = (now - r["created"]).days
        if r["stage"] == "Application":   # an application open for over 60 days is going cold
            sub = min([ts(d["application_submitted_on"] or d["application_fee_paid_on"] or d["creation"]) for d in deals_of[r["name"]]], default=r["created"])
            p = app_rate * (1 if (now - sub).days <= 30 else 0.7 if (now - sub).days <= 60 else 0.4)
        elif r["stage"] == "Visited": p = c[i] * (0.35 if (now - r["done_t"]).days > 45 else 1)
        elif r["stage"] == "Visit booked":
            v = r["fut"][0]; sch, made = ts(v["scheduled_on"]), ts(v["creation"])
            ld = (sch.date() - made.date()).days
            sp = pB([dict(r["f"], lead_time="Same day" if ld <= 0 else "1-2 days ahead" if ld <= 2 else "3-7 days ahead" if ld <= 7 else "8+ days ahead",
                          vday="Weekend visit" if sch.weekday() >= 5 else "Weekday visit", remind="No reminder call")])[0]
            r["show"] = float(sp); p = sp * c[i]
        elif r["stage"] == "Visit missed": p = REBOOK[0 if age <= 30 else 1 if age <= 60 else 2] * s[i] * c[i]
        else:   # enquiry: book chance decays once the 30-day window has passed
            p = a[i] * (1 if age <= BOOK_DAYS else 0.25 if age <= 60 else 0.08) * s[i] * c[i]
        r["p"] = float(p)

    # ---------- forecast per campus ----------
    end = datetime.strptime(SEASON_END, "%Y-%m-%d")
    weeks_left = max(0, (end - now).days / 7)
    camp = sorted({r["campus"] for r in L})
    tgt = {biz["campuses"][i]: n for i, n in biz.get("tgt", [])}
    adm_by = Counter(biz["campuses"][d[0]] for d in biz["deals"])
    bill_by = defaultdict(float)
    for d in biz["deals"]: bill_by[biz["campuses"][d[0]]] += sum(p - x for p, x in d[4])
    avg_bill_all = sum(bill_by.values()) / max(1, sum(adm_by.values()))
    recent = [r for r in real if 0 <= (now - r["created"]).days < 28]
    rec_p = defaultdict(list)
    if recent:
        rr = [dict(r["f"]) for r in recent]
        pr = pA(rr) * pB([dict(x, lead_time="3-7 days ahead", vday="Weekend visit", remind="No reminder call") for x in rr]) * pC(rr)
        for r, p in zip(recent, pr): rec_p[r["campus"]].append(float(p))
    sims = 4000
    fc = []
    tot_draw = np.zeros(sims)
    for cname in camp:
        ps = np.array([r["p"] for r in open_ if r["campus"] == cname])
        wk_rate = len(rec_p[cname]) / 4
        fut_p = float(np.mean(rec_p[cname])) if rec_p[cname] else 0.0
        fut_exp = wk_rate * weeks_left * fut_p
        k = np.exp(rng.normal(0, SPREAD, sims))   # how far this campus's real rates may sit from the model's
        draw = (rng.random((sims, len(ps))) < np.minimum(1, k[:, None] * ps)).sum(1) if len(ps) else np.zeros(sims)
        draw = draw + rng.poisson(fut_exp * k) + adm_by.get(cname, 0)
        tot_draw += draw
        avg_bill = bill_by[cname] / adm_by[cname] if adm_by.get(cname) else avg_bill_all
        exp_total = adm_by.get(cname, 0) + ps.sum() + fut_exp
        fc.append(dict(campus=cname, short=SHORT(cname), now=adm_by.get(cname, 0), pipe=round(float(ps.sum()), 1), future=round(fut_exp, 1),
                       total=round(float(exp_total), 1), lo=int(np.percentile(draw, 10)), hi=int(np.percentile(draw, 90)), target=tgt.get(cname),
                       wk=round(wk_rate, 1), p_new=round(fut_p, 4), bill=round(avg_bill), stages=dict(Counter(r["stage"] for r in open_ if r["campus"] == cname))))
    fc.sort(key=lambda x: -x["total"])
    group = dict(now=sum(x["now"] for x in fc), pipe=round(sum(x["pipe"] for x in fc), 1), future=round(sum(x["future"] for x in fc), 1),
                 total=round(sum(x["total"] for x in fc), 1), lo=int(np.percentile(tot_draw, 10)), hi=int(np.percentile(tot_draw, 90)),
                 target=sum(t for t in tgt.values()), bill=round(avg_bill_all), weeks_left=round(weeks_left, 1))

    # ---------- funnel as it is (email rules) + per campus ----------
    stale_by = Counter(V_stale)
    vstat = defaultdict(Counter)   # every GEMS Visit by campus and status: the email's campus attendance = Done / (Done + No Show)
    for v in D["visits"]:
        if v["enquiry"] in leads: vstat[leads[v["enquiry"]]["territory"]][v["status"]] += 1

    def funnel(rs, vs, stale, vs_stat):
        enq = sum(1 for r in rs if not r["bulk"])
        bk = sum(1 for r in rs if r["booked"]); dn = sum(1 for r in rs if r["done"])
        ap = sum(1 for r in rs if r["applied"]); ad = sum(1 for r in rs if r["admitted"])
        due = len(vs); att = sum(1 for v in vs if v["att"]); stale = stale
        noshow = sum(1 for v in vs if v["status"] == "No Show" and not v["att"]); canc = sum(1 for v in vs if v["status"] == "Cancelled" and not v["att"])
        return dict(enq=enq, booked=bk, done=dn, applied=ap, admitted=ad, due=due, attended=att, stale=stale, noshow=noshow, cancelled=canc, v=dict(vs_stat))
    fun = dict(group=funnel(L, V, len(V_stale), sum(vstat.values(), Counter())), campus={SHORT(c): funnel([r for r in L if r["campus"] == c], [v for v in V if v["campus"] == c], stale_by[c], vstat[c]) for c in camp})

    # ---------- what is working / not: model lifts ----------
    drivers = dict(book=mA.lifts(rowsA), show=mB.lifts(rowsB), admit=mC.lifts(rowsC))

    # ---------- scenarios (model-based, only on families still reachable) ----------
    scen = []
    # 1) reminder call before every upcoming visit
    up = [r for r in open_ if r["stage"] == "Visit booked"]
    if up:
        base = sum(r["p"] for r in up)
        alt = 0.0
        for r in up:
            v = r["fut"][0]; sch, made = ts(v["scheduled_on"]), ts(v["creation"]); ld = (sch.date() - made.date()).days
            row = dict(r["f"], lead_time="Same day" if ld <= 0 else "1-2 days ahead" if ld <= 2 else "3-7 days ahead" if ld <= 7 else "8+ days ahead",
                       vday="Weekend visit" if sch.weekday() >= 5 else "Weekday visit", remind="Reminder call connected")
            alt += float(pB([row])[0] * pC([r["f"]])[0])
        scen.append(dict(key="remind", title="Connected reminder call in the 48 hours before every upcoming visit", n=len(up), add=round(alt - base, 1)))
    # 2) a real conversation (2+ minutes, connected within 3 days) with every enquiry still to come
    if recent:
        rr = [dict(r["f"]) for r in recent if r["f"]["channel"] != "Walk-in"]
        sh = lambda x: pB([dict(y, lead_time="3-7 days ahead", vday="Weekend visit", remind="No reminder call") for y in x])
        b0 = pA(rr) * sh(rr) * pC(rr)
        rr2 = [dict(x, connect="Connected in 3 days", talk="2+ min talk in week 1") for x in rr]
        b1 = pA(rr2) * sh(rr2) * pC(rr2)
        n_new = len(rr) / 4 * weeks_left
        # only 1 in 4 of the short-call enquiries moved to a real conversation, and half the modelled effect (talk is partly a result
        # of a parent who already wants to visit, so the full model effect would overstate it)
        scen.append(dict(key="talk", title="1 in 4 short-call enquiries turned into a real conversation (2+ minutes in week 1) from now on", n=round(n_new),
                         add=round(float((b1.mean() - b0.mean()) * n_new * 0.25 * 0.5), 1)))
    # 3) follow-up call within 3 days of every visit (families who visited recently and have no admission yet)
    vis = [r for r in open_ if r["stage"] == "Visited" and (now - r["done_t"]).days <= 45]
    if vis:
        b0 = pC([r["f"] for r in vis]).sum(); b1 = pC([dict(r["f"], follow="Follow-up call in 3 days") for r in vis]).sum()
        scen.append(dict(key="follow", title="Follow-up call within 3 days of every visit (families who visited in the last 45 days)", n=len(vis), add=round(float(b1 - b0), 1)))
    # 4) re-book the families who missed a visit in the last 30 days
    miss = [r for r in open_ if r["stage"] == "Visit missed" and (now - r["created"]).days <= 60]
    if miss:
        rr = [r["f"] for r in miss]
        gain = float((pB([dict(x, lead_time="1-2 days ahead", vday="Weekend visit", remind="Reminder call connected") for x in rr]) * pC(rr)).sum() * 0.5 - sum(r["p"] for r in miss))
        scen.append(dict(key="rebook", title="Half of the families who missed a visit (last 60 days) re-booked, with a reminder call", n=len(miss), add=round(max(0, gain), 1)))
    for s_ in scen: s_["rev"] = round(s_["add"] * avg_bill_all)

    # ---------- email check: the Alignd numbers re-derived live ----------
    g = fun["group"]
    att_rate = g["done"] / max(1, g["booked"])
    naive_extra = max(0, 0.75 * g["booked"] - g["done"])
    conv_done = g["applied"] / max(1, g["done"]); conv_app = g["admitted"] / max(1, g["applied"])
    email = dict(enq=6745, booked=1848, done=838, applied=235, admitted=194, att=0.45,
                 live=dict(enq=g["enq"], booked=g["booked"], done=g["done"], applied=g["applied"], admitted=g["admitted"], att=round(att_rate, 3),
                           due_att=round(g["attended"] / max(1, g["due"]), 3), naive_extra=round(naive_extra), naive_adm=round(naive_extra * conv_done * conv_app)))

    # ---------- action list: open leads worth the most, with the next step ----------
    def action(r):
        if r["stage"] == "Application": return "Chase the application to blocking fee"
        if r["stage"] == "Visited": return "Follow-up call: book the application" if r["follow"].startswith("No") else "Push for the application"
        if r["stage"] == "Visit booked":
            v = r["fut"][0]; return f"Reminder call before the visit on {ts(v['scheduled_on']).strftime('%-d %b')}"
        if r["stage"] == "Visit missed": return "Call to re-book the missed visit"
        return "Call now and book a visit" if r["f"]["connect"].startswith("Not") else "Book a visit"
    top = sorted(open_, key=lambda r: -r["p"])[:400]
    acts = [dict(id=r["name"], url=CRM + r["name"], campus=SHORT(r["campus"]), stage=r["stage"], p=round(r["p"], 3), ch=r["f"]["channel"],
                 age=(now - r["created"]).days, act=action(r), show=round(r.get("show", 0), 2) if r["stage"] == "Visit booked" else None) for r in top]
    risky = sorted([r for r in open_ if r["stage"] == "Visit booked" and (ts(r["fut"][0]["scheduled_on"]) - now).days <= 7], key=lambda r: r.get("show", 1))[:60]
    risk = [dict(id=r["name"], url=CRM + r["name"], campus=SHORT(r["campus"]), when=ts(r["fut"][0]["scheduled_on"]).strftime("%a %-d %b"),
                 show=round(r["show"], 2), ch=r["f"]["channel"]) for r in risky]

    # ---------- weekly trend (cohorts by enquiry week) ----------
    wk = defaultdict(lambda: [0, 0, 0, 0])
    for r in real:
        w = (r["created"] - timedelta(days=r["created"].weekday())).strftime("%Y-%m-%d")
        x = wk[w]; x[0] += 1; x[1] += r["booked"]; x[2] += r["done"]; x[3] += r["admitted"]
    trend = [[w, *v] for w, v in sorted(wk.items()) if v[0] >= 20]

    # ---------- per-campus diagnostics for the insights tab ----------
    med = lambda xs: float(np.median(xs)) if xs else None
    share = lambda xs: round(sum(xs) / len(xs), 3) if xs else None
    cstats = {}
    for cname in camp:
        rs = [r for r in real if r["campus"] == cname]
        if len(rs) < 20: continue
        dialable = [r for r in rs if r["f"]["channel"] != "Walk-in"]
        ch = defaultdict(lambda: [0, 0, 0, 0])
        for r in rs:
            x = ch[r["f"]["channel"]]; x[0] += 1; x[1] += r["booked"]; x[2] += r["done"]; x[3] += r["admitted"]
        vs = [v for v in V if v["campus"] == cname]
        visited = [r for r in L if r["campus"] == cname and r["done"] and r["done_t"]]
        op = [r for r in open_ if r["campus"] == cname]
        cstats[SHORT(cname)] = dict(
            enq=len(rs), first_med=med([r["first"] for r in dialable if r["first"] is not None]),
            never=share([r["first"] is None for r in dialable]), within1h=share([r["first"] is not None and r["first"] <= 60 for r in dialable]),
            conn3=share([r["f"]["connect"].startswith("Connected") for r in dialable]), talk2=share([r["f"]["talk"].startswith("2+") for r in dialable]),
            remind=share([v["f"]["remind"].startswith("Reminder") for v in vs]), ahead8=share([v["f"]["lead_time"] == "8+ days ahead" for v in vs]),
            show=share([v["att"] for v in vs]), due=len(vs), stale=stale_by[cname],
            follow=share([r["follow"].startswith("Follow") for r in visited]),
            undecided=sum(1 for r in op if r["stage"] == "Visited" and r["f"]["outcome"] in ("Undecided", "Interested", "Very interested")),
            missed=sum(1 for r in op if r["stage"] == "Visit missed" and (now - r["created"]).days <= 60),
            untouched=sum(1 for r in op if r["stage"] == "Enquiry" and r["first"] is None and r["f"]["channel"] != "Walk-in"),
            apps=sum(1 for r in op if r["stage"] == "Application"),
            ch=sorted([[k, *v] for k, v in ch.items()], key=lambda x: -x[1]))

    out = dict(generated=now.strftime("%Y-%m-%dT%H:%M"), today=today, season_end=SEASON_END, quality=dict(book=qA, show=qB, admit=qC),
               app_rate=round(app_rate, 3), funnel=fun, email=email, forecast=fc, group=group, drivers=drivers, scenarios=scen,
               actions=acts, risk=risk, trend=trend, cstats=cstats, refs=REF, open=dict(Counter(r["stage"] for r in open_)))
    json.dump(out, open(sys.argv[2], "w"), separators=(",", ":"), default=str)
    print(f"predict: {group['total']:.0f} admissions forecast by {SEASON_END} (P10-P90 {group['lo']}-{group['hi']}), target {group['target']}, {len(open_)} open leads scored")


if __name__ == "__main__":
    main()
