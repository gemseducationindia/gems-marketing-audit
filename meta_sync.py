"""Meta lead forms -> Frappe CRM, every 30 minutes (Jay, 2 Dec 2026). Usage: python meta_sync.py plan|create
Reads every lead form on the GEMS Facebook Pages shared with the DataFetcher_Read system user (META_TOKEN, ads_read +
leads_retrieval), and creates a CRM lead for each Meta lead not already in the CRM (same Facebook lead id, phone or email).
The Google lead sheet sync (gems_sync.py, Claude scheduled tasks) keeps running as a backup; both dedupe by phone, so a
parent is created once by whichever runs first. This repo is public: the log shows CRM lead ids and counts only, no names,
phones or emails."""
import json, os, re, sys, time, collections, urllib.request, urllib.parse, urllib.error, datetime as dt

MODE = sys.argv[1] if len(sys.argv) > 1 else "plan"
# Leads created on Meta before this moment are left alone (the sync went live 2 Dec 2026; older ones came via the sheet).
SINCE = os.environ.get("META_SYNC_SINCE") or "2026-12-02T14:30:00+00:00"
LOOKBACK_DAYS = 3          # each run only asks Meta for the last few days, so it stays fast
G = "https://graph.facebook.com/v23.0/"
B = "https://gemseducation.m.frappe.cloud/api/resource/"
MT = os.environ["META_TOKEN"].strip()
H = {"Authorization": "token " + (os.environ.get("CRM_TOKEN") or os.environ.get("FRAPPE_TOKEN")).strip(), "Content-Type": "application/json"}

def http(url, data=None, method=None, tries=4):
    for k in range(tries):
        try:
            req = urllib.request.Request(url, data=data, method=method, headers=H if url.startswith(B) else {})
            return json.load(urllib.request.urlopen(req, timeout=90))
        except urllib.error.HTTPError as e:
            if e.code < 500 or k == tries - 1: raise
        except (urllib.error.URLError, ConnectionError, TimeoutError):
            if k == tries - 1: raise
        time.sleep(5 * (k + 1))
def meta(path, tok, **q):
    url, out = G + path + "?" + urllib.parse.urlencode({**q, "access_token": tok}), []
    while url:
        d = http(url); out += d.get("data", []); url = d.get("paging", {}).get("next")
    return out
def crm(path): return http(B + path)["data"]

# Facebook Page -> CRM territory. Pages not listed here (GEMS Education India: Adani programme forms) are skipped.
PAGES = {"1384642394728791": "GEMS Millennium School - Kalyan", "1409137158942518": "GEMS Millennium School - Vikhroli",
         "1397427050117444": "GEMS Modern Academy - Kochi", "1410444532146105": "GEMS Millennium School - Gurugram",
         "1260096693863058": "GEMS School of Excellence - Jodhpur", "1413122825207955": "GEMS Modern Academy - Coimbatore",
         "1375684312288967": "GEMS Millennium School - Raipur", "1253787004488927": "GEMS Millennium School - Indirapuram",
         "868149009712126": "GEMS Millennium School - Kochi", "494922277034787": "GEMS School of Excellence - Lucknow"}
def territory(page_id, campaign, form):
    t = PAGES.get(page_id)
    # the GMS Kochi Page also runs GMA Kochi forms now and then
    if t == "GEMS Millennium School - Kochi" and re.search(r"(?i)\bmodern\b|\bgma\b", f"{campaign} {form}".replace("_", " ")):
        return "GEMS Modern Academy - Kochi"
    return t

digits = lambda s: re.sub(r"\D", "", s or "")
def norm(h): return re.sub(r"[^a-z0-9]+", "_", (h or "").lower()).strip("_")
ALIAS = {"name": ["full_name", "parent_name", "parent_full_name", "parent_s_name", "name"],
         "first": ["first_name", "parent_first_name"], "last": ["last_name", "parent_last_name"],
         "phone": ["phone_number", "contact_number", "parent_phone", "mobile_number"],
         "email": ["email", "email_address", "parent_email"],
         "student": ["student_name", "student_full_name", "student_details", "student_s_name", "child_s_name"],
         "grade": ["grade", "grade_applying_for", "which_grade_are_you_applying_for", "class_applying_for", "class_applying_for_",
                   "select_admission_grade", "which_grade_are_you_seeking_admission_for_your_child", "grade_applying"],
         "curriculum": ["curriculum", "which_curriculum_are_you_interested_in"], "school": ["current_school"],
         "street": ["street_address"], "city": ["city"], "state": ["state"]}
