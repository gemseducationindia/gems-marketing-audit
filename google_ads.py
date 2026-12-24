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
    out = {"made": dt.datetime.now(dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"), "since": SINCE, "until": until, "rows": rows}
    try: out["ads"] = pull_ads(tok, until)   # for the Marketing creatives page; spend above never depends on it
    except BaseException as e: print("ads for the creatives page skipped:", str(e)[:300])
    return out


_TXT = lambda lst: [x["text"].strip() for x in lst or [] if (x.get("text") or "").strip()]
_AST = lambda lst: [x["asset"] for x in lst or [] if x.get("asset")]
ADF = ("campaign.id, campaign.name, campaign.advertising_channel_type, ad_group.name, ad_group_ad.ad.id, ad_group_ad.ad.name, ad_group_ad.ad.type, "
       "ad_group_ad.ad.final_urls, ad_group_ad.ad.responsive_search_ad.headlines, ad_group_ad.ad.responsive_search_ad.descriptions, "
       "ad_group_ad.ad.responsive_search_ad.path1, ad_group_ad.ad.responsive_search_ad.path2, "
       "ad_group_ad.ad.demand_gen_multi_asset_ad.marketing_images, ad_group_ad.ad.demand_gen_multi_asset_ad.square_marketing_images, "
       "ad_group_ad.ad.demand_gen_multi_asset_ad.portrait_marketing_images, ad_group_ad.ad.demand_gen_multi_asset_ad.headlines, "
       "ad_group_ad.ad.demand_gen_multi_asset_ad.descriptions, ad_group_ad.ad.demand_gen_video_responsive_ad.videos, "
       "ad_group_ad.ad.demand_gen_video_responsive_ad.headlines, ad_group_ad.ad.demand_gen_video_responsive_ad.long_headlines, "
       "ad_group_ad.ad.demand_gen_video_responsive_ad.descriptions, ad_group_ad.ad.video_responsive_ad.videos, "
       "ad_group_ad.ad.video_responsive_ad.headlines, ad_group_ad.ad.video_responsive_ad.long_headlines, "
       "ad_group_ad.ad.video_responsive_ad.descriptions, ad_group_ad.ad.responsive_display_ad.marketing_images, "
       "ad_group_ad.ad.responsive_display_ad.square_marketing_images, ad_group_ad.ad.responsive_display_ad.headlines, "
       "ad_group_ad.ad.responsive_display_ad.descriptions, ad_group_ad.ad.image_ad.image_url, "
       "metrics.cost_micros, metrics.impressions, metrics.clicks, metrics.conversions")


def pull_ads(tok, until):
    """Every Google ad shown since SINCE, with its text, pictures and videos, for the Marketing creatives page (read-only).
    Performance Max has no ads, so each asset group counts as one ad. Ad: {key, cid, campaign, ctype, group, id, name, type,
    headlines, descriptions, path, url, images (urls), videos (YouTube ids), cost, impr, clicks, conv}"""
    where = f"segments.date BETWEEN '{SINCE}' AND '{until}' AND metrics.impressions > 0"
    ads = []
    for cid, key in ACCOUNTS.items():
        assets = {}
        for r in _search(tok, cid, "SELECT asset.resource_name, asset.type, asset.image_asset.full_size.url, asset.youtube_video_asset.youtube_video_id "
                                   "FROM asset WHERE asset.type IN ('IMAGE', 'YOUTUBE_VIDEO')"):
            a = r["asset"]
            assets[a["resourceName"]] = (a.get("imageAsset", {}).get("fullSize", {}).get("url"), a.get("youtubeVideoAsset", {}).get("youtubeVideoId"))
        img = lambda lst: [assets[x][0] for x in lst if assets.get(x, (None,))[0]]
        vid = lambda lst: [assets[x][1] for x in lst if assets.get(x, (None, None))[1]]
        for r in _search(tok, cid, f"SELECT {ADF} FROM ad_group_ad WHERE {where}"):
            c, ad, m = r["campaign"], r["adGroupAd"]["ad"], r["metrics"]
            hl, ds, ims, vds, path = [], [], [], [], ""
            for f in ("responsiveSearchAd", "demandGenMultiAssetAd", "demandGenVideoResponsiveAd", "videoResponsiveAd", "responsiveDisplayAd"):
                x = ad.get(f)
                if not x: continue
                hl += _TXT(x.get("headlines")) + _TXT(x.get("longHeadlines")); ds += _TXT(x.get("descriptions"))
                ims += img(_AST(x.get("marketingImages")) + _AST(x.get("squareMarketingImages")) + _AST(x.get("portraitMarketingImages")))
                vds += vid(_AST(x.get("videos")))
                path = "/".join(p for p in (x.get("path1"), x.get("path2")) if p)
            if ad.get("imageAd", {}).get("imageUrl"): ims.append(ad["imageAd"]["imageUrl"])
            ads.append(dict(key=key, cid=c["id"], campaign=c["name"].strip(), ctype=c.get("advertisingChannelType", ""), group=r["adGroup"].get("name", ""),
                            id=ad.get("id", ""), name=ad.get("name", ""), type=ad.get("type", ""), headlines=hl, descriptions=ds, path=path,
                            url=(ad.get("finalUrls") or [""])[0].split("?")[0], images=ims, videos=vds, cost=round(int(m.get("costMicros", 0)) / 1e6, 2),
                            impr=int(m.get("impressions", 0)), clicks=int(m.get("clicks", 0)), conv=round(float(m.get("conversions", 0)), 2)))
        groups = {}
        for r in _search(tok, cid, f"SELECT campaign.id, campaign.name, campaign.advertising_channel_type, asset_group.id, asset_group.name, "
                                   f"asset_group.final_urls, metrics.cost_micros, metrics.impressions, metrics.clicks, metrics.conversions FROM asset_group WHERE {where}"):
            c, g, m = r["campaign"], r["assetGroup"], r["metrics"]
            groups[g["resourceName"]] = dict(key=key, cid=c["id"], campaign=c["name"].strip(), ctype=c.get("advertisingChannelType", ""),
                                             group=g.get("name", ""), id=g.get("id", ""), name=g.get("name", ""), type="ASSET_GROUP",
                                             headlines=[], descriptions=[], path="", url=(g.get("finalUrls") or [""])[0].split("?")[0], images=[], videos=[],
                                             cost=round(int(m.get("costMicros", 0)) / 1e6, 2), impr=int(m.get("impressions", 0)),
                                             clicks=int(m.get("clicks", 0)), conv=round(float(m.get("conversions", 0)), 2))
        if groups:
            for r in _search(tok, cid, "SELECT asset_group.resource_name, asset_group_asset.field_type, asset.text_asset.text, "
                                       "asset.image_asset.full_size.url, asset.youtube_video_asset.youtube_video_id FROM asset_group_asset"):
                g = groups.get(r["assetGroup"]["resourceName"])
                if not g: continue
                ft, a = r["assetGroupAsset"].get("fieldType", ""), r["asset"]
                t = (a.get("textAsset") or {}).get("text", "").strip()
                if ft in ("HEADLINE", "LONG_HEADLINE") and t: g["headlines"].append(t)
                elif ft == "DESCRIPTION" and t: g["descriptions"].append(t)
                elif ft in ("MARKETING_IMAGE", "SQUARE_MARKETING_IMAGE", "PORTRAIT_MARKETING_IMAGE") and a.get("imageAsset"):
                    g["images"].append(a["imageAsset"].get("fullSize", {}).get("url"))
                elif ft == "YOUTUBE_VIDEO" and a.get("youtubeVideoAsset"): g["videos"].append(a["youtubeVideoAsset"].get("youtubeVideoId"))
            ads += list(groups.values())
    return ads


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
        print("ads for the creatives page:", len(g.get("ads", [])))
        print("google_ads.enc written,", len(g["rows"]), "campaign-days", g["since"], "to", g["until"], "|", how)
        for k, v in sorted(tot.items()): print(f"  {k:12} Rs {v:12,.2f}")
    else:
        print(__doc__)
