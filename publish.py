"""Build the site: copy site/, then encrypt productivity.json once per login in logins.json, holding only that login's data.

    python publish.py productivity.json _site [business.json [predict.json]]

Corporate ("all") gets both teams and the Business tab (business.json, see business.py). A school login gets the School tab only, for its campuses, re-indexed so nothing about other
campuses or the central desk is inside; a school login with "business": true (python logins.py business NAME on) also gets the
Business tab for its campuses only. A counsellor login ("campuses": "counsellor", python logins.py counsellor NAME EMAIL) gets
the Central desk tab with only that counsellor's own row; a school counsellor gets the School teams tab with only their own row. The central desk login ("campuses": "central", python logins.py add
"Centraldesk" central) gets the Central desk tab for the whole desk and no call audit. A central login with "manager": true
(python logins.py manager NAME on) is a Central Team Manager: it can also open the Central Team Manager portal
(gemseducationindia/team-manager), where it turns central agents on or off. Admins open it too. Each file = RSA-OAEP(SHA-256)-wrapped AES key (256 bytes) + IV (12) + AES-256-GCM(gzip(JSON)).
"""
import gzip, json, os, secrets, shutil, sys
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import padding
from cryptography.hazmat.primitives.ciphers.aead import AESGCM
import base64

HERE = os.path.dirname(os.path.abspath(__file__))
src, out = json.load(open(sys.argv[1])), sys.argv[2]
if len(sys.argv) > 3: src["biz"] = json.load(open(sys.argv[3]))
logins = json.load(open(os.path.join(HERE, "logins.json")))


def biz_subset(b, allowed):
    # the Business tab for some campuses only: their capacity, leads and admissions, campus indexes renumbered
    keep = [i for i, c in enumerate(b["campuses"]) if c in allowed]
    cmap = {i: n for n, i in enumerate(keep)}
    pick = lambda rows: [[cmap[r[0]], *r[1:]] for r in rows if r[0] in cmap]
    if not keep: return None   # e.g. GMS Raipur, which the Business tab leaves out
    return dict(b, campuses=[b["campuses"][i] for i in keep], cap=pick(b["cap"]), leads=pick(b["leads"]), deals=pick(b["deals"]), wait=pick(b.get("wait", [])), tgt=pick(b.get("tgt", [])))


def counsellor(d, person):
    # one central counsellor's own Central desk numbers: their row only, other owners dropped from shared leads, no school data
    me = [i for i, p in enumerate(d["people"]) if p["t"] == "c" and p.get("u") == person]
    if not me:
        return school_counsellor(d, person)
    i = me[0]; mine = lambda owners: i in owners
    return dict(d, role="counsellor", campuses=[], people=[{"n": d["people"][i]["n"], "t": "c"}],
                days=[[r[0], 0, *r[2:]] for r in d["days"] if r[1] == i],
                cbook=[[r[0], [0], r[2]] for r in d["cbook"] if mine(r[1])], cvis=[[r[0], r[1], [0]] for r in d["cvis"] if mine(r[2])],
                sbook=[], svis=[], biz=None)


def school_counsellor(d, person):
    # a school counsellor (team-manager team.json "school_agents", Jay 23 Dec): the School teams tab with only their own row
    # (one per campus they cover). No campus totals, no colleagues: a lead shared with a colleague keeps only this person as owner.
    keep = [i for i, p in enumerate(d["people"]) if p["t"] == "s" and p.get("u") == person]
    camp = sorted({d["people"][i]["c"] for i in keep})
    cmap, pmap = {c: n for n, c in enumerate(camp)}, {i: n for n, i in enumerate(keep)}
    mine = lambda owners: [pmap[p] for p in owners if p in pmap]
    return dict(generated=d["generated"], today=d["today"], status=d["status"], role="school_counsellor",
                campuses=[d["campuses"][c] for c in camp], people=[{"n": d["people"][i]["n"], "t": "s", "c": cmap[d["people"][i]["c"]]} for i in keep],
                days=[[r[0], pmap[r[1]], *r[2:]] for r in d["days"] if r[1] in pmap],
                sbook=[[r[0], mine(r[1]), r[2]] for r in d["sbook"] if mine(r[1])],
                svis=[[r[0], r[1], mine(r[2])] for r in d["svis"] if mine(r[2])], cbook=[], cvis=[], biz=None)


