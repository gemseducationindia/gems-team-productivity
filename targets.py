"""2027-28 admission targets per campus + monthly phasing. This repo is public, so the numbers are never stored in it: they come
from the TARGETS_JSON secret (Settings → Secrets and variables → Actions). To run by hand, set TARGETS_JSON or keep an
untracked targets.json next to this file (.gitignore keeps it out of the repo). Shape:

    {"season": "2027-28", "phasing": {"2026-11": 50, "2026-12": 50}, "targets": {"<CRM territory>": 100}}

Phasing is % of the year's target per month and must add to 100. Error messages never print the numbers (run logs are public).
"""
import json, os, sys

LOCAL = os.path.join(os.path.dirname(os.path.abspath(__file__)), "targets.json")


def load(campuses):
    """(phase, tgt) for business.json. No targets set: the dashboard still publishes, with "–" in the target columns."""
    raw = os.environ.get("TARGETS_JSON", "").strip()
    if not raw and os.path.exists(LOCAL): raw = open(LOCAL, encoding="utf-8").read()
    if not raw:
        print("::warning::TARGETS_JSON is not set: published without admission targets")
        return [], []
    try:
        t = json.loads(raw); phasing, targets = dict(t["phasing"]), dict(t["targets"])
        total = sum(phasing.values()); whole = all(type(n) is int and n >= 0 for n in targets.values())
    except (ValueError, KeyError, TypeError):
        sys.exit("targets: TARGETS_JSON is not valid (needs phasing and targets, see targets.py)")
    if total != 100: sys.exit("targets: phasing must add to 100")
    if not whole: sys.exit("targets: every target must be a whole number")
    for name in targets:
        if name not in campuses: sys.exit(f"targets: {name} is not a Business tab campus")
    return sorted(phasing.items()), [[campuses.index(name), n] for name, n in targets.items()]
