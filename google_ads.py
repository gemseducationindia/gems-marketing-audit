"""Google Ads spend straight from the Google Ads API (Jay, 3 Dec 2026: the API replaces the agency sheets for Google spend; the
sheets are kept only as a cross-check in the run's diagnostics).

Two halves:
- `python3 google_ads.py pull` runs in Claude's daily scheduled task (a cloud session that holds the Google Ads keys as environment
  variables GOOGLE_ADS_CLIENT_ID, GOOGLE_ADS_CLIENT_SECRET, GOOGLE_ADS_REFRESH_TOKEN, GOOGLE_ADS_DEVELOPER_TOKEN and
  GOOGLE_ADS_LOGIN_CUSTOMER_ID). It reads every campus ad account, one row per day and campaign since 1 Sep 2026, read-only, and
  writes google_ads.enc. The repo is public, so the file is encrypted: a random data key, wrapped once with a key derived from the CRM
  token and once with one derived from the Meta token, so the nightly build (which has both as secrets) can open it with either.
- build_audit.py calls load() and, when the file opens, uses its rows as the Google spend instead of the agency sheets.

Rows: [day, campus key, campaign id, campaign name, channel type, cost (Rs, net of GST), impressions, clicks, lead form conversions]
"""
import base64, datetime as dt, hashlib, json, os, sys, urllib.parse, urllib.request, zlib

API = "https://googleads.googleapis.com/v24/"
SINCE = "2026-09-01"
FILE = os.path.join(os.path.dirname(os.path.abspath(__file__)), "google_ads.enc")
# ad account id -> campus key (the build turns the key into the CRM territory). Indirapuram's account is not under the GEMS manager
# account (532-792-3839) but the marketing desk login can open it directly, so it is its own login customer.
ACCOUNTS = {"5297682235": "Coimbatore", "9964224331": "Kalyan", "3182649519": "Vikhroli", "6325886593": "Lucknow",
            "8052454842": "GMS Kochi", "3301161860": "GMA Kochi", "3554499947": "Jodhpur", "2231046268": "Gurugram",
            "7629722950": "Indirapuram"}
OWN_LOGIN = {"7629722950"}


def _token():
    e = os.environ
    body = urllib.parse.urlencode({"client_id": e["GOOGLE_ADS_CLIENT_ID"], "client_secret": e["GOOGLE_ADS_CLIENT_SECRET"],
                                   "refresh_token": e["GOOGLE_ADS_REFRESH_TOKEN"], "grant_type": "refresh_token"}).encode()
    return json.load(urllib.request.urlopen(urllib.request.Request("https://oauth2.googleapis.com/token", data=body), timeout=60))["access_token"]


def _search(tok, cid, gaql):
    login = cid if cid in OWN_LOGIN else os.environ["GOOGLE_ADS_LOGIN_CUSTOMER_ID"].replace("-", "").strip()
    req = urllib.request.Request(API + f"customers/{cid}/googleAds:searchStream", data=json.dumps({"query": gaql}).encode(), method="POST",
                                 headers={"Authorization": "Bearer " + tok, "developer-token": os.environ["GOOGLE_ADS_DEVELOPER_TOKEN"].strip(),
                                          "login-customer-id": login, "Content-Type": "application/json"})
    try:
        return [r for chunk in json.load(urllib.request.urlopen(req, timeout=120)) for r in chunk.get("results", [])]
    except urllib.error.HTTPError as e:
        raise SystemExit(f"Google Ads API error {e.code} for account {cid}: {e.read().decode()[:400]}")