def central(d):
    # the central desk team login: the Central desk tab with every central counsellor, nothing about the school teams
    keep = [i for i, p in enumerate(d["people"]) if p["t"] == "c"]
    pmap = {i: n for n, i in enumerate(keep)}
    owners = lambda os: [pmap[p] for p in os if p in pmap]
    return dict(d, role="central", campuses=[], people=[{"n": d["people"][i]["n"], "t": "c"} for i in keep],
                days=[[r[0], pmap[r[1]], *r[2:]] for r in d["days"] if r[1] in pmap],
                cbook=[[r[0], owners(r[1]), r[2]] for r in d["cbook"] if owners(r[1])],
                cvis=[[r[0], r[1], owners(r[2])] for r in d["cvis"] if owners(r[2])], sbook=[], svis=[], biz=None)


def subset(d, allowed, business=False, person=None):
    if allowed == "counsellor": return counsellor(d, person)
    if allowed == "central": return central(d)
    if allowed == "all": return dict(d, role="corporate")
    keep = [i for i, c in enumerate(d["campuses"]) if c in allowed]
    cmap = {i: n for n, i in enumerate(keep)}
    pmap = {}
    people = []
    for i, p in enumerate(d["people"]):
        # school managers see their own campus team only: no "Central desk leads" / "Unassigned leads" rows (Jay, 29 Oct)
        if p["t"] == "s" and p["c"] in cmap and not p.get("x"): pmap[i] = len(people); people.append({"n": p["n"], "t": "s", "c": cmap[p["c"]]})
    rows = lambda rs: [r[:-1] + [[pmap[p] for p in r[-1]]] for r in rs if all(p in pmap for p in r[-1])]
    return dict(d, role="school", campuses=[d["campuses"][i] for i in keep], people=people,
                days=[[r[0], pmap[r[1]], *r[2:]] for r in d["days"] if r[1] in pmap],
                sbook=[[r[0], [pmap[p] for p in r[1]], r[2]] for r in d["sbook"] if all(p in pmap for p in r[1])],
                svis=rows(d["svis"]), cbook=[], cvis=[], biz=biz_subset(d["biz"], allowed) if business and d.get("biz") else None)


if os.path.exists(out): shutil.rmtree(out)
shutil.copytree(os.path.join(HERE, "site"), out)
index = {}
for u, e in logins.items():
    data = subset(src, e["campuses"], e.get("business", False), e.get("person"))
    if e.get("manager"): data["manager"] = True   # Central Team Manager login: can open the team-manager portal
    k, iv = secrets.token_bytes(32), secrets.token_bytes(12)
    pub = serialization.load_der_public_key(base64.b64decode(e["pub"]))
    wrapped = pub.encrypt(k, padding.OAEP(mgf=padding.MGF1(hashes.SHA256()), algorithm=hashes.SHA256(), label=None))
    blob = gzip.compress(json.dumps(data, separators=(",", ":")).encode(), mtime=0)
    open(os.path.join(out, e["file"]), "wb").write(wrapped + iv + AESGCM(k).encrypt(iv, blob, None))
    index[u] = {k2: e[k2] for k2 in ("iter", "salt", "key", "file", "dispatch", "admin", "gh", "ctm", "manager", "ask") if k2 in e}
    print(f"{u[:8]}: {data['role']}, {len(data['campuses'])} campuses, {len(data['people'])} people{', business tab' if data.get('biz') else ''}")
# Predictive model page (predict/, see predict.py): admin logins only, same key as their dashboard file
if len(sys.argv) > 4 and os.path.exists(sys.argv[4]):
    pred = gzip.compress(open(sys.argv[4], "rb").read(), mtime=0)
    os.makedirs(os.path.join(out, "predict"), exist_ok=True)
    for u, e in logins.items():
        if not e.get("admin"): continue   # admin logins only (Jay, 18 Dec 2026)
        k, iv = secrets.token_bytes(32), secrets.token_bytes(12)
        pub = serialization.load_der_public_key(base64.b64decode(e["pub"]))
        wrapped = pub.encrypt(k, padding.OAEP(mgf=padding.MGF1(hashes.SHA256()), algorithm=hashes.SHA256(), label=None))
        open(os.path.join(out, "predict", e["file"]), "wb").write(wrapped + iv + AESGCM(k).encrypt(iv, pred, None))
        index[u]["predict"] = 1
json.dump(index, open(os.path.join(out, "users.json"), "w"), indent=1)
open(os.path.join(out, ".nojekyll"), "w").close()
