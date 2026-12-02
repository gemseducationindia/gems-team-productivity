"""Make (or replace) the Ask GEMS service login in this repo's and the marketing audit's logins.json, with one new key pair.

    python ask/new_service_key.py ../gems-marketing-audit ~/.ask_gems_service_key

Writes the private key (PKCS8, base64) to the given file (mode 600) and prints nothing secret. Then set it as the
ASK_SERVICE_KEY Actions secret of this repo, commit both logins.json files, and the next refresh / nightly run publishes the
service login's data files. Use it again to rotate the key.
"""
import base64, importlib.util, json, os, secrets, sys
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import rsa
from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from cryptography.hazmat.primitives.kdf.pbkdf2 import PBKDF2HMAC

NAME = "Ask GEMS (AI assistant service)"
HERE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
b64 = lambda b: base64.b64encode(b).decode()
key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
pkcs8 = key.private_bytes(serialization.Encoding.DER, serialization.PrivateFormat.PKCS8, serialization.NoEncryption())
spki = key.public_key().public_bytes(serialization.Encoding.DER, serialization.PublicFormat.SubjectPublicKeyInfo)
out = os.path.expanduser(sys.argv[2])
fd = os.open(out, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600); os.write(fd, b64(pkcs8).encode()); os.close(fd)
pw = secrets.token_urlsafe(24)   # nobody signs in with it
for repo in (HERE, os.path.abspath(sys.argv[1])):
    spec = importlib.util.spec_from_file_location("lg", os.path.join(repo, "logins.py")); lg = importlib.util.module_from_spec(spec); spec.loader.exec_module(lg)
    salt, iv = secrets.token_bytes(16), secrets.token_bytes(12)
    kek = PBKDF2HMAC(algorithm=hashes.SHA256(), length=32, salt=salt, iterations=600000).derive(pw.encode())
    d = lg.load(); u = lg.uid(NAME)
    d[u] = {"campuses": "all", "iter": 600000, "salt": b64(salt), "file": "d-" + u[:16] + ".enc", "service": "ask-gems", "pub": b64(spki),
            "key": b64(iv + AESGCM(kek).encrypt(iv, json.dumps({"name": NAME, "pk": b64(pkcs8)}).encode(), None))}
    d[u]["meta"] = lg.seal_meta(d, {"name": NAME, "pk": b64(pkcs8), "pw": pw})
    lg.save(d); print("service login updated in", os.path.basename(repo), d[u]["file"])
# the Reports Hub seals questions to this public key: print it for gems-report-hub index.html (ASK_PUB)
print("ASK_PUB=" + b64(spki))
