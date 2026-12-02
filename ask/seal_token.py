"""Seal the Ask GEMS GitHub token to every login, so the Reports Hub can start ask.yml and read answers for whoever is signed in.

    python ask/seal_token.py "github_pat_..."      # then commit logins.json; the next refresh copies it into users.json

The token is a fine-grained token for this repository only: Actions read and write (to start the run), Contents read (to read the
sealed answer). Each login gets it encrypted to its own public key ("ask" in logins.json), like the Refresh button's token. Run it
again after adding logins (a login without "ask" sees "Ask GEMS isn't set up for this login yet").
"""
import base64, json, os, sys
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import padding

FILE = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "logins.json")
tok = sys.argv[1].strip()
if not tok.startswith("github_pat_"): sys.exit("expected a fine-grained token (github_pat_...)")
d = json.load(open(FILE))
oaep = padding.OAEP(mgf=padding.MGF1(hashes.SHA256()), algorithm=hashes.SHA256(), label=None)
n = 0
for e in d.values():
    if e.get("service"): continue
    pub = serialization.load_der_public_key(base64.b64decode(e["pub"]))
    e["ask"] = base64.b64encode(pub.encrypt(tok.encode(), oaep)).decode(); n += 1
json.dump(d, open(FILE, "w"), indent=1, sort_keys=True); open(FILE, "a").write("\n")
print(f"sealed for {n} logins")
