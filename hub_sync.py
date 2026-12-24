"""Give every Reports Hub login the marketing audit and Marketing creatives for its own campuses, signed in from the hub.

The hub signs in with the productivity dashboard's logins (gems-team-productivity logins.json, public). For each of those logins
that sees campuses (Admin, Corporate, school and campus logins; not the central desk, counsellor or service logins) this keeps a
linked marketing audit login here:

    logins.json[sha256("gems-audit:hub:" + hub uid)[:32]] = {"campuses": the hub login's campuses, "hub": hub uid, "hubpub": ...,
                                                            the usual iter/salt/key/pub/file, no password}

Its private key is sealed with a random 32-byte key instead of a password. That key, with the marketing uid, is sealed to the hub
login's own public key in docs/hub.json ({hub uid: base64 RSA-OAEP({"u", "k"})}), so only that hub login can open it. The hub puts
{u, k} in the marketing audit's session (same site), and the marketing audit and the creatives page open signed in, showing only
those campuses. Nobody can sign in to a linked login with a password.

Runs in nightly.yml before publish.py (so the new logins get their data files in the same run). Idempotent: a login whose campuses
changed keeps its keys; a hub login whose key pair changed (password reset) gets a new linked login; removed hub logins lose theirs.

    python hub_sync.py              # from the live productivity logins.json
    python hub_sync.py path.json    # from a local copy
"""
import base64, hashlib, json, os, secrets, sys, urllib.request
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import padding, rsa
from cryptography.hazmat.primitives.ciphers.aead import AESGCM

HERE = os.path.dirname(os.path.abspath(__file__))
FILE, HUB = os.path.join(HERE, "logins.json"), os.path.join(HERE, "docs", "hub.json")
SRC = "https://raw.githubusercontent.com/gemseducationindia/gems-team-productivity/main/logins.json"
SHORT = {"GEMS Millennium School - Gurugram": "GMS Gurugram", "GEMS Millennium School - Indirapuram": "GMS Indirapuram",
         "GEMS Millennium School - Kochi": "GMS Kochi", "GEMS Millennium School - Varanasi": "GMS Varanasi",
         "GEMS Millennium School - Raipur": "GMS Raipur", "GEMS Millennium School - Vikhroli": "GMS Vikhroli",
         "GEMS Millennium School - Kalyan": "GMS Kalyan", "GEMS Modern Academy - Kochi": "GMA Kochi",
         "GEMS Modern Academy - Coimbatore": "GMA Coimbatore", "GEMS School of Excellence - Jodhpur": "GSE Jodhpur",
         "GEMS School of Excellence - Lucknow": "GSE Lucknow", "Little GEMS - Kochi": "Little GEMS Kochi"}
OAEP = padding.OAEP(mgf=padding.MGF1(hashes.SHA256()), algorithm=hashes.SHA256(), label=None)
b64 = lambda b: base64.b64encode(b).decode()
fp = lambda pub: hashlib.sha256(pub.encode()).hexdigest()[:16]


def scope(e):
    """The hub login's campuses: 'all', a list, or None (no campus reports: central desk, counsellor, service)."""
    if e.get("service"): return None
    c = e.get("campuses")
    if e.get("admin") or c == "all": return "all"
    if isinstance(c, list):
        c = [x for x in c if x in SHORT]
        return c or None
    return None


def label(c):
    return "All campuses" if c == "all" else ", ".join(SHORT[x] for x in c)


def new_login(hub_u, hub_pub, campuses):
    key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    pkcs8 = key.private_bytes(serialization.Encoding.DER, serialization.PrivateFormat.PKCS8, serialization.NoEncryption())
    spki = key.public_key().public_bytes(serialization.Encoding.DER, serialization.PublicFormat.SubjectPublicKeyInfo)
    kek, iv = secrets.token_bytes(32), secrets.token_bytes(12)
    u = hashlib.sha256(("gems-audit:hub:" + hub_u).encode()).hexdigest()[:32]
    inner = json.dumps({"name": "Reports Hub · " + label(campuses), "pk": b64(pkcs8)}).encode()
    entry = {"campuses": campuses, "hub": hub_u, "hubpub": fp(hub_pub), "iter": 1, "salt": b64(secrets.token_bytes(16)),
             "key": b64(iv + AESGCM(kek).encrypt(iv, inner, None)), "pub": b64(spki), "file": "d-" + u[:16] + ".enc"}
    sealed = serialization.load_der_public_key(base64.b64decode(hub_pub)).encrypt(json.dumps({"u": u, "k": b64(kek)}).encode(), OAEP)
    return u, entry, b64(sealed)


def main():
    src = json.load(open(sys.argv[1])) if len(sys.argv) > 1 else json.load(urllib.request.urlopen(SRC + "?t=" + secrets.token_hex(4), timeout=30))
    L = json.load(open(FILE))
    H = json.load(open(HUB)) if os.path.exists(HUB) else {}
    want = {u: (scope(e), e["pub"]) for u, e in src.items() if e.get("pub") and scope(e)}
    linked = {e["hub"]: u for u, e in L.items() if e.get("hub")}
    added = changed = removed = 0
    for hub_u, mu in list(linked.items()):   # gone from the hub, or no campus reports any more
        if hub_u not in want:
            L.pop(mu, None); H.pop(hub_u, None); removed += 1
    for hub_u, (camp, pub) in want.items():
        mu = linked.get(hub_u)
        e = L.get(mu) if mu else None
        if e and e.get("hubpub") == fp(pub) and hub_u in H:
            if e["campuses"] != camp: e["campuses"] = camp; changed += 1   # same keys; the next publish re-encrypts for the new campuses
            continue
        if mu: L.pop(mu, None)
        u, entry, sealed = new_login(hub_u, pub, camp)
        L[u] = entry; H[hub_u] = sealed; added += 1
    json.dump(L, open(FILE, "w"), indent=1, sort_keys=True); open(FILE, "a").write("\n")
    json.dump(H, open(HUB, "w"), indent=1, sort_keys=True); open(HUB, "a").write("\n")
    print(f"Reports Hub logins: {len(want)} linked ({added} new, {changed} campus changes, {removed} removed)")


if __name__ == "__main__":
    main()
