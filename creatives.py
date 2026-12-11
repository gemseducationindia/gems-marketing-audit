"""Meta creative analysis: every Meta ad that ran since 1 Sep 2026, with its creative (picture, headline and text), grouped by
campaign and campus, with Meta's numbers (spend, impressions, reach, clicks, leads) and the CRM's leads, visits and enrolments
for the campaign. Built from the Meta Marketing API (META_TOKEN) inside build_audit.py; publish.py encrypts it per login into
docs/c-*.enc (only that login's campuses), read by docs/creatives/.

Based on the "GEMS Campaign Live Sheet" a colleague of Jay built (Dec 2026): the creative shown for a campaign is its
highest-spend ad, and its campaign-to-campus overrides are in meta_campaign_campus.json (used when the campaign, ad set and
ad account names don't name a campus).
"""
import base64, io, json, os, re, urllib.error, urllib.parse, urllib.request
from concurrent.futures import ThreadPoolExecutor

HERE = os.path.dirname(os.path.abspath(__file__))
GRAPH = "https://graph.facebook.com/v23.0/"
SINCE = "2026-09-01"
CREATIVE = ("creative.thumbnail_width(480).thumbnail_height(480){thumbnail_url,image_url,video_id,title,body,"
            "object_story_spec,asset_feed_spec}")


ERR = {}   # first error of each kind, printed in the run log (Meta's message only, never the URL, which holds the token)


def _one(path, **q):
    url = GRAPH + path + "?" + urllib.parse.urlencode({**q, "access_token": os.environ["META_TOKEN"].strip()})
    for k in range(3):
        try: return json.load(urllib.request.urlopen(url, timeout=120))
        except urllib.error.HTTPError as e:
            try: msg = json.load(e).get("error", {}).get("message", "")
            except Exception: msg = ""
            ERR.setdefault("graph %s" % e.code, msg[:200])
            if e.code < 500: return {}
        except Exception as e:
            ERR.setdefault("graph " + type(e).__name__, str(e)[:120])
    return {}


def _many(ids, fields):
    """{id: object}, one call per id (Meta dropped the ?ids= batch lookup in v26), 8 at a time."""
    ids = list(ids)
    with ThreadPoolExecutor(8) as ex:
        return {i: o for i, o in zip(ids, ex.map(lambda i: _one(i, fields=fields), ids)) if o}


def _text(cr):
    """(headline, ad text) of a creative: plain creatives carry title/body; dynamic and page-post ones keep them in the specs."""
    title, body = (cr.get("title") or "").strip(), (cr.get("body") or "").strip()
    oss = cr.get("object_story_spec") or {}
    for part in (oss.get("link_data") or {}, oss.get("video_data") or {}):
        title = title or (part.get("name") or part.get("title") or "").strip()
        body = body or (part.get("message") or "").strip()
    afs = cr.get("asset_feed_spec") or {}
    title = title or next((t.get("text", "").strip() for t in afs.get("titles") or [] if t.get("text")), "")
    body = body or next((t.get("text", "").strip() for t in afs.get("bodies") or [] if t.get("text")), "")
    body = re.sub(r"\s+", " ", body)
    return title, (body[:280].rsplit(" ", 1)[0] + "…") if len(body) > 280 else body