MAPPED = {a for v in ALIAS.values() for a in v} | {"phone_number_verified"}
GR = {"nursery": "Nursery", "junior_kg": "Junior KG", "jr_kg": "Junior KG", "kg_1": "Junior KG", "lkg": "Junior KG",
      "senior_kg": "Senior KG", "sr_kg": "Senior KG", "kg_2": "Senior KG", "ukg": "Senior KG",
      "pre_kindergarten": "Pre-Kindergarten", "pre_k": "Pre-Kindergarten", "pre_kg": "Pre-Kindergarten"}
VALID_GR = set(GR.values()) | {f"Grade {i}" for i in range(1, 13)}
CURRICULA = {"cbse": "CBSE", "ib": "IB", "cambridge_igcse": "Cambridge IGCSE", "igcse": "Cambridge IGCSE",
             "cambridge": "Cambridge IGCSE", "icse": "ICSE", "montessori": "Montessori"}
JUNK = {"", "na", "n_a", "no_school", "none", "nil", "no", "test", "ok", "okay", "yes"}
def grade(g):
    if (g or "").strip() in VALID_GR: return g.strip()
    n = norm(g)
    if n in GR: return GR[n]
    m = re.match(r"(?:grade|class)_?(\d+)", n)
    return f"Grade {int(m.group(1))}" if m and 1 <= int(m.group(1)) <= 12 else None
def tc(s):
    s = " ".join((s or "").split())
    return " ".join(w.capitalize() if (w.islower() or w.isupper()) and w.isalpha() else w for w in s.split(" ")) if s else s
def phone(p):
    d = digits(p)
    if len(d) == 12 and d.startswith("91"): d = d[2:]
    elif len(d) == 11 and d.startswith("0"): d = d[1:]
    if len(d) == 10 and d[0] in "6789": return d, d
    if re.match(r"(971|966|974|965|968|973|44|65|61|64|1)\d{8,11}$", d) and 11 <= len(d) <= 13: return "+" + d, d[-10:]
    return None, None
def clean(v, own=""):
    v = " ".join((v or "").split())
    if norm(v) in JUNK or len(v) <= 1 or v.isdigit() or "call me" in v.lower() or v.lower() == own.lower(): return ""
    return v
def student(s, parent):
    s = tc(clean(s, parent))
    if re.fullmatch(r"[\d.+ yearsYEARS-]*", s or "x"): return ""
    if len(s) > 60 or re.search(r"(?i)\?|\.\.|\b(i|i'm|my|is|am|need|what|should|currently|studying|want|know|enquir\w*|school|class)\b", s): return ""
    if re.search(r"(?i)\d|admission|location|pls|please|baby|details|^boy$|^girl$|^hi+$|^hello$|^ok$|^okay$|^yes$", s): return ""
    if norm(s).replace("_", "") == norm(parent).replace("_", ""): return ""
    return s

# ---- CRM state
LEADS = crm("CRM%20Lead?limit_page_length=0&fields=" + urllib.parse.quote(json.dumps(["name", "mobile_no", "email", "facebook_lead_id"])))
P, E, F = set(), set(), set()
for l in LEADS:
    if len(digits(l["mobile_no"])) >= 10: P.add(digits(l["mobile_no"])[-10:])
    if l["email"]: E.add(l["email"].strip().lower())
    if l["facebook_lead_id"]: F.add(l["facebook_lead_id"])
TERR = {t["name"] for t in crm("CRM%20Territory?limit_page_length=0")}