def pull(until=None):
    until = until or dt.date.today().isoformat()
    tok, rows = _token(), []
    for cid, key in ACCOUNTS.items():
        where = f"segments.date BETWEEN '{SINCE}' AND '{until}'"
        leads = {}
        for r in _search(tok, cid, "SELECT segments.date, segments.conversion_action_category, campaign.id, metrics.conversions FROM campaign WHERE " + where +
                         " AND segments.conversion_action_category = 'SUBMIT_LEAD_FORM' AND metrics.conversions > 0"):
            leads[(r["segments"]["date"], r["campaign"]["id"])] = leads.get((r["segments"]["date"], r["campaign"]["id"]), 0) + float(r["metrics"]["conversions"])
        for r in _search(tok, cid, "SELECT segments.date, campaign.id, campaign.name, campaign.advertising_channel_type, metrics.cost_micros, "
                         "metrics.impressions, metrics.clicks FROM campaign WHERE " + where + " AND metrics.cost_micros > 0"):
            d, c, m = r["segments"]["date"], r["campaign"], r["metrics"]
            rows.append([d, key, c["id"], c["name"].strip(), c.get("advertisingChannelType", ""), round(int(m["costMicros"]) / 1e6, 2),
                         int(m.get("impressions", 0)), int(m.get("clicks", 0)), round(leads.get((d, c["id"]), 0), 2)])
    rows.sort()
    return {"made": dt.datetime.now(dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"), "since": SINCE, "until": until, "rows": rows}


def _secrets():   # the CRM token (key:secret, with or without "token ") and the Meta token, whichever this machine has
    crm = (os.environ.get("CRM_TOKEN") or os.environ.get("FRAPPE_TOKEN") or "").strip()
    crm = crm[6:].strip() if crm.startswith("token ") else crm
    return {"crm": crm, "meta": (os.environ.get("META_TOKEN") or "").strip()}


def _kek(name, secret): return hashlib.sha256(f"gems-marketing-audit|google-ads|{name}|{secret}".encode()).digest()


def seal(obj, path=FILE):
    from cryptography.hazmat.primitives.ciphers.aead import AESGCM
    k, n = AESGCM.generate_key(bit_length=256), os.urandom(12)
    wraps = {}
    for name, s in _secrets().items():
        if s:
            wn = os.urandom(12)
            wraps[name] = base64.b64encode(wn + AESGCM(_kek(name, s)).encrypt(wn, k, None)).decode()
    if not wraps: raise SystemExit("no CRM or Meta token here to seal the file with")
    data = base64.b64encode(n + AESGCM(k).encrypt(n, zlib.compress(json.dumps(obj, separators=(",", ":")).encode(), 9), None)).decode()
    json.dump({"v": 1, "made": obj["made"], "wraps": wraps, "data": data}, open(path, "w"), indent=0)


def load(path=FILE):
    """The pulled rows, or (None, reason) when the file is missing or can't be opened here."""
    if not os.path.exists(path): return None, "no google_ads.enc"
    from cryptography.hazmat.primitives.ciphers.aead import AESGCM
    f, sec = json.load(open(path)), _secrets()
    for name, w in f["wraps"].items():
        if not sec.get(name): continue
        try:
            w = base64.b64decode(w); k = AESGCM(_kek(name, sec[name])).decrypt(w[:12], w[12:], None)
            d = base64.b64decode(f["data"])
            return json.loads(zlib.decompress(AESGCM(k).decrypt(d[:12], d[12:], None))), "opened with the " + name + " token"
        except Exception:
            continue
    return None, "google_ads.enc made %s could not be opened with this run's tokens (tried %s)" % (f.get("made"), ", ".join(f["wraps"]))


if __name__ == "__main__":
    if sys.argv[1:] == ["pull"]:
        g = pull()
        seal(g)
        back, how = load()
        assert back and back["rows"] == g["rows"], "sealed file does not open again: " + how
        tot = {}
        for r in g["rows"]: tot[r[1]] = tot.get(r[1], 0) + r[5]
        print("google_ads.enc written,", len(g["rows"]), "campaign-days", g["since"], "to", g["until"], "|", how)
        for k, v in sorted(tot.items()): print(f"  {k:12} Rs {v:12,.2f}")
    else:
        print(__doc__)