def _picture(url):
    from PIL import Image
    try:
        raw = urllib.request.urlopen(urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0"}), timeout=60).read()
        im = Image.open(io.BytesIO(raw)).convert("RGB"); im.thumbnail((320, 320))
        b = io.BytesIO(); im.save(b, "JPEG", quality=66, optimize=True)
        return base64.b64encode(b.getvalue()).decode()
    except Exception as e:
        ERR.setdefault("picture " + type(e).__name__, str(e)[:120])
        return None


def build(meta_get, meta_campus, campuses, labels, L, label_of, diag):
    """meta_get / meta_campus: build_audit.py's Meta helpers. label_of(campus, campaign name) -> the campaign's name as the
    CRM tags it (the same mapping the funnel uses). L: lead records (campus at 1, campaign label at 11, visit done at 7,
    enrolled at 15). Returns {"since", "until", "campaigns": [...]} with campus as an index into campuses."""
    import datetime as dt
    ovr = json.load(open(os.path.join(HERE, "meta_campaign_campus.json")))
    today = (dt.datetime.utcnow() + dt.timedelta(hours=5, minutes=30)).date().isoformat()
    ads, skipped, accts = [], {}, set()
    for a in meta_get("me/adaccounts", fields="name,account_id", limit=100):
        for r in meta_get("act_%s/insights" % a["account_id"], level="ad", limit=500,
                          time_range=json.dumps({"since": SINCE, "until": today}),
                          fields="campaign_id,campaign_name,adset_name,ad_id,ad_name,spend,impressions,reach,clicks,actions"):
            if not int(r.get("impressions") or 0): continue
            if re.search(r"\bhiring\b|\brecruit", r["campaign_name"], re.I): continue   # recruitment ads (Jay, 1 Dec)
            camp = meta_campus(r["campaign_name"], a["name"], r.get("adset_name") or "") or ovr.get(r["campaign_id"])
            if camp not in campuses:
                skipped[r["campaign_name"]] = skipped.get(r["campaign_name"], 0) + int(r["impressions"]); continue
            ads.append((camp, r)); accts.add(a["account_id"])
    for k, v in skipped.items(): diag("CREATIVES no campus", k, v)

    # creatives, 50 ads per call
    ids = [r["ad_id"] for _, r in ads]
    # each ad account's ads with their creatives (any status, so paused and archived ads are found), then one call per ad left
    cr, want = {}, set(ids)
    STATUS = json.dumps(["ACTIVE", "PAUSED", "ARCHIVED", "CAMPAIGN_PAUSED", "ADSET_PAUSED", "DISAPPROVED", "WITH_ISSUES", "IN_PROCESS"])
    for acct in sorted(accts):
        try:
            for o in meta_get("act_%s/ads" % acct, fields="id," + CREATIVE, effective_status=STATUS, limit=100):
                if o.get("id") in want: cr[o["id"]] = o
        except BaseException as e:
            ERR.setdefault("ads list " + type(e).__name__, str(e)[:200])
    cr.update(_many([i for i in ids if i not in cr], CREATIVE))
    vids = sorted({(cr.get(i) or {}).get("creative", {}).get("video_id") for i in ids} - {None})
    vinfo = _many(vids, "picture,permalink_url")
    print("Meta creatives: creative found for", sum(1 for i in ids if (cr.get(i) or {}).get("creative")), "of", len(ids), "ads,", len(vids), "videos")

    def one_ad(item):
        camp, r = item
        c = (cr.get(r["ad_id"]) or {}).get("creative", {}); vid = c.get("video_id"); v = vinfo.get(vid) or {}
        link = v.get("permalink_url") or ""
        if link.startswith("/"): link = "https://www.facebook.com" + link
        url = c.get("image_url") or c.get("thumbnail_url") or v.get("picture")
        title, body = _text(c)
        return dict(campus=camp, cid=r["campaign_id"], campaign=r["campaign_name"].replace("\n", " ").strip(),
                    adset=(r.get("adset_name") or "").strip(), ad=(r.get("ad_name") or "").strip(), title=title, body=body,
                    img=_picture(url) if url else None, video=link or None, kind="video" if vid else "image",
                    spend=round(float(r.get("spend") or 0), 2), impr=int(r.get("impressions") or 0), reach=int(r.get("reach") or 0),
                    clicks=int(r.get("clicks") or 0),
                    leads=sum(int(x["value"]) for x in r.get("actions", []) if x["action_type"] == "lead"))   # "lead" only, never lead_grouped
    with ThreadPoolExecutor(8) as ex: rows = list(ex.map(one_ad, ads))

    # CRM leads (bulk imports and Physical form leads are already out of L), visits done and enrolments by campus and campaign tag
    crm = {}
    for x in L:
        k = crm.setdefault((x[1], labels[x[11]]), [0, 0, 0]); k[0] += 1; k[1] += x[7]; k[2] += x[15]
    out = {}
    for a in rows:
        k = (a["campus"], a["cid"])
        if k not in out:
            ci = campuses.index(a["campus"]); tag = label_of(a["campus"], a["campaign"])
            boosted = bool(re.match(r"(instagram|facebook) post\b", a["campaign"], re.I))
            out[k] = dict(campus=ci, name=a["campaign"], tag=tag, boosted=boosted, ads=[],
                          crm=[0, 0, 0] if boosted else crm.get((ci, tag), [0, 0, 0]))
        out[k]["ads"].append({x: a[x] for x in ("adset", "ad", "title", "body", "img", "video", "kind", "spend", "impr", "reach", "clicks", "leads")})
    camps = []
    for c in out.values():
        c["ads"].sort(key=lambda a: (-a["spend"], -a["impr"]))
        for f in ("spend", "impr", "clicks", "leads"): c[f] = sum(a[f] for a in c["ads"])
        c["spend"] = round(c["spend"], 2)
        camps.append(c)
    camps.sort(key=lambda c: -c["impr"])
    for k, v in ERR.items(): print("Meta creatives error:", k, v)
    print("Meta creatives:", len(rows), "ads in", len(camps), "campaigns,", sum(1 for a in rows if a["img"]), "pictures")
    return dict(since=SINCE, until=today, campaigns=camps)


GTYPE = {"RESPONSIVE_SEARCH_AD": "Search ad", "DEMAND_GEN_MULTI_ASSET_AD": "Demand Gen image ad", "DEMAND_GEN_VIDEO_RESPONSIVE_AD": "Demand Gen video ad",
         "VIDEO_RESPONSIVE_AD": "YouTube video ad", "RESPONSIVE_DISPLAY_AD": "Display ad", "IMAGE_AD": "Image ad", "ASSET_GROUP": "Performance Max asset group"}


def build_google(g, ga_campus, label_of, campuses, labels, L):
    """Google ads (google_ads.py pull_ads, inside google_ads.enc) in the same shape as build()'s Meta campaigns. Search ads have no
    picture: the page draws them as a search result from their headlines and descriptions. Conversions are Google's own count."""
    crm = {}
    for x in L:
        k = crm.setdefault((x[1], labels[x[11]]), [0, 0, 0]); k[0] += 1; k[1] += x[7]; k[2] += x[15]
    def one(a):
        vid = (a.get("videos") or [None])[0]
        img = None   # the first picture that loads: the ad's images, then its videos' YouTube thumbnails
        for u in (a.get("images") or []) + ["https://i.ytimg.com/vi/%s/hqdefault.jpg" % v for v in a.get("videos") or []]:
            img = _picture(u)
            if img: break
        kind = "search" if a["type"] == "RESPONSIVE_SEARCH_AD" else "video" if vid else "image"
        hl, ds = a.get("headlines") or [], a.get("descriptions") or []
        return dict(adset=a.get("group", ""), ad=GTYPE.get(a["type"], a.get("name") or "Ad"), title=" | ".join(hl[:3]), body=ds[0] if ds else "",
                    hl=hl[:15], ds=ds[:4], url=a.get("url", ""), path=a.get("path", ""), img=img,
                    video="https://www.youtube.com/watch?v=" + vid if vid else None, kind=kind, spend=a["cost"], impr=a["impr"], reach=0,
                    clicks=a["clicks"], leads=a["conv"])
    with ThreadPoolExecutor(8) as ex: built = list(ex.map(one, g))
    out, skipped = {}, {}
    for a, b in zip(g, built):
        camp = ga_campus(a["key"], a["campaign"])
        if camp not in campuses: skipped[a["campaign"]] = skipped.get(a["campaign"], 0) + a["cost"]; continue
        k = (camp, a["cid"])
        if k not in out:
            ci = campuses.index(camp); tags = sorted(set(label_of(camp, a["campaign"], a["ctype"])))   # a renamed campaign has two tags
            tot = [sum(crm.get((ci, t), [0, 0, 0])[i] for t in tags) for i in range(3)]
            out[k] = dict(campus=ci, name=a["campaign"], tag=" / ".join(tags), boosted=False, ads=[], crm=tot)
        out[k]["ads"].append(b)
    camps = []
    for c in out.values():
        c["ads"].sort(key=lambda a: (-a["spend"], -a["impr"]))
        for f in ("spend", "impr", "clicks", "leads"): c[f] = round(sum(a[f] for a in c["ads"]), 2)
        camps.append(c)
    camps.sort(key=lambda c: -c["impr"])
    for k, v in ERR.items(): print("Google creatives error:", k, v)
    print("Google creatives:", len(built), "ads in", len(camps), "campaigns,", sum(1 for b in built if b["img"]), "pictures; no campus:", skipped)
    return camps


def subset(cre, cmap):
    """Only the allowed campuses' campaigns, campus re-indexed as publish.py does for the funnel."""
    pick = lambda cs: [dict(c, campus=cmap[c["campus"]]) for c in cs if c["campus"] in cmap]
    return dict(cre, campaigns=pick(cre.get("campaigns", [])), google=pick(cre.get("google", [])))