# ---- Meta leads
since_ts = max(dt.datetime.fromisoformat(SINCE).timestamp(), time.time() - LOOKBACK_DAYS * 86400)
flt = json.dumps([{"field": "time_created", "operator": "GREATER_THAN", "value": int(since_ts)}])
plan, stats = [], collections.Counter()
for pg in meta("me/accounts", MT, fields="id,name,access_token", limit=100):
    if pg["id"] not in PAGES:
        if pg["id"] != "567032546498490": print("! Page not mapped to a campus, skipped:", pg["id"])
        continue
    for form in meta(pg["id"] + "/leadgen_forms", pg["access_token"], fields="id,name", limit=200):
        for x in meta(form["id"] + "/leads", pg["access_token"], limit=500, filtering=flt,
                      fields="id,created_time,field_data,campaign_name,adset_name,ad_name,platform,is_organic,form_id"):
            fd = [(d["name"], " ".join((d.get("values") or [""])[0].split())) for d in x.get("field_data", [])]
            g = lambda k: next((v for n, v in fd if norm(n) in ALIAS[k] and v), "")
            terr = territory(pg["id"], x.get("campaign_name", ""), form["name"])
            stats[(terr, "meta leads")] += 1
            if "<test lead" in json.dumps(fd).lower() or any(norm(v) == "test" for n, v in fd if norm(n) in ALIAS["name"] + ALIAS["student"]):
                stats[(terr, "test, skipped")] += 1; continue
            mob, key = phone(g("phone"))
            email = g("email") if "@" in g("email") else ""
            if x["id"] in F or (key and key in P) or (email and email.lower() in E):
                stats[(terr, "already in CRM")] += 1; continue
            if not mob and not email:
                stats[(terr, "no valid phone/email")] += 1; print("! no valid phone/email, Meta lead", x["id"]); continue
            if terr not in TERR:
                stats[(terr, "territory missing in CRM")] += 1; continue
            name = tc(g("name") or (g("first") + " " + g("last")).strip()) or "Meta lead"
            parts = name.split()
            src = "Instagram Ads" if x.get("platform") == "ig" else "Meta Ads"
            lead = {"first_name": " ".join(parts[:-1]) if len(parts) > 1 else name, "last_name": parts[-1] if len(parts) > 1 else "",
                    "lead_name": name, "student_name": student(g("student"), name), "email": email, "mobile_no": mob,
                    "grade_applied": grade(g("grade")), "current_school": clean(g("school"), name),
                    "curriculum": CURRICULA.get(norm(g("curriculum"))), "territory": terr, "status": "New",
                    "academic_year": "2027-28", "admission_type": "Normal", "source": src, "first_source": src, "last_source": src,
                    "marketing_type": "ATL", "utm_campaign": x.get("campaign_name") or form["name"], "utm_content": x.get("ad_name"),
                    "utm_term": x.get("adset_name"), "facebook_lead_id": x["id"], "facebook_form_id": form["id"]}
            lead = {k: v for k, v in lead.items() if v}
            qa = [(n, v) for n, v in fd if norm(n) not in MAPPED and v]
            addr = ", ".join(v for v in (g("street"), g("city"), g("state")) if v)
            lead["_note"] = (qa, addr, form["name"], x["created_time"])
            plan.append(lead)
            F.add(x["id"]); key and P.add(key); email and E.add(email.lower())
            stats[(terr, "new")] += 1

for (t, k), v in sorted(stats.items(), key=lambda i: (str(i[0][0]), i[0][1])): print(f"{str(t):40} {k:24} {v}")
print("NEW:", len(plan))

def nice(t):
    t = re.sub(r"\bi\b", "I", " ".join(t.replace("_", " ").split()).rstrip(".,"))
    return t[:1].upper() + t[1:]
if MODE == "create":
    for p in plan:
        qa, addr, form, created = p.pop("_note")
        try:
            d = http(B + "CRM%20Lead", json.dumps(p).encode(), "POST", tries=1)["data"]
        except urllib.error.HTTPError as e:
            print("FAIL Meta lead", p["facebook_lead_id"], e.code, re.sub(r"\d{6,}|\S+@\S+", "…", e.read().decode()[:200])); continue
        print("CREATED", d["name"], "|", p["territory"], "|", p["source"])
        ist = (dt.datetime.fromisoformat(created.replace("+0000", "+00:00")) + dt.timedelta(hours=5, minutes=30)).strftime("%-d %b %Y, %-I:%M %p")
        body = f"<p>Meta lead form <b>{form}</b>, filled {ist} IST.</p>" + "".join(f"<p><b>{nice(q)}</b><br>{nice(a)}</p>" for q, a in qa) \
               + (f"<p>Address given: {addr}</p>" if addr else "")
        title = ("Event RSVP: " if qa and re.search(r"(?i)attend|event|rsvp", qa[0][0]) else "Lead form: ") + (nice(qa[0][1]) if qa else form)
        try: http(B + "FCRM%20Note", json.dumps({"title": title[:140], "content": body, "reference_doctype": "CRM Lead",
                                                  "reference_docname": d["name"]}).encode(), "POST", tries=1)
        except urllib.error.HTTPError as e: print("NOTE FAIL", d["name"], e.code)
