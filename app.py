"""Bikash Agarwal Voice LR - bolkar Transport LR (Bilty) bharein.
Mic -> Whisper (Hindi) -> Claude (fields) -> editable form -> SQLite -> PDF."""
import io, json, re, sqlite3, difflib, datetime as dt
import pandas as pd
import re
import streamlit as st
from reportlab.lib.pagesizes import A4, landscape
from reportlab.pdfgen import canvas

st.set_page_config(page_title="Bikash Agarwal - Voice LR", page_icon="🚚", layout="centered")
try:
    S = dict(st.secrets)
except Exception:
    S = {}
DEFAULTS = {   # secrets / Company Details mein kuch na ho to ye chhapta hai (invoice aur LR copy se)
    "COMPANY_NAME": "BIKASH AGARWAL",
    "LR_ADDR1": "2ND FLOOR, FLAT NO. 2E, GOLDEN APARTMENT",
    "LR_ADDR2": "SHIVMANDIR ROAD, PUNJABI PARA, SILIGURI",
    "COMPANY_ADDRESS": "2ND FLOOR, FLAT NO 2/E, Golden Apartment, Shiv Mandir Road, Punjabi Para, Siliguri, Darjeeling, West Bengal, 734001",
    "GSTIN": "19AKPPA0835L1ZY", "MOBILES": "9749014142", "EMAIL": "bikash_dudu56@yahoo.com", "JURISDICTION": "Siliguri",
    "BANK_NAME": "STATE BANK OF INDIA", "BANK_AC": "44598843816", "BANK_BRANCH": "MANGAL DEEP,HC ROAD,SILIGURI", "BANK_IFSC": "SBIN0000184",
    "LR_COPIES": "ORIGINAL,DUPLICATE,TRIPLICATE", "LR_COPY_LABELS": "Consignor Copy,Consignee Copy,Transporter Copy",
    "PAY_LABEL": "Mood of Payment", "LR_START": "1", "BILL_START": "17", "BILL_HSN": "996812", "BILL_TERMS": "CREDIT",
    "BILL_TITLE": "TRANSPORTATION FOR", "WA_TO": "919749014142",
}
import os
TABLE = str(S.get("LR_TABLE") or "lr_bikash").strip()   # Supabase table - har customer ki alag
PW_ROW = "__APP_PASSWORD__"   # Supabase mein password ka hash isi naam ki row mein (LR list mein nahi dikhti)
DB = os.path.join(os.path.dirname(os.path.abspath(__file__)), "lr.db")

# ---------- database ----------
def db():
    c = sqlite3.connect(DB)
    c.execute("create table if not exists parties(name text primary key)")
    c.execute("create table if not exists settings(k text primary key, v text)")
    c.execute("""create table if not exists lr(id integer primary key autoincrement,
        lr_no text, date text, consignor text, consignee text, frm text, to_ text,
        truck text, packages text, packing text, descr text, weight text, cweight text,
        ftype text, freight text, advance text, created text)""")
    have = [r[1] for r in c.execute("pragma table_info(lr)")]
    for col in ("rate", "stch", "gench", "value", "invoice", "items", "data", "updated"):
        if col not in have:
            c.execute(f"alter table lr add column {col} text")
    return c

def parties():
    with db() as c:
        return [r[0] for r in c.execute("select name from parties order by name") if r[0]]

def cfg(key, default=""):
    """Pehle app ki Company Details (database), phir secrets.toml, phir default."""
    with db() as c:
        r = c.execute("select v from settings where k=?", (key,)).fetchone()
    return r[0] if r and r[0] not in (None, "") else str(S.get(key) or DEFAULTS.get(key, default) or "")

# ---------- LR storage (laptop: SQLite file | online: Supabase, taaki restart par LR na mitein) ----------
def _sb():
    u, k = str(S.get("SUPABASE_URL", "")).strip().rstrip("/"), str(S.get("SUPABASE_KEY", "")).strip()
    if not (u and k):
        return None
    h = {"apikey": k, "Content-Type": "application/json"}
    if not k.startswith("sb_"):   # purani (JWT) keys ko Authorization bhi chahiye; naye sb_secret_/sb_publishable_ keys ko nahi
        h["Authorization"] = "Bearer " + k
    return u, h

def storage_mode():
    return "Supabase (online, surakshit)" if _sb() else "Is computer ki file (lr.db)"

def _chk(r):
    if r.status_code >= 400:
        raise RuntimeError(f"Supabase {r.status_code}: {r.text[:300]}")

def lr_pack(d):
    o = {k: d.get(k, "") for k in KEYS + ["cweight", "date", "ftype", "wunit", "cunit", "consignor_gst", "consignee_gst", "po_no", "rate", "runit"]}
    o["sign"] = bool(d.get("sign", True)); o["items"] = d.get("items") or []
    if d.get("bill"):
        o["bill"] = d["bill"]
    if d.get("billed_in"):   # ye LR kisi doosri LR ke bill mein juda hai
        o["billed_in"] = d["billed_in"]
    if d.get("no_lr"):       # bina LR ka bill (sirf invoice)
        o["no_lr"] = True
    return o

def _from_row(r):
    if r.get("data"):
        d = json.loads(r["data"])
    else:   # purane LR (jo naye format se pehle save hue)
        d = {k: r.get(k) or "" for k in KEYS + ["date", "ftype"]}
        d["frm"], d["to"] = r.get("frm") or "", r.get("to_") or ""
        d["items"] = json.loads(r["items"]) if r.get("items") else [{"packages": r.get("packages") or "", "packing": r.get("packing") or "", "descr": r.get("descr") or ""}]
        d["sign"] = True
    d.setdefault("wunit", "KG"); d.setdefault("cunit", "KG")
    for k in KEYS + ["date", "ftype"]:
        d.setdefault(k, "")
    d["packages"], d["packing"], d["descr"] = items_summary(d["items"])
    d["_updated"] = r.get("updated") or r.get("created") or ""
    return d

def _sb_rows(q):
    """Supabase ek baar mein 1000 row deta hai - saari rows page karke laao."""
    import requests
    u, h = _sb(); out = []
    while True:
        r = requests.get(f"{u}/rest/v1/{TABLE}?{q}&limit=1000&offset={len(out)}", headers=h, timeout=20)
        _chk(r); b = r.json(); out += b
        if len(b) < 1000:
            return out

def _lr_all_raw():
    """Saare saved LR, sabse naya pehle."""
    sb = _sb()
    if sb:
        return [_from_row({"data": x["data"], "updated": x.get("updated")}) for x in _sb_rows("select=lr_no,data,updated&order=updated.desc,lr_no.asc") if not str(x.get("lr_no", "")).startswith("__")]
    with db() as c:
        c.row_factory = sqlite3.Row
        rows = [dict(x) for x in c.execute("select * from lr order by coalesce(updated, created) desc, id desc")]
    return [_from_row(x) for x in rows]

NOLR_PRE = "BINA-LR-"   # bina LR wale bill ki andar ki entry (LR list / register mein nahi dikhti)

def is_nolr(x):
    return bool((x or {}).get("no_lr")) or str((x or {}).get("lr_no", "")).startswith(NOLR_PRE)

def lr_show(no):
    """Bill / PDF par LR number; bina LR wale bill mein khaali."""
    return "" if str(no or "").startswith(NOLR_PRE) else str(no or "")

def lr_all(with_nolr=False):
    """Saare saved LR, sabse naya pehle. with_nolr=True: bina LR wale bill bhi."""
    out = _lr_all_raw()
    return out if with_nolr else [x for x in out if not is_nolr(x)]

def _norm_no(no):
    return str(no or "").strip().upper()

def lr_exists(no):
    n = _norm_no(no)
    return bool(n) and any(_norm_no(x["lr_no"]) == n for x in lr_all(True))

@st.cache_data(ttl=60, show_spinner=False)
def lr_numbers():
    """Live duplicate warning ke liye saved LR numbers (1 min cache, save par turant refresh)."""
    try:
        return {_norm_no(x["lr_no"]) for x in lr_all()}
    except Exception:
        return set()

def lr_get(no):
    """Ek saved LR (ya None)."""
    n = _norm_no(no)
    try:
        return next((x for x in lr_all(True) if _norm_no(x["lr_no"]) == n), None)
    except Exception:
        return None

def lr_save(d):
    """Naya LR jodta hai ya wahi LR number ho to usi ko update karta hai."""
    if "bill" not in d or "billed_in" not in d:   # LR edit karne par uska bill / bill ka link na mite
        old = lr_get(d.get("lr_no")) or {}
        d = dict(d)
        if "bill" not in d and old.get("bill"):
            d["bill"] = old["bill"]
        if "billed_in" not in d and old.get("billed_in"):
            d["billed_in"] = old["billed_in"]
    data = json.dumps(lr_pack(d), ensure_ascii=False)
    now = dt.datetime.now().isoformat(timespec="seconds")
    with db() as c:
        for p in (x for x in (d["consignor"], d["consignee"]) if str(x).strip()):
            c.execute("insert or ignore into parties values(?)", (p,))
    sb = _sb()
    if sb:
        import requests
        h = dict(sb[1]); h["Prefer"] = "resolution=merge-duplicates"
        r = requests.post(sb[0] + "/rest/v1/" + TABLE + "?on_conflict=lr_no", headers=h, timeout=20,
                          json={"lr_no": d["lr_no"], "data": data, "updated": dt.datetime.utcnow().isoformat(timespec="seconds") + "Z"})
        _chk(r)
        lr_numbers.clear()
        party_names.clear(); place_names.clear(); truck_names.clear()
        remember_gst(d)
        return
    cols = ["lr_no", "date", "consignor", "consignee", "frm", "to_", "truck", "packages", "packing", "descr",
            "weight", "cweight", "ftype", "freight", "advance", "value", "invoice"]
    vals = [wtxt(d, "weight") if c_ == "weight" else wtxt(d, "cweight") if c_ == "cweight" else d.get("to" if c_ == "to_" else c_, "") for c_ in cols]
    vals += [json.dumps(d.get("items") or [], ensure_ascii=False), data, now]
    with db() as c:
        row = c.execute("select id from lr where lr_no=?", (d["lr_no"],)).fetchone()
        if row:
            c.execute("update lr set " + ",".join(f"{x}=?" for x in cols + ["items", "data", "updated"]) + " where id=?", vals + [row[0]])
        else:
            c.execute(f"insert into lr({','.join(cols)},items,data,updated,created) values({','.join('?' * (len(cols) + 4))})", vals + [now])
    lr_numbers.clear()
    party_names.clear(); place_names.clear(); truck_names.clear()
    remember_gst(d)

def next_lr_no():
    pre = cfg("LR_PREFIX", "")
    try:
        nums = [int(m.group(1)) for x in lr_all() if (m := re.fullmatch(re.escape(pre) + r"(\d+)", str(x["lr_no"]).strip()))]
    except Exception:
        nums = []
    try:
        start = int(cfg("LR_START", "1") or 1)
    except ValueError:
        start = 1
    return f"{pre}{max(nums + [start - 1]) + 1:03d}"

CHARGES = ("hamali", "risk", "stat", "dd", "coll")
def lr_charges(d):
    return round(sum(num(d.get(k)) for k in CHARGES), 2)
def lr_total(d):
    """Freight + Hamali + Risk + Statistical + DD + Collection."""
    return round(num(d.get("freight")) + lr_charges(d), 2)

def match_party(name):
    if not name:
        return name
    p = parties()
    low = {x.lower(): x for x in p}
    m = difflib.get_close_matches(name.lower(), list(low), n=1, cutoff=0.75)
    return low[m[0]] if m else name

# ---------- voice + AI ----------
# Model band ho jaaye (404) to agle model par apne aap chala jaata hai
GEM_MODELS = [m for m in [S.get("GEMINI_MODEL"), "gemini-3.5-flash-lite", "gemini-flash-latest"] if m]

@st.cache_resource
def _gem():
    # client ko cache mein sambhal ke rakhte hain, warna request ke beech band ho jaata hai
    from google import genai
    return genai.Client(api_key=S["GEMINI_API_KEY"])

def _gen(**kw):
    last = None
    for m in GEM_MODELS:
        try:
            return _gem().models.generate_content(model=m, **kw)
        except Exception as e:
            last = e
            if "404" in str(e) or "NOT_FOUND" in str(e):
                continue
            raise
    raise last

def transcribe(audio_bytes, mime="audio/wav", name="voice.wav"):
    if S.get("GEMINI_API_KEY"):
        from google.genai import types
        r = _gen(contents=[
            "Transcribe this Hindi/Hinglish/Bengali/Nepali transport LR dictation exactly. "
            "Write names in English letters, numbers as digits. Return only the text.",
            types.Part.from_bytes(data=audio_bytes, mime_type=mime)])
        return r.text.strip()
    from openai import OpenAI
    cl = OpenAI(api_key=S["OPENAI_API_KEY"])
    r = cl.audio.transcriptions.create(
        model="whisper-1", file=(name, audio_bytes), language="hi",
        prompt="Transport LR bilty: from, to, consignor, consignee, packages, wooden box, "
               "weight kg, freight, TBB, To Pay, Paid, truck number, advance")
    return r.text

PROMPT = """Extract transport LR (consignment note) fields from the spoken text (Hindi/Hinglish/Bengali/Nepali/English).
Return ONLY a JSON object with these keys; use "" if not said, never guess:
lr_no, date (YYYY-MM-DD or ""), consignor, consignee, frm, to, truck (uppercase, no spaces, e.g. SK02D0566),
items (LIST, one entry per different goods/item mentioned; each entry is an object with: packages (number), packing (e.g. bag, wooden box, bori, drum), descr (goods name); example: "320 bag cement aur 5 bundle sariya" gives two entries), weight (actual weight, number exactly as said, do NOT convert), wunit (unit of actual weight: "KG", "MT" (ton/tonne/metric ton) or "Fixed" if the weight is said to be fixed; "" if not said), cweight (charged weight, only if charged weight is said separately), cunit (unit of charged weight: "KG", "MT" or "Fixed"; "" if not said),
rate (rate in rupees, number), runit (what the rate is per: "BAG" for per bag/package/nag, "MT" for per ton, "KG" for per kg, "FIXED" for a fixed/lump-sum rate; "" if not said),
ftype (one of TBB, To Pay, Paid, or ""; TBB means "to be billed"), freight (total freight rupees number, only if the total is said; do not calculate it), advance (rupees number), hamali, risk (risk charge), stat (statistical charge), dd (door delivery / DD charge), coll (collection charge) (all rupees numbers), value (declared value of goods as said), invoice (INVOICE NUMBER(S) / bill number of the goods as text, several separated by comma), inv_dt (invoice date as DD-MM-YYYY), inv_amt (invoice amount, number), waybill (way bill / e-way bill number), waybill_date (DD-MM-YYYY), marks (private marks on the goods), paymode (mode of payment, e.g. CREDIT, CASH), remarks.
If a weight has no unit said, leave its unit "". Write names in English letters. Text: """

def extract(text):
    if S.get("GEMINI_API_KEY"):
        from google.genai import types
        r = _gen(contents=PROMPT + text,
            config=types.GenerateContentConfig(response_mime_type="application/json"))
        raw = r.text
    else:
        import anthropic
        cl = anthropic.Anthropic(api_key=S["ANTHROPIC_API_KEY"])
        m = cl.messages.create(model=S.get("CLAUDE_MODEL", "claude-haiku-5-5"), max_tokens=1200,
                               messages=[{"role": "user", "content": PROMPT + text}])
        raw = m.content[0].text
    raw = re.sub(r"^```(?:json)?|```$", "", raw.strip(), flags=re.M).strip()
    return json.loads(raw)

# ---------- Party GST (ek baar daala to yaad rehta hai) ----------
GSTIN_RE = re.compile(r"^\d{2}[A-Z]{5}\d{4}[A-Z][1-9A-Z]Z[0-9A-Z]$")

def _pkey(name):
    return re.sub(r"\s+", " ", str(name or "")).strip().upper()

def gst_master():
    """{PARTY NAAM: GSTIN} - bill wali party list se."""
    try:
        return {k: v.get("gstin", "") for k, v in bill_parties().items() if v.get("gstin")}
    except Exception:
        return {}

def remember_gst(d):
    """LR save hone par Consignor/Consignee ka GSTIN party list mein yaad rakho (address/GST type wahi rehte hain)."""
    try:
        p = bill_parties(); changed = False
        for who in ("consignor", "consignee"):
            nm, g = str(d.get(who, "") or "").strip(), str(d.get(who + "_gst", "") or "").strip().upper()
            if not nm or not g:
                continue
            rec = p.get(_pkey(nm), {"name": nm, "addr": "", "tax": "FCM18"})
            if rec.get("gstin") != g:
                rec["gstin"] = g
                code = state_of(g)[0]
                if code in GST_STATES:
                    rec["state"] = code
                p[_pkey(nm)] = rec; changed = True
        if changed:
            kv_set(PARTY_KEY, json.dumps(p, ensure_ascii=False)); party_names.clear(); place_names.clear(); truck_names.clear()
    except Exception:
        pass   # GST yaad na rahe to bhi LR save ho jaana chahiye

def _party_gst_cb(who):
    """Consignor/Consignee ka naam badla to uska saved GSTIN bhar do (na mile to khaali)."""
    ss = st.session_state
    k = "f_cnor_gst" if who == "consignor" else "f_cnee_gst"
    gm = gst_master()
    g = gm.get(_pkey(ss.get("f_" + who)), "")
    cur = str(ss.get(k, "")).strip().upper()
    if g:
        ss[k] = g
    elif cur and cur in set(gm.values()):   # pichhli (doosri) party ka GSTIN tha - hatao; haath se daala naya GSTIN rehne do
        ss[k] = ""

@st.cache_data(ttl=60, show_spinner=False)
def party_names():
    """Dropdown ke liye saved Consignor/Consignee naam: Parties list + purane LR + laptop ki list."""
    seen = {}
    def add(n):
        n = re.sub(r"\s+", " ", str(n or "")).strip()
        if n and _pkey(n) not in seen:
            seen[_pkey(n)] = n
    try:
        for v in bill_parties().values():
            add(v.get("name"))
    except Exception:
        pass
    try:
        for x in lr_all():
            add(x.get("consignor")); add(x.get("consignee"))
    except Exception:
        pass
    try:
        for n in parties():
            add(n)
    except Exception:
        pass
    return sorted(seen.values(), key=str.upper)

@st.cache_data(ttl=60, show_spinner=False)
def place_names():
    """From / To dropdown ke liye purane LR ki jagah ke naam."""
    seen = {"SILIGURI": "Siliguri", "GANGTOK": "Gangtok"}
    try:
        for x in lr_all():
            for n in (x.get("frm"), x.get("to")):
                n = re.sub(r"\s+", " ", str(n or "")).strip()
                if n and _pkey(n) not in seen:
                    seen[_pkey(n)] = n
    except Exception:
        pass
    return sorted(seen.values(), key=str.upper)

@st.cache_data(ttl=60, show_spinner=False)
def truck_names():
    """Truck No. dropdown: purane LR ke truck (SK02D/0566 aur SK02D0566 ek hi)."""
    seen = {}
    try:
        for x in lr_all():
            if truck_key(x.get("truck")):
                seen.setdefault(truck_key(x["truck"]), str(x["truck"]).strip().upper())
        for k, f in fleet_get().items():
            seen.setdefault(k, f.get("name") or k)
    except Exception:
        pass
    return sorted(seen.values())

def _place_pick_cb(k):
    ss = st.session_state
    if ss.get("pick_" + k):
        ss["f_" + k] = ss["pick_" + k]

def _party_pick_cb(who):
    """Dropdown se party chuni to naam aur saved GSTIN form mein bhar do."""
    ss = st.session_state
    v = ss.get("pick_" + who)
    if v:
        ss["f_" + who] = v
        _party_gst_cb(who)

def _gst_upper_cb(k):
    st.session_state[k] = re.sub(r"\s+", "", str(st.session_state.get(k, ""))).upper()

# ---------- LR copies: 1 ya 4 (user ki choice, yaad rehti hai) ----------
def lr_all_copies():
    return [x.strip().upper() for x in str(cfg("LR_COPIES", "ORIGINAL,DUPLICATE,TRIPLICATE")).split(",") if x.strip()]

def lr_copy_mode():
    m = st.session_state.get("lr_ncopy") or cfg("LR_COPY_MODE", "all")
    return "1" if str(m) == "1" else "all"

def lr_copy_list():
    allc = lr_all_copies()
    return [""] if lr_copy_mode() == "1" or not allc else allc

def _ncopy_cb(wkey):
    v = st.session_state.get(wkey, "all")
    st.session_state["lr_ncopy"] = v
    try:
        with db() as c:
            c.execute("insert or replace into settings values('LR_COPY_MODE', ?)", (v,))
    except Exception:
        pass

def copy_choice(wkey):
    """LR PDF ki copies chunne ka option (Naya LR aur Saved LR dono jagah, ek hi choice)."""
    n = len(lr_all_copies()) or 1
    st.session_state[wkey] = lr_copy_mode()
    st.radio("LR PDF mein kitni copies?", ["1", "all"], key=wkey, horizontal=True, on_change=_ncopy_cb, args=(wkey,),
             format_func=lambda v: "1 copy" if v == "1" else f"{n} copies ({', '.join(x.title() for x in lr_all_copies())})")

# ---------- form state ----------
MAXI = 8   # ek LR mein max item lines
KEYS = ["lr_no", "consignor", "consignee", "frm", "to", "truck",
        "weight", "cweight", "freight", "advance", "value", "invoice",
        "inv_dt", "inv_amt", "waybill", "waybill_date", "marks", "hamali", "risk", "stat", "dd", "coll", "paymode", "remarks"]
MAIN = ["consignor", "consignee", "frm", "to", "truck", "freight"]   # ye khaali hon to yaad dilaye
def init():
    for k in KEYS:
        st.session_state.setdefault("f_" + k, "")
    st.session_state.setdefault("n_items", 1)
    for i in range(MAXI):
        for p in ("ipk", "ipack", "idesc"):
            st.session_state.setdefault(f"f_{p}_{i}", "")
    st.session_state.setdefault("f_ftype", "TBB")
    st.session_state.setdefault("f_date", dt.date.today())
    st.session_state.setdefault("f_cnor_gst", ""); st.session_state.setdefault("f_cnee_gst", ""); st.session_state.setdefault("f_po", "")
    st.session_state.setdefault("f_rate", ""); st.session_state.setdefault("f_runit", "BAG")
    if not st.session_state["f_lr_no"]:
        st.session_state["f_lr_no"] = next_lr_no()

LABEL = {"lr_no": "LR No.", "consignor": "Consignor", "consignee": "Consignee", "frm": "From", "to": "To",
         "truck": "Truck No.",
         "weight": "Weight Actual", "cweight": "Weight Charged", "freight": "Freight Rs.", "advance": "Advance",
         "value": "Value Declared", "invoice": "Invoice No.",
         "inv_dt": "Invoice Date", "inv_amt": "Invoice Amount", "waybill": "Way Bill No.", "waybill_date": "Way Bill Date", "marks": "Private Marks",
         "hamali": "Hamali", "risk": "Risk Charge", "stat": "Statistical Charge", "dd": "DD Charge", "coll": "Collection Charge",
         "paymode": "Mode of Payment", "remarks": "Remarks"}

def apply(d):
    """Sirf wahi fields bharta hai jo bole gaye; baaki jaise hain waise rehte hain."""
    filled = []
    for k in KEYS:
        v = str(d.get(k, "") or "").strip()
        if k in ("consignor", "consignee"):
            v = match_party(v)
        if v:
            st.session_state["f_" + k] = v
            filled.append(LABEL[k])
    items = d.get("items")
    if not isinstance(items, list):
        items = []
    if not items and any(d.get(x) for x in ("packages", "packing", "descr")):
        items = [{"packages": d.get("packages", ""), "packing": d.get("packing", ""), "descr": d.get("descr", "")}]
    items = [it for it in items if isinstance(it, dict) and any(str(it.get(x, "") or "").strip() for x in ("packages", "packing", "descr"))][:MAXI]
    if items:
        st.session_state["n_items"] = len(items)
        for i in range(MAXI):
            it = items[i] if i < len(items) else {}
            st.session_state[f"f_ipk_{i}"] = str(it.get("packages", "") or "").strip()
            st.session_state[f"f_ipack_{i}"] = str(it.get("packing", "") or "").strip()
            st.session_state[f"f_idesc_{i}"] = str(it.get("descr", "") or "").strip()
        filled.append(f"Items ({len(items)})")
    w = str(d.get("weight", "") or "").strip() or str(d.get("cweight", "") or "").strip()
    u = str(d.get("wunit", "") or "").strip() or str(d.get("cunit", "") or "").strip()
    if w or u:
        st.session_state["f_weight"] = parse_wt(f"{w} {u}")[0]
        if "Weight Actual" not in filled:
            filled.append("Weight Actual")
    cw = str(d.get("cweight", "") or "").strip()
    if cw:
        st.session_state["f_cweight"] = parse_wt(f"{cw} {d.get('cunit') or d.get('wunit') or ''}")[0]
    if num(d.get("rate")):
        st.session_state["f_rate"] = str(d["rate"]).strip()
        u_ = str(d.get("runit") or "").upper()
        if u_ in RATE_UNITS:
            st.session_state["f_runit"] = u_
        filled.append("Rate")
        if not num(d.get("freight")):
            _lr_rate_cb()   # Freight = Rate x bag / weight
    if d.get("ftype") in ("TBB", "To Pay", "Paid"):
        st.session_state["f_ftype"] = d["ftype"]
        filled.append("Freight type")
    try:
        if d.get("date"):
            st.session_state["f_date"] = dt.date.fromisoformat(d["date"])
    except ValueError:
        pass
    for who in ("consignor", "consignee"):
        if str(d.get(who, "") or "").strip():
            _party_gst_cb(who)
    return filled

def num(x):
    try:
        return float(str(x).replace(",", "") or 0)
    except ValueError:
        return 0.0

def get_items(ss):
    out = []
    for i in range(int(ss.get("n_items", 1))):
        it = {"packages": str(ss.get(f"f_ipk_{i}", "")).strip(), "packing": str(ss.get(f"f_ipack_{i}", "")).strip(),
              "descr": re.sub(r"\s*\n\s*", " ", str(ss.get(f"f_idesc_{i}", ""))).strip()}
        if any(it.values()):
            out.append(it)
    return out

def parse_wt(text):
    """Actual Wt box ka text ('2 MT', '500 kg', '2.5 ton', 'Fixed', '5 MT fixed') ->
    (chhapne wala text, unit 'KG'/'MT'/'Fixed'). Unit na likha ho to KG."""
    t = str(text or "").strip()
    if not t:
        return "", "KG"
    low = t.lower()
    m = re.search(r"\d[\d,]*(?:\.\d+)?", t)
    n = m.group(0).replace(",", "") if m else ""
    fixed = "fix" in low
    low = re.sub(r"fix(ed)?", " ", low)   # '3mtfixed' jaisa likha ho to bhi MT pakde
    # number se chipka unit bhi chalega: 3MT, 3mt, 2.5ton, 500kg
    if re.search(r"(?<![a-z])(mt|m\.\s*t\.?|tons?|tonnes?|tn)(?![a-z])|टन", low):
        base = "MT"
    elif re.search(r"(kg|kgs|kilo|किलो)", low):
        base = "KG"
    else:
        base = "KG" if n else ""
    if fixed:
        return (f"{n} {base} FIXED".replace("  ", " ") if n else "FIXED"), "Fixed"
    return (f"{n} {base}" if n else t), (base or "KG")

def wtxt(d, which="weight"):
    """Chhapa jaane wala text. Actual: '2 MT', '500 KG', 'Fixed'. Charged: sirf unit - 'MT', 'KG' ya 'FIXED'."""
    wunit = d.get("wunit") or "KG"
    v = str(d.get("weight", "") or "").strip()
    if which == "weight":
        if wunit == "Fixed" and not v:
            return "FIXED"
        if v and not re.search(r"[A-Za-z\u0900-\u097F]", v):   # purane LR: sirf number + alag unit
            return f"{v} {wunit}"
        return v
    v = str(d.get("cweight", "") or "").strip()
    if v and not re.search(r"[A-Za-z\u0900-\u097F]", v):
        v += " " + (d.get("cunit") or "KG")
    return v

def items_summary(items):
    """DB / list / WhatsApp ke liye chhota saar."""
    pk = [it["packages"] for it in items if it["packages"]]
    try:
        total = f"{sum(float(x) for x in pk):g}" if pk else ""
    except ValueError:
        total = " + ".join(pk)
    packing = ", ".join(dict.fromkeys(it["packing"] for it in items if it["packing"]))
    descr = "; ".join(it["descr"] for it in items if it["descr"])
    return total, packing, descr

# ---------- QR code ----------
def lr_qr_text(d):
    """QR mein LR ki zaroori details (scan karne par text dikhta hai)."""
    try:
        dd = dt.date.fromisoformat(d["date"]).strftime("%d-%m-%Y")
    except ValueError:
        dd = d["date"]
    goods = "; ".join(" ".join(x for x in (it["packages"], it["packing"], it["descr"]) if x) for it in (d.get("items") or []))
    rows = [("LR No", d["lr_no"]), ("Date", dd), ("From", d["frm"]), ("To", d["to"]), ("Consignor", d["consignor"]),
            ("Consignee", d["consignee"]), ("Truck", d["truck"]), ("Goods", goods[:70]),
            ("Wt", wtxt(d)), ("Freight", (d["ftype"] + " " + d["freight"]).strip()),
            ("Inv", d.get("invoice", "")[:40])]
    return "\n".join(f"{k}: {v}" for k, v in rows if v)

import re, base64, hmac, hashlib, zlib

_F = ["lr_no", "date", "frm", "to", "consignor", "consignee", "truck", "weight", "cweight", "ftype",
      "freight", "advance", "rate", "stch", "gench", "value", "invoice",
      "runit", "inv_dt", "inv_amt", "waybill", "waybill_date", "marks", "hamali", "risk", "stat", "dd", "coll", "paymode", "remarks"]

def _qr_secret():
    return str(S.get("QR_SECRET") or "sn-voice-lr").encode()

def _clean(x):
    return str(x or "").replace("\x1f", " ").replace("\x1e", " ").replace("\x1d", " ")

def lr_token(d, descr_max=None):
    """LR ki saari details ek chhote, signed token mein (database ke bina link se LR wapas ban jaata hai)."""
    items = d.get("items") or []
    rows = []
    for it in items:
        ds = _clean(it["descr"])
        rows.append("\x1f".join([_clean(it["packages"]), _clean(it["packing"]), ds[:descr_max] if descr_max else ds]))
    head = "\x1f".join(_clean(d.get(k, "")) for k in _F) + "\x1f" + ("1" if d.get("sign", True) else "0") + "\x1f" + _clean(d.get("wunit") or "KG") + "\x1f" + _clean(d.get("cunit") or "KG")
    head += "\x1f" + _clean(d.get("consignor_gst", "")) + "\x1f" + _clean(d.get("consignee_gst", "")) + "\x1f" + _clean(d.get("po_no", ""))   # purane QR mein ye nahi the - koi dikkat nahi
    raw = (head + "\x1d" + "\x1e".join(rows)).encode("utf-8")
    co = zlib.compressobj(9, zlib.DEFLATED, -15)
    comp = co.compress(raw) + co.flush()
    sig = hmac.new(_qr_secret(), comp, hashlib.sha256).digest()[:6]
    return base64.urlsafe_b64encode(sig + comp).decode().rstrip("=")

def lr_from_token(tok):
    b = base64.urlsafe_b64decode(tok + "=" * (-len(tok) % 4))
    sig, comp = b[:6], b[6:]
    if not hmac.compare_digest(sig, hmac.new(_qr_secret(), comp, hashlib.sha256).digest()[:6]):
        raise ValueError("signature galat")
    do = zlib.decompressobj(-15)
    raw = do.decompress(comp, 20000).decode("utf-8")
    head, _, rest = raw.partition("\x1d")
    p = head.split("\x1f")
    d = {k: p[i] if i < len(p) else "" for i, k in enumerate(_F)}
    d["sign"] = (p[len(_F)] != "0") if len(p) > len(_F) else True
    d["wunit"] = p[len(_F) + 1] if len(p) > len(_F) + 1 and p[len(_F) + 1] else "KG"
    d["cunit"] = p[len(_F) + 2] if len(p) > len(_F) + 2 and p[len(_F) + 2] else "KG"
    d["consignor_gst"] = p[len(_F) + 3] if len(p) > len(_F) + 3 else ""
    d["consignee_gst"] = p[len(_F) + 4] if len(p) > len(_F) + 4 else ""
    d["po_no"] = p[len(_F) + 5] if len(p) > len(_F) + 5 else ""
    items = []
    for r in rest.split("\x1e") if rest else []:
        q = (r.split("\x1f") + ["", "", ""])[:3]
        items.append({"packages": q[0], "packing": q[1], "descr": q[2]})
    d["items"] = items
    d["packages"], d["packing"], d["descr"] = items_summary(items)
    return d

def lr_qr_payload(d):
    """APP_URL ho to QR mein LR kholne ka link, warna LR ki details ka text."""
    base = str(cfg("APP_URL")).strip().rstrip("/")
    if base:
        if not base.startswith("http"):
            base = "https://" + base
        url = base + "/?lr=" + lr_token(d)
        if len(url) > 520:
            url = base + "/?lr=" + lr_token(d, descr_max=40)
        return url
    return lr_qr_text(d)

def pdf_name(d):
    """PDF ki file ka naam = Consignor + LR number + date (search karna aasaan)."""
    import unicodedata
    def clean(x, n):
        t = "".join(ch if (unicodedata.category(ch)[0] in "LMN" or ch in " .-_") else " " for ch in str(x or ""))
        return re.sub(r"\s+", " ", t).strip(" .")[:n]
    try:
        ds = dt.date.fromisoformat(str(d.get("date"))).strftime("%d-%m-%Y")
    except Exception:
        ds = ""
    return " ".join(x for x in (clean(d.get("consignor") or d.get("consignee"), 50), clean(d.get("lr_no"), 20), ds) if x) + ".pdf"

def fit_a4(pdf_bytes, landscape=True, margin=18):
    """Har page ko A4 par (printer ke kinare chhod kar) poora fit karo - koi column na kate."""
    try:
        import pymupdf as fitz
    except ImportError:
        try:
            import fitz
        except ImportError:
            return pdf_bytes
    src = fitz.open(stream=pdf_bytes, filetype="pdf")
    out = fitz.open()
    W, H = (842, 595) if landscape else (595, 842)
    for i in range(len(src)):
        r = src[i].rect
        sc = min((W - 2 * margin) / r.width, (H - 2 * margin) / r.height)
        w, h = r.width * sc, r.height * sc
        x0, y0 = (W - w) / 2, margin if not landscape else (H - h) / 2
        pg = out.new_page(width=W, height=H)
        pg.show_pdf_page(fitz.Rect(x0, y0, x0 + w, y0 + h), src, i)
    out.set_metadata(src.metadata or {})
    return out.tobytes(garbage=3, deflate=True)

def _auto_dl(data, fname, mime="application/pdf"):
    """Save ke baad PDF apne aap download (browser mein)."""
    import streamlit.components.v1 as components, time as _t
    b64 = base64.b64encode(data).decode()
    components.html(f"""<!-- {_t.time()} --><script>
(function(){{ const s = atob("{b64}"); const a = new Uint8Array(s.length); for (let i = 0; i < s.length; i++) a[i] = s.charCodeAt(i);
let W = window; try {{ if (window.parent && window.parent.document) W = window.parent; }} catch (e) {{}}
const l = W.document.createElement("a"); l.href = W.URL.createObjectURL(new W.Blob([a], {{type: "{mime}"}})); l.download = {json.dumps(fname)};
l.style.display = "none"; W.document.body.appendChild(l); l.click(); setTimeout(() => l.remove(), 2000); }})();
</script>""", height=0)

def _defer_cb(key):
    """Button ka kaam agle run mein (taaza details ke saath) - taaki aakhri bhara box bhi save/PDF mein aaye."""
    st.session_state["_defer"] = key

def _run_defer(key, cb, args=(), dl=None):
    ss = st.session_state
    if dl is not None and ss.get("_autodl") == key:
        ss.pop("_autodl", None)
        _auto_dl(dl[0], dl[1])
        st.download_button("⬇️ PDF download na hui ho to yahan dabayein", dl[0], file_name=dl[1], mime="application/pdf",
                           use_container_width=True, key="again_" + key)
    if ss.get("_defer") != key:
        return
    ss.pop("_defer", None)
    for m in ("msg2", "bmsg"):
        ss.pop(m, None)
    _before = {k: ss[k] for k in list(ss.keys()) if str(k).startswith(("msg", "bmsg"))}
    g = globals()
    _ob = g.get("open_bill_cb")
    if _ob:   # bill page kholna agle run ki shuruaat mein (menu ban chuka hai)
        g["open_bill_cb"] = lambda no, *a, **k: ss.__setitem__("_open_bill_next", no)
    try:
        r = cb(*args)
    finally:
        if _ob:
            g["open_bill_cb"] = _ob
    ok = r is True or (r is None and any(str(k).startswith(("msg", "bmsg")) and isinstance(v, (tuple, list)) and v and v[0] == "success"
                                         and _before.get(k) is not v for k, v in ss.items()))
    if dl is not None and ok:
        ss["_autodl"] = key
    st.rerun()

def print_button(pdf_bytes, label="🖨️ Print", key="p", auto=False):
    """Button dabate hi browser ka Print dialog khulta hai (PDF chhupi frame mein load hoti hai).
    Mobile par PDF naye tab mein khulti hai, wahan se Share > Print karein."""
    import streamlit.components.v1 as components
    b64 = base64.b64encode(pdf_bytes).decode()
    components.html(f"""
<style>
 body{{margin:0;font-family:"Source Sans Pro",sans-serif}}
 button{{width:100%;height:40px;border-radius:8px;border:1px solid rgba(49,51,63,.25);background:#fff;
   font-size:15px;cursor:pointer;color:#31333F}}
 button:hover{{border-color:#ff4b4b;color:#ff4b4b}}
</style>
<button id="b">{label}</button>
<script>
const b64 = "{b64}";
function blobUrl(){{
  const bin = atob(b64); const arr = new Uint8Array(bin.length);
  for (let i = 0; i < bin.length; i++) arr[i] = bin.charCodeAt(i);
  return URL.createObjectURL(new Blob([arr], {{type: "application/pdf"}}));
}}
document.getElementById("b").onclick = function(){{
  const url = blobUrl();
  if (/Android|iPhone|iPad|iPod|Mobile/i.test(navigator.userAgent)) {{ window.open(url, "_blank"); return; }}
  let f = document.getElementById("pf");
  if (f) f.remove();
  f = document.createElement("iframe");
  f.id = "pf"; f.style.position = "fixed"; f.style.width = "1px"; f.style.height = "1px";
  f.style.border = "0"; f.style.opacity = "0"; f.src = url;
  f.onload = function(){{
    setTimeout(function(){{
      try {{ f.contentWindow.focus(); f.contentWindow.print(); }}
      catch (e) {{ window.open(url, "_blank"); }}
    }}, 300);
  }};
  document.body.appendChild(f);
}};
if ({'true' if auto else 'false'} && !/Android|iPhone|iPad|iPod|Mobile/i.test(navigator.userAgent)) {{ document.getElementById("b").click(); }}
</script>""", height=44)

def pdf_to_png(pdf_bytes):
    try:
        try:
            import pymupdf as fz
        except ImportError:
            import fitz as fz
        doc = fz.open(stream=pdf_bytes, filetype="pdf")
        return doc[0].get_pixmap(dpi=140).tobytes("png")
    except Exception:
        return None

def _qr(text):
    """QR banata hai reportlab ke apne encoder se (koi extra library nahi chahiye)."""
    from reportlab.graphics.barcode import qrencoder
    q = qrencoder.QRCode(None, qrencoder.QRErrorCorrectLevel.L)
    q.addData(text)
    q.make()
    return q

def qr_matrix(text):
    q = _qr(text)
    n = q.getModuleCount()
    return [[bool(q.isDark(r, c)) for c in range(n)] for r in range(n)]

def qr_png(text, box=12, border=4):
    from PIL import Image
    m = qr_matrix(text)
    n = len(m)
    im = Image.new("1", ((n + 2 * border) * box,) * 2, 1)
    px = im.load()
    for r, row in enumerate(m):
        for c, v in enumerate(row):
            if v:
                for y in range((r + border) * box, (r + border + 1) * box):
                    for x in range((c + border) * box, (c + border + 1) * box):
                        px[x, y] = 0
    buf = io.BytesIO()
    im.convert("L").save(buf, "PNG")
    return buf.getvalue()

# ---------- PDF (white LR, original format) ----------
# Code string mein hai taaki Streamlit ka 'magic' har draw call ka None screen par na chhape.
_PDF_SRC = r'''
from reportlab.lib.utils import simpleSplit, ImageReader
from reportlab.pdfbase.pdfmetrics import stringWidth
from reportlab.pdfbase import pdfmetrics
from reportlab.pdfbase.ttfonts import TTFont
_HERE = os.path.dirname(os.path.abspath(__file__))
LOGO = os.path.join(_HERE, "logo.png")
SIGN = os.path.join(_HERE, "signature.png")
STAMP = os.path.join(_HERE, "stamp.png")   # rubber stamp (sign ke saath)
SLAB = "Helvetica-Bold"
try:
    pdfmetrics.registerFont(TTFont("BesleyXB", os.path.join(_HERE, "fonts", "Besley_800ExtraBold.ttf"))); SLAB = "BesleyXB"
except Exception:
    pass
K = 0.5
PW, PH = 1600 * K, 1200 * K
GREY = (0.25, 0.25, 0.27); INK = (0.05, 0.10, 0.45)   # GREY = chhapa hua form, INK = bhari hui details

def make_pdf(d):
    """BIKASH AGARWAL ki consignment note copy (photo) jaisa LR."""
    COMPANY = cfg("COMPANY_NAME", "BIKASH AGARWAL")
    buf = io.BytesIO()
    c = canvas.Canvas(buf, pagesize=(PW, PH))
    X = lambda x: x * K
    Y = lambda y: PH - y * K
    H, HB = "Helvetica", "Helvetica-Bold"
    def T(x, y, s, sz=9, f=H, rgb=GREY, al="l", maxw=None):
        s = str(s or "")
        if not s:
            return
        while maxw and stringWidth(s, f, sz) > maxw * K and sz > 3.5:
            sz -= 0.25
        c.setFillColorRGB(*rgb); c.setFont(f, sz)
        {"l": c.drawString, "c": c.drawCentredString, "r": c.drawRightString}[al](X(x), Y(y), s)
    def V(x, y, s, sz=11, al="l", maxw=None):      # bhari hui value
        T(x, y, s, sz, HB, INK, al, maxw)
    def VW(x, y, s, sz, width, step, nmax, al="l"):  # value kai line mein; na aaye to font chhota
        s = re.sub(r"\s+", " ", str(s or "")).strip()
        if not s:
            return 0
        ls = simpleSplit(s, HB, sz, width * K)
        while len(ls) > nmax and sz > 5:
            sz -= 0.5; ls = simpleSplit(s, HB, sz, width * K)
        if len(ls) > nmax:
            ls = ls[:nmax - 1] + [" ".join(ls[nmax - 1:])]
        for i, ln in enumerate(ls):
            V(x, y + i * step, ln, sz, al, width)
        return len(ls)
    def L(x1, y1, x2, y2, w=0.8, dash=None):
        c.setStrokeColorRGB(*GREY); c.setLineWidth(w)
        c.setDash(dash) if dash else c.setDash()
        c.line(X(x1), Y(y1), X(x2), Y(y2)); c.setDash()

    try:
        dd = dt.date.fromisoformat(str(d.get("date"))).strftime("%d/%m/%Y")
    except ValueError:
        dd = str(d.get("date") or "")
    labels = [x.strip() for x in cfg("LR_COPY_LABELS", "Consignor Copy,Consignee Copy,Transporter Copy").split(",")]
    allc = lr_all_copies() or ["ORIGINAL"]

    for COPY in lr_copy_list():
        COPY = COPY or allc[0]
        ci = allc.index(COPY) if COPY in allc else 0
        c.setFillColorRGB(1, 1, 1); c.rect(0, 0, PW, PH, fill=1, stroke=0)
        # bahar ka dash-dot border + andar ki line
        c.setStrokeColorRGB(*GREY); c.setLineWidth(2.2); c.setDash([11, 3, 3, 3, 3, 3])
        c.rect(X(14), Y(1186), 1572 * K, 1160 * K, stroke=1, fill=0)
        c.setDash(); c.setLineWidth(0.8); c.rect(X(34), Y(1168), 1532 * K, 1122 * K, stroke=1, fill=0)
        c.setFillColorRGB(1, 1, 1); c.rect(X(640), Y(52), 320 * K, 40 * K, fill=1, stroke=0)
        T(800, 40, "CONSIGNMENT NOTE", 13, H, al="c")
        L(34, 46, 1566, 46)
        # company
        T(610, 124, COMPANY.upper(), 40, SLAB, al="c", maxw=1010)
        T(610, 166, cfg("LR_ADDR1"), 14.5, H, al="c", maxw=1100)
        T(610, 202, cfg("LR_ADDR2"), 14.5, H, al="c", maxw=1100)
        T(610, 244, "GSTIN : " + cfg("GSTIN"), 17, HB, al="c", maxw=1100)
        L(34, 264, 1190, 264)
        # daayan hissa
        L(1190, 46, 1190, 452)
        for i, nm in enumerate(allc[:3]):
            y = 62 + i * 33
            c.setLineWidth(0.8); c.setStrokeColorRGB(*GREY); c.rect(X(1372), Y(y + 27), 44 * K, 27 * K, stroke=1, fill=0)
            T(1428, y + 21, nm, 8.5, H, maxw=132)
            if i == ci:   # tick
                c.setStrokeColorRGB(*INK); c.setLineWidth(1.6)
                c.line(X(1380), Y(y + 13), X(1390), Y(y + 22)); c.line(X(1390), Y(y + 22), X(1409), Y(y + 4))
        T(1202, 114, labels[ci] if ci < len(labels) else "", 8.5, maxw=165)
        T(1202, 146, "At Carrier/Owner Risk", 8.5, maxw=165)
        L(1190, 166, 1566, 166)
        T(1200, 196, "Consignment Note No.", 8, maxw=158); V(1382, 199, d.get("lr_no"), 14, maxw=176)
        L(1190, 212, 1566, 212)
        T(1200, 242, "Date", 9); V(1382, 244, dd, 13, maxw=176)
        L(1370, 166, 1370, 258); L(1190, 258, 1566, 258)
        T(1200, 292, "From :", 9.5); VW(1268, 302, d.get("frm"), 14, 290, 26, 2)
        L(1190, 350, 1566, 350)
        T(1200, 380, "To :", 9.5); VW(1256, 390, d.get("to"), 14, 302, 24, 2)
        T(1378, 442, "Service Tax Will be paid by Consignor, Consignee", 7, HB, al="c", maxw=360)
        # consignor / consignee
        def who(y, lab, nm, g):
            T(46, y, lab, 10.5)
            g = str(g or "").strip().upper()
            V(180, y, nm, 14, maxw=(690 if g else 995))
            if g:
                V(1180, y, "GSTIN: " + g, 9.5, "r", maxw=290)
        who(294, "Consignor :", d.get("consignor"), d.get("consignor_gst"))
        T(46, 344, "Invoice No.", 10.5); L(160, 348, 590, 348, 0.6, [1, 2]); V(166, 343, d.get("invoice"), 10.5, maxw=420)
        T(600, 344, "Date :", 10.5); L(665, 348, 850, 348, 0.6, [1, 2]); V(670, 343, d.get("inv_dt"), 10.5, maxw=178)
        T(862, 344, "Amnt.", 10.5); L(926, 348, 1180, 348, 0.6, [1, 2]); V(932, 343, d.get("inv_amt"), 10.5, maxw=245)
        L(34, 360, 1190, 360)
        who(392, "Consignee :", d.get("consignee"), d.get("consignee_gst"))
        T(46, 440, "Way Bill No.", 10.5); L(168, 444, 885, 444, 0.6, [1, 2]); V(174, 439, d.get("waybill"), 10.5, maxw=705)
        T(900, 440, "Date :", 10.5); L(965, 444, 1180, 444, 0.6, [1, 2]); V(970, 439, d.get("waybill_date"), 10.5, maxw=208)
        L(34, 452, 1566, 452)
        # table
        for x, lab in ((102, ("No of", "Package")), (260, ("Method of", "Packing")), (478, ("Description (Said to", "Contains)")),):
            for k_, t in enumerate(lab):
                T(x, 480 + 25 * k_, t, 10, al="c")
        T(728, 490, "Private Marks", 10.5, al="c")
        T(1010, 473, "Weight in Kgs", 10, al="c"); L(850, 482, 1170, 482); T(922, 505, "Actual", 9, al="c"); T(1082, 505, "Charged", 9, al="c")
        T(1270, 494, "Rate", 12, al="c"); T(1467, 474, "Freight Amount", 9.5, al="c")
        L(1370, 482, 1566, 482); T(1420, 505, "Rs.", 9, al="c"); T(1528, 505, "P.", 9, al="c")
        L(34, 516, 1566, 516)
        L(170, 452, 170, 936); L(350, 452, 350, 936); L(605, 452, 605, 872); L(850, 452, 850, 936)
        L(995, 482, 995, 1000); L(1170, 452, 1170, 1000); L(1370, 452, 1370, 936); L(1494, 482, 1494, 936, 0.5)
        L(605, 822, 1170, 822)
        T(728, 854, "VALUE DECLARED", 10.5, al="c"); T(922, 854, "ADVANCE", 10.5, al="c"); T(1082, 854, "BALANCE", 10.5, al="c")
        L(34, 872, 1170, 872)
        T(260, 910, "Remarks", 10.5, al="c")
        L(34, 936, 1566, 936); L(1170, 884, 1566, 884)
        T(1270, 922, "TOTAL", 20, "Helvetica-Bold", al="c")   # bada aur bold
        # rate column
        def money(y, v, sz=11.5):
            n = num(v)
            if not n:
                return
            r_, p_ = f"{round(n + 1e-9, 2):.2f}".split(".")
            V(1486, y, inr(int(r_))[:-3], sz, "r", maxw=108); V(1530, y, p_, sz, "c", maxw=62)
        rows = {"TBB": (546, "To be billed"), "To Pay": (640, "To pay")}
        for y, lab in list(rows.values()) + [(702, "Hamali"), (736, "Risk Charged"), (770, "Statistical Charged"), (804, "DD Charge"), (838, "Collection Charge")]:
            T(1184, y, lab, 9.5)
        ft = d.get("ftype") or "TBB"
        fy = rows[ft][0] if ft in rows else 593
        if ft == "Paid":
            V(1184, fy, "Paid", 10)
        money(fy, d.get("freight"))
        if num(d.get("rate")) and str(d.get("runit")) in RATE_UNITS:
            u_ = {"BAG": "/Bag", "MT": "/MT", "KG": "/KG"}.get(d.get("runit"), " Fixed")
            V(1184, fy + 26, f"@ {num(d['rate']):g}{u_}", 9.5, maxw=180)
        for y, k in ((702, "hamali"), (736, "risk"), (770, "stat"), (804, "dd"), (838, "coll")):
            money(y, d.get(k), 10.5)
        total, adv = lr_total(d), num(d.get("advance"))
        money(922, total, 17)
        # maal
        items = d.get("items")
        if items is None:
            items = [{"packages": d.get("packages", ""), "packing": d.get("packing", ""), "descr": d.get("descr", "")}]
        n = max(1, len(items)); slot = min(90, 296 / n)
        nl = max(1, min(3, int(slot // 24))); fs = 12 if n <= 4 else 10.5
        y = 552
        for it in items:
            V(102, y, it.get("packages"), fs, "c", maxw=126)
            VW(260, y, re.sub(r"(\d)([A-Za-z])", r"\1 \2", str(it.get("packing") or "")), fs, 166, 22, max(1, min(3, int(slot // 22))), "c")   # packing 2-3 line, chhota nahi
            (VW(360, y, it.get("descr"), fs, 238, 24, nl) if n <= 4 or stringWidth(str(it.get("descr") or ""), HB, fs) <= 238 * K else VW(360, y - 8, it.get("descr"), 8.5, 238, 16, 2))
            y += slot
        VW(615, 552, d.get("marks"), 11, 226, 24, 10)
        kg = lambda s: re.sub(r"\s*KG$", "", str(s or ""), flags=re.I)   # khane par pehle se 'Kgs' likha hai
        V(922, 552, kg(wtxt(d, "weight")), 12, "c", maxw=134); V(1082, 552, kg(wtxt(d, "cweight")), 12, "c", maxw=164)
        rem = str(d.get("remarks", "") or "")
        VW(360, 900, rem, 9.5, 236 if d.get("value") else 480, 22, 2)
        if d.get("value"):
            V(728, 912, d.get("value"), 11, "c", maxw=236)
        if adv:
            V(922, 912, inr(adv), 11, "c", maxw=134)
        if total or adv:
            V(1082, 912, inr(total - adv), 11, "c", maxw=164)
        # truck / payment
        T(48, 978, "Truck No.", 11); V(152, 980, d.get("truck"), 16, maxw=490)
        L(660, 936, 660, 1000)
        T(828, 974, cfg("PAY_LABEL", "Mood of Payment"), 11.5, al="c", maxw=310)
        V(1184, 976, d.get("paymode") or {"TBB": "TO BE BILLED", "To Pay": "TO PAY", "Paid": "PAID"}.get(ft, ""), 12, maxw=370)
        L(34, 1000, 1566, 1000)
        # note
        T(46, 1034, "NOTE:", 9, HB); L(46, 1038, 94, 1038, 0.7)
        for i, t in enumerate(("Not Responsible for breakage, Damage and leakage.", "This Consignment booked at Owner's Risk and no Claim will be liable for accidents.",
                               "Damage theft, and all natural calamities during transits.", "Please insures your goods", f"All Subject to {cfg('JURISDICTION')} Jurisdiction only.")):
            T(46, 1058 + i * 22, t, 7.6, HB, maxw=700)
        try:    # QR: scan karne par yahi LR khulta hai
            mat = qr_matrix(lr_qr_payload(d)); nq = len(mat); qs = 128.0; cq = qs / nq; qx, qy = 800, 1010
            c.setFillColorRGB(0, 0, 0)
            for r_, row_ in enumerate(mat):
                for k_, v_ in enumerate(row_):
                    if v_:
                        c.rect(X(qx + k_ * cq), Y(qy + (r_ + 1) * cq), cq * K + 0.1, cq * K + 0.1, stroke=0, fill=1)
            T(qx + qs / 2, 1157, "Scan to open LR" if cfg("APP_URL") else "Scan: LR details", 6.5, al="c")
        except Exception:
            pass
        T(1255, 1040, "For " + COMPANY.upper(), 16, SLAB, al="c", maxw=590)
        if d.get("sign", True):
            for f_, x_, w_ in ((STAMP, 1010, 270), (SIGN, 1290, 220)):
                if os.path.exists(f_):
                    c.drawImage(ImageReader(f_), X(x_), Y(1128), w_ * K, 78 * K, preserveAspectRatio=True, anchor="c", mask="auto")
        T(1255, 1152, "Signature of Transport Operator", 13.5, al="c")
        c.showPage()
    c.setTitle(f"LR {d.get('lr_no', '')}")
    c.save()
    return fit_a4(buf.getvalue(), landscape=True)
'''
exec(compile(_PDF_SRC, 'pdf_code', 'exec'), globals())

def prep_png(data, ink=None, max_w=700):
    """Logo/signature ki photo ko transparent PNG banata hai (light ya kaale background se)."""
    from PIL import Image, ImageFilter, ImageDraw
    im = Image.open(io.BytesIO(data))
    im.load()
    if im.width > 1100:
        im = im.resize((1100, int(im.height * 1100 / im.width)), Image.LANCZOS)
    if im.mode in ("RGBA", "LA") and im.getchannel("A").getextrema()[0] < 250:
        out = im.convert("RGBA")
    else:
        g = im.convert("L")
        mean = g.resize((1, 1), Image.BOX).getpixel((0, 0))
        if mean > 100:      # halka background (safed/copy ka kaagaz), gehri lakeer
            import numpy as np
            a = np.asarray(im.convert("RGB")).astype(np.float32)
            gg = a.mean(axis=2)
            gi = Image.fromarray(gg.astype(np.uint8))
            bg = np.asarray(gi.filter(ImageFilter.MaxFilter(23)).filter(ImageFilter.GaussianBlur(18))).astype(np.float32)
            al = np.clip((np.clip(bg - gg, 0, 255) - 38) / 45.0, 0, 1)
            al = al ** 0.7                               # halki lakeer thodi gehri
            strong = al > 0.8
            if ink:
                col = tuple(ink)                         # signature: tay kiya hua ink rang
            else:                                        # logo: photo ka apna rang (aam taur par kaala)
                col = tuple(int(x) for x in (np.median(a[strong], axis=0) if strong.sum() > 50 else (0, 0, 0)))
            out = Image.new("RGBA", im.size, col + (0,))
            out.putalpha(Image.fromarray((al * 255).astype(np.uint8)))
        else:               # kaala background, patli outline wali lakeer
            mask = g.point(lambda v: 255 if v > 8 else 0).filter(ImageFilter.MaxFilter(3))
            fl = mask.copy()
            ImageDraw.floodfill(fl, (0, 0), 128)
            filled = fl.point(lambda v: 0 if v == 128 else 255).filter(ImageFilter.MinFilter(3))
            alpha = filled.filter(ImageFilter.GaussianBlur(1.2))
            out = Image.new("RGBA", im.size, tuple(ink or (10, 25, 140)) + (0,))
            out.putalpha(alpha)
    box = out.getchannel("A").point(lambda v: 255 if v > 20 else 0).getbbox()
    if box:
        m = 6
        out = out.crop((max(0, box[0] - m), max(0, box[1] - m), min(out.width, box[2] + m), min(out.height, box[3] + m)))
    if out.width > max_w:
        out = out.resize((max_w, int(out.height * max_w / out.width)), Image.LANCZOS)
    buf = io.BytesIO()
    out.save(buf, "PNG")
    return buf.getvalue()

# ---------- WhatsApp par PDF bhejna (Meta WhatsApp Cloud API) ----------
def wa_ready():
    return bool(S.get("WA_TOKEN") and S.get("WA_PHONE_ID"))

def wa_number(raw):
    n = "".join(ch for ch in str(raw or "") if ch.isdigit())
    return "91" + n if len(n) == 10 else n

def send_wa(pdf_bytes, fname, to, caption, summary):
    """PDF ko WhatsApp par bhejta hai. WA_TEMPLATE ho to approved template (kabhi bhi chalta hai),
    warna seedha document (sirf tab jab samne wale ne pichhle 24 ghante mein business number ko message kiya ho)."""
    import requests
    ver = S.get("WA_API_VERSION", "v25.0")
    base = f"https://graph.facebook.com/{ver}/{S['WA_PHONE_ID']}"
    head = {"Authorization": "Bearer " + str(S["WA_TOKEN"])}
    r = requests.post(base + "/media", headers=head, timeout=60,
                      data={"messaging_product": "whatsapp", "type": "application/pdf"},
                      files={"file": (fname, pdf_bytes, "application/pdf")})
    if r.status_code >= 300:
        raise RuntimeError("PDF upload fail: " + r.text[:300])
    media_id = r.json()["id"]
    to = wa_number(to)
    if S.get("WA_TEMPLATE"):
        msg = {"messaging_product": "whatsapp", "to": to, "type": "template",
               "template": {"name": S["WA_TEMPLATE"], "language": {"code": S.get("WA_LANG", "en")},
                            "components": [
                                {"type": "header", "parameters": [{"type": "document", "document": {"id": media_id, "filename": fname}}]},
                                {"type": "body", "parameters": [{"type": "text", "text": summary}]}]}}
    else:
        msg = {"messaging_product": "whatsapp", "recipient_type": "individual", "to": to, "type": "document",
               "document": {"id": media_id, "filename": fname, "caption": caption}}
    r = requests.post(base + "/messages", headers=head, json=msg, timeout=60)
    if r.status_code >= 300:
        raise RuntimeError(r.text[:400])
    return r.json()

def wa_after_download(pdf_bytes, fname, to, caption, summary):
    try:
        send_wa(pdf_bytes, fname, to, caption, summary)
        st.session_state["msg2"] = ("success", f"PDF WhatsApp par {wa_number(to)} ko bhej diya gaya.")
    except Exception as e:
        st.session_state["msg2"] = ("error", f"WhatsApp par nahi gaya: {e}")

MIME = {"wav": "audio/wav", "mp3": "audio/mp3", "m4a": "audio/aac", "aac": "audio/aac",
        "ogg": "audio/ogg", "opus": "audio/ogg", "oga": "audio/ogg", "flac": "audio/flac"}

def do_fill():
    ss = st.session_state
    text = ss.get("spoken", "").strip()
    g = ss.get("audio_gen", 0)
    up, mic = ss.get(f"upl_{g}"), ss.get(f"mic_{g}")
    src = up or mic
    try:
        if not (S.get("GEMINI_API_KEY") or S.get("ANTHROPIC_API_KEY")):
            ss["msg"] = ("error", "API key nahi mili. .streamlit/secrets.toml mein GEMINI_API_KEY daalein, phir app dobara chalayein. Tab tak form haath se bhar sakte hain.")
            return
        if src is not None:
            data = src.getvalue()
            h = hash(data)
            if ss.get("last_audio") != h or not text:
                ext = (src.name.rsplit(".", 1)[-1].lower() if up else "wav")
                mime = MIME.get(ext, "audio/wav")
                fname = "voice." + ("ogg" if ext in ("opus", "oga") else ext)
                ss["spoken"] = text = transcribe(data, mime, fname)
                ss["last_audio"] = h
        if not text:
            ss["msg"] = ("warning", "Pehle bolein, audio file upload karein ya likhein.")
            return
        filled = apply(extract(text))
        empty = [LABEL[k] for k in MAIN if not ss["f_" + k]]
        if not get_items(ss):
            empty.insert(0, "Items")
        if filled:
            m = f"{len(filled)} field bhare: " + ", ".join(filled) + "."
            if empty:
                m += " Baaki haath se bharein: " + ", ".join(empty) + "."
            ss["msg"] = ("success", m + " Check karke theek karein.")
        else:
            ss["msg"] = ("warning", "Awaaz/text mein koi field nahi mila. Form haath se bhar sakte hain, ya dobara bolkar dekhein.")
    except Exception as e:
        ss["msg"] = ("error", f"Error: {e}")

def add_item():
    if st.session_state["n_items"] < MAXI:
        st.session_state["n_items"] += 1

def del_item():
    n = st.session_state["n_items"]
    if n > 1:
        for p in ("ipk", "ipack", "idesc"):
            st.session_state[f"f_{p}_{n - 1}"] = ""
        st.session_state["n_items"] = n - 1

def _lr_key_del(key):
    """Edit mein LR ka number badla (ya purane number mein space tha) to purani entry hatao."""
    sb = _sb()
    if sb:
        import requests
        _chk(requests.delete(sb[0] + "/rest/v1/" + TABLE, headers=sb[1], params={"lr_no": "eq." + str(key)}, timeout=20))
    else:
        with db() as c:
            c.execute("delete from lr where lr_no=?", (str(key),))
    st.cache_data.clear()


def save_current(d, auto=False):
    """LR ko save/update karta hai. auto=True: PDF download par apne aap."""
    ss = st.session_state
    no = str(d.get("lr_no", "")).strip()
    d = dict(d, lr_no=no)   # LR number ke aage-peeche ka space hata do
    _old_edit = ss.get("edit_lr")
    if not no or not (d["consignee"] or truck_key(d.get("truck"))):   # LR No. + Truck No. kaafi hai
        ss["msg2"] = ("warning" if auto else "error", "LR No aur Truck No (ya Consignee) zaroori hain" + (" - isliye LR save nahi hua." if auto else "."))
        return False
    try:
        if lr_exists(no) and _norm_no(_old_edit) != _norm_no(no):
            ss["msg2"] = ("error", f"LR {no} pehle se saved hai, naya save nahi hua. LR number badlein, ya 'Saved LR' se use edit karein.")
            return False
        was = _norm_no(_old_edit) == _norm_no(no)
        lr_save(d)
        if str(_old_edit or "").strip() and str(_old_edit) != no:   # number badla / purane mein space tha
            try:
                _lr_key_del(_old_edit)
            except Exception:
                pass
        ss["edit_lr"] = no
        ss["msg2"] = ("success", f"LR {no} " + ("update ho gaya." if was else "save ho gaya."))
        return True
    except Exception as e:
        ss["msg2"] = ("error", f"LR save nahi hua: {e}")
        return False

def save_print_cb(d):
    """Save + Print: pehle LR save, phir print khulega."""
    if save_current(d):
        st.session_state["do_print_lr"] = True

def dl_cb(d, *wa):
    save_current(d, auto=True)
    if wa:
        wa_after_download(*wa)

def edit_lr_cb(d):
    for _pick_clear_ in ("consignor", "consignee", "frm", "to"):
        st.session_state["pick_" + _pick_clear_] = None
    ss = st.session_state
    for k in KEYS:
        ss["f_" + k] = str(d.get(k, "") or "")
    items = d.get("items") or []
    ss["n_items"] = max(1, min(len(items), MAXI))
    for i in range(MAXI):
        it = items[i] if i < len(items) else {}
        ss[f"f_ipk_{i}"] = str(it.get("packages", "") or "")
        ss[f"f_ipack_{i}"] = str(it.get("packing", "") or "")
        ss[f"f_idesc_{i}"] = str(it.get("descr", "") or "")
    ss["f_ftype"] = d.get("ftype") if d.get("ftype") in ("TBB", "To Pay", "Paid") else "TBB"
    ss["f_weight"] = wtxt(d, "weight")
    ss["f_sign"] = bool(d.get("sign", True))
    gm = gst_master()
    ss["f_cnor_gst"] = d.get("consignor_gst") or gm.get(_pkey(d.get("consignor")), "")
    ss["f_cnee_gst"] = d.get("consignee_gst") or gm.get(_pkey(d.get("consignee")), "")
    ss["f_po"] = d.get("po_no", "")
    ss["f_rate"] = str(d.get("rate", "") or "")
    ss["f_runit"] = d.get("runit") if d.get("runit") in RATE_UNITS else "BAG"
    try:
        ss["f_date"] = dt.date.fromisoformat(str(d.get("date")))
    except ValueError:
        ss["f_date"] = dt.date.today()
    ss["edit_lr"] = d["lr_no"]
    ss["page"] = "Naya LR"

def pk_total(ss):
    return sum(pk_num(ss.get(f"f_ipk_{i}")) for i in range(int(ss.get("n_items", 1))))

def _lr_rate_cb():
    """LR form: Rate / unit / bag / weight badla to Freight = (bag ya weight) x Rate."""
    ss = st.session_state
    if ss.get("f_runit") == "BAG":
        n = pk_total(ss); q = f"{n:g} BAG" if n else ""
    else:
        w, wu = parse_wt(ss.get("f_weight", "")); q = f"{w} {wu}" if w else ""
    a = rate_amount(q, ss.get("f_rate"), ss.get("f_runit"))
    if a is not None:
        ss["f_freight"] = f"{a:.2f}".rstrip("0").rstrip(".")

@st.fragment
def _party_block():
    """Consignor/Consignee aur From/To: dropdown chunne par sirf ye hissa dobara chalta hai - jaldi select hota hai."""
    for who, gk in (("consignor", "f_cnor_gst"), ("consignee", "f_cnee_gst")):
        _pn = party_names()
        st.selectbox(f"📋 Saved {who} chunein", _pn, index=None, key="pick_" + who,
                     placeholder="Naam type karke dhoondhein, ya neeche naya naam likhein",
                     on_change=_party_pick_cb, args=(who,))
        n1, n2 = st.columns([2, 1])
        n1.text_input(who.capitalize(), key="f_" + who, on_change=_party_gst_cb, args=(who,))
        n2.text_input(f"{who.capitalize()} GSTIN", key=gk, on_change=_gst_upper_cb, args=(gk,),
                      placeholder="ek baar daalne par yaad rahega")
        g = str(st.session_state.get(gk, "")).strip()
        if g and not GSTIN_RE.match(g):
            n2.caption("⚠️ GSTIN sahi nahi lag raha (15 akshar, jaise 11ALIPS5279G1ZW)")
    c1, c2 = st.columns(2)
    _pl = place_names()
    for col_, k, lab in ((c1, "frm", "From"), (c2, "to", "To")):
        col_.selectbox(f"📋 Saved {lab} chunein", _pl, index=None, key="pick_" + k,
                       placeholder="Jagah type karke dhoondhein", on_change=_place_pick_cb, args=(k,))
        col_.text_input(lab, key="f_" + k)
    _okp = all(str(st.session_state.get("f_" + _w) or "").strip() for _w in ("consignor", "consignee"))
    if not st.session_state.get("_pb_full") and st.session_state.get("_pb_okp") != _okp:
        st.session_state["_pb_okp"] = _okp
        st.rerun()   # dono party bhar gaye/khaali hue: poora page taaza (Save button chalu/band)
    st.session_state["_pb_okp"] = _okp

def reset_form():
    for _pick_clear_ in ("consignor", "consignee", "frm", "to"):
        st.session_state["pick_" + _pick_clear_] = None
    st.session_state["edit_lr"] = None
    st.session_state["n_items"] = 1
    for i in range(MAXI):
        for p in ("ipk", "ipack", "idesc"):
            st.session_state[f"f_{p}_{i}"] = ""
    for k in KEYS:
        st.session_state["f_" + k] = ""
    st.session_state["f_ftype"] = "TBB"
    st.session_state["f_cnor_gst"] = ""; st.session_state["f_cnee_gst"] = ""; st.session_state["f_po"] = ""
    st.session_state["f_rate"] = ""; st.session_state["f_runit"] = "BAG"
    st.session_state["spoken"] = ""
    st.session_state["last_audio"] = None
    # mic recording aur upload ki hui file bhi hatao: naya key = naya khaali widget
    _g = st.session_state.get("audio_gen", 0)
    for _k in (f"mic_{_g}", f"upl_{_g}"):
        st.session_state.pop(_k, None)
    st.session_state["audio_gen"] = _g + 1

# ---------- QR viewer: QR scan karne par LR khulta hai ----------
if "lr" in st.query_params:
    try:
        _d = lr_from_token(str(st.query_params["lr"]))
        st.title("🚚 " + (cfg("COMPANY_NAME") or "LR"))
        st.subheader(f"LR No: {_d['lr_no']}")
        _pdf = make_pdf(_d)
        _png = pdf_to_png(_pdf)
        if _png:
            st.image(_png, use_container_width=True)
        else:
            st.info(f"{_d['frm']} se {_d['to']} | {_d['consignor']} -> {_d['consignee']} | Truck {_d['truck']}")
        st.download_button("📄 LR PDF download karein", _pdf, file_name=pdf_name(_d), mime="application/pdf",
                           use_container_width=True, type="primary")
    except Exception:
        st.error("Ye LR link sahi nahi hai ya badal diya gaya hai. Nayi QR scan karein.")
    st.stop()


# ---------- BILL / INVOICE (har LR ka ek bill, GST invoice format) ----------
GST_STATES = {"01": "Jammu & Kashmir", "02": "Himachal Pradesh", "03": "Punjab", "04": "Chandigarh", "05": "Uttarakhand",
    "06": "Haryana", "07": "Delhi", "08": "Rajasthan", "09": "Uttar Pradesh", "10": "Bihar", "11": "Sikkim",
    "12": "Arunachal Pradesh", "13": "Nagaland", "14": "Manipur", "15": "Mizoram", "16": "Tripura", "17": "Meghalaya",
    "18": "Assam", "19": "West Bengal", "20": "Jharkhand", "21": "Odisha", "22": "Chhattisgarh", "23": "Madhya Pradesh",
    "24": "Gujarat", "26": "Dadra & Nagar Haveli and Daman & Diu", "27": "Maharashtra", "29": "Karnataka", "30": "Goa",
    "31": "Lakshadweep", "32": "Kerala", "33": "Tamil Nadu", "34": "Puducherry", "35": "Andaman & Nicobar Islands",
    "36": "Telangana", "37": "Andhra Pradesh", "38": "Ladakh", "97": "Other Territory"}
TAX_OPTS = {   # GST 18%: total mein judta hai (attached invoice jaisa) | RCM: sirf note | Non GST: kuch nahi
    "FCM18": "GST 18% (bill mein judega)",
    "RCM5": "GST (RCM 5%)",
    "NONE": "Non GST",
}

def tax_mode(v):
    v = str(v or "")
    if v in TAX_OPTS:
        return v
    return "RCM5" if v.startswith("RCM") else "FCM18"
TAX_RATE = {"NONE": 0, "RCM5": 5, "FCM5": 5, "FCM12": 12, "FCM18": 18}

def state_of(gstin, fallback=""):
    """GSTIN ke pehle 2 ank se state code. Na ho to fallback code."""
    g = str(gstin or "").strip()
    code = g[:2] if len(g) >= 2 and g[:2].isdigit() else str(fallback or "")
    return code, GST_STATES.get(code, "")

def inr(x):
    """Indian style: 1,23,456.00"""
    v = round(float(x or 0) + 1e-9, 2)
    neg = v < 0; v = abs(v)
    whole, dec = f"{v:.2f}".split(".")
    if len(whole) > 3:
        head, tail = whole[:-3], whole[-3:]
        head = ",".join([head[max(0, i - 2):i] for i in range(len(head), 0, -2)][::-1])
        whole = head + "," + tail
    return ("-" if neg else "") + whole + "." + dec

_ONES = ["", "One", "Two", "Three", "Four", "Five", "Six", "Seven", "Eight", "Nine", "Ten", "Eleven", "Twelve",
         "Thirteen", "Fourteen", "Fifteen", "Sixteen", "Seventeen", "Eighteen", "Nineteen"]
_TENS = ["", "", "Twenty", "Thirty", "Forty", "Fifty", "Sixty", "Seventy", "Eighty", "Ninety"]
def _w99(n):
    return _ONES[n] if n < 20 else (_TENS[n // 10] + (" " + _ONES[n % 10] if n % 10 else ""))
def _w999(n):
    h, r = divmod(n, 100)
    return ((_ONES[h] + " Hundred" + (" " if r else "")) if h else "") + (_w99(r) if r else "")
def words_in(n):
    n = int(n)
    if n == 0:
        return "Zero"
    out = []
    for div, name in ((10 ** 7, "Crore"), (10 ** 5, "Lakh"), (1000, "Thousand")):
        q, n = divmod(n, div)
        if q:
            out.append((words_in(q) if q > 99 else _w99(q)) + " " + name)
    if n:
        out.append(_w999(n))
    return " ".join(out)
def amount_words(x):
    v = round(float(x or 0) + 1e-9, 2)
    r, p = int(v), int(round((v - int(v)) * 100))
    return "INR " + words_in(r) + (f" and {words_in(p)} paise" if p else "") + " Only"

def tax_calc(b):
    """(rate, igst?, taxable, half/igst amount, total tax, grand total)"""
    mode = tax_mode(b.get("tax")); rate = TAX_RATE.get(mode, 0)
    taxable = num(b.get("amount"))
    comp = state_of(cfg("GSTIN"), "19")[0] or "19"
    buyer = b.get("buyer_state") or comp
    igst = buyer != comp
    tax = round(taxable * rate / 100, 2)
    grand = taxable + (tax if mode.startswith("FCM") else 0)
    return rate, igst, taxable, tax, grand

def fmt_d(x):
    try:
        return dt.date.fromisoformat(str(x)).strftime("%d-%b-%y")
    except ValueError:
        return str(x or "")

# ---- chhoti key-value jagah (online: Supabase special row, laptop: settings) ----
def kv_get(key):
    sb = _sb()
    if sb:
        import requests
        r = requests.get(sb[0] + "/rest/v1/" + TABLE + f"?select=data&lr_no=eq.{key}", headers=sb[1], timeout=20)
        _chk(r)
        rows = r.json()
        return rows[0]["data"] if rows else ""
    with db() as c:
        r = c.execute("select v from settings where k=?", (key,)).fetchone()
    return r[0] if r and r[0] else ""

def kv_set(key, val):
    sb = _sb()
    if sb:
        import requests
        h = dict(sb[1]); h["Prefer"] = "resolution=merge-duplicates"
        r = requests.post(sb[0] + "/rest/v1/" + TABLE + "?on_conflict=lr_no", headers=h, timeout=20,
                          json={"lr_no": key, "data": val, "updated": "2000-01-01T00:00:00Z"})
        _chk(r)
        return
    with db() as c:
        c.execute("insert or replace into settings values(?,?)", (key, val))

PARTY_KEY = "__BILL_PARTIES__"
SEED_PARTIES = {"ADHUNIK CONSTRUCTION CO": {"name": "ADHUNIK CONSTRUCTION CO", "addr": "1 st Floor, 0, Samdur, Samdur Goverment School, Upper Tadong, Gangtok, Sikkim",
                                           "gstin": "11ALIPS5279G1ZW", "state": "11", "tax": "FCM18"}}   # invoice copy se
def bill_parties():
    raw = kv_get(PARTY_KEY)   # network error yahan se upar jaata hai - warna save par purani list mit jaati
    if not raw:
        return json.loads(json.dumps(SEED_PARTIES))
    try:
        return json.loads(raw)
    except ValueError:
        return {}

def bill_party_save(name, addr, gstin, state, tax):
    if not str(name).strip():
        return
    p = bill_parties()
    rec = dict(p.get(_pkey(name), {}))
    rec.update({"name": str(name).strip(), "addr": addr, "gstin": str(gstin).strip().upper(), "state": state, "tax": tax})
    p[_pkey(name)] = rec
    kv_set(PARTY_KEY, json.dumps(p, ensure_ascii=False)); party_names.clear(); place_names.clear(); truck_names.clear()

def bill_party_delete(name):
    p = bill_parties()
    if p.pop(_pkey(name), None) is not None:
        kv_set(PARTY_KEY, json.dumps(p, ensure_ascii=False)); party_names.clear(); place_names.clear(); truck_names.clear()

def bill_numbers(skip_lr=None, rows=None):
    out = {}
    try:
        for x in (rows if rows is not None else lr_all(True)):
            b = x.get("bill") or {}
            if b.get("inv_no") and _norm_no(x["lr_no"]) != _norm_no(skip_lr):
                out[_norm_no(b["inv_no"])] = x["lr_no"]
    except Exception:
        pass
    return out

def fin_year(day=None):
    day = day or dt.date.today()
    y = day.year if day.month >= 4 else day.year - 1
    return f"{y % 100:02d}-{(y + 1) % 100:02d}"

def next_bill_no(day=None):
    """017/26-27 jaisa number. Har financial year (1 April) se 001 se shuru."""
    pre, fy = cfg("BILL_PREFIX", ""), fin_year(day)
    nums, any_ = [], False
    for k in bill_numbers():
        m = re.fullmatch(re.escape(pre.upper()) + r"(\d+)/(\d\d-\d\d)", k)
        if m:
            any_ = True
            if m.group(2) == fy:
                nums.append(int(m.group(1)))
    try:
        start = int(cfg("BILL_START", "1") or 1)
    except ValueError:
        start = 1
    n = max(nums) + 1 if nums else (1 if any_ else start)
    return f"{pre}{n:03d}/{fy}"

def _bill_date_cb(d):
    """Naye bill ki date doosre financial year mein gayi to number bhi usi year ka."""
    ss = st.session_state
    no = str(ss.get("b_inv_no", "")); fy = fin_year(ss["b_inv_date"])
    if not d.get("bill") and re.search(r"/\d\d-\d\d$", no) and not no.endswith("/" + fy):
        ss["b_inv_no"] = next_bill_no(ss["b_inv_date"])

def lr_line(d):
    """Ek LR se bill ki ek line: maal, quantity (bag ya weight), rate, amount, other charges."""
    items = [it for it in (d.get("items") or []) if any(str(v or "").strip() for v in it.values())]
    pk = sum(pk_num(it.get("packages")) for it in items)
    packs = list(dict.fromkeys(str(it.get("packing") or "").strip().upper() for it in items if it.get("packing")))
    unit = d.get("runit") if (num(d.get("rate")) and d.get("runit") in RATE_UNITS) else ("BAG" if pk else d.get("wunit") if d.get("weight") and d.get("wunit") in ("MT", "KG") else "FIXED")
    if unit in ("MT", "KG") or not pk:
        qty = wtxt(d) if d.get("weight") else "1 Fixed"
    else:
        qty = f"{pk:g} " + (packs[0] if len(packs) == 1 else "PKG" if packs else "BAG")
    descr = ", ".join(dict.fromkeys(str(it.get("descr") or "").strip() for it in items if it.get("descr"))) or "GOODS"
    ch = lr_charges(d)
    return {"lr_no": str(d.get("lr_no", "")), "descr": re.sub(r"\s+", " ", descr).strip().upper(), "qty": qty,
            "rate": str(d.get("rate", "") or ""), "runit": unit, "amount": str(d.get("freight", "") or ""), "oth": f"{ch:g}" if ch else ""}

def bill_lr_info(ds):
    """Kai LR ki truck / date / remarks bill ke liye - customer ki invoice copy ki tarah."""
    def f(x, p):
        try:
            return dt.date.fromisoformat(str(x)).strftime(p)
        except ValueError:
            return str(x or "")
    rem = " AND ".join(" ".join(x for x in (str(x_.get("truck") or "").upper(), (lambda q: "" if q == "1 Fixed" else q)(lr_line(x_)["qty"]),
                                            "ON " + f(x_.get("date"), "%d.%m.%y")) if x) for x_ in ds)
    if len(ds) > 5:   # bahut LR: chhote khane mein list nahi aati, poori detail Remarks mein
        nos = [str(x.get("lr_no")) for x in ds]; days = sorted(str(x.get("date")) for x in ds)
        return {"dn": f"{len(ds)} LR - SEE REMARKS", "dn_date": fmt_d(days[0]) + (" to " + fmt_d(days[-1]) if days[-1] != days[0] else ""),
                "disp_doc": f"{nos[0]} ... {nos[-1]} ({len(nos)} LR)", "remarks": rem,
                "dest": ", ".join(dict.fromkeys(str(x.get("to") or "").upper() for x in ds if x.get("to"))),
                "vehicle": ", ".join(dict.fromkeys(str(x.get("truck") or "").upper() for x in ds if x.get("truck")))}
    return {"dn": ", ".join(str(x.get("truck") or "").upper() for x in ds if x.get("truck")), "dn_date": ", ".join(fmt_d(x.get("date")) for x in ds),
            "disp_doc": ", ".join(str(x.get("lr_no")) for x in ds), "remarks": rem,
            "dest": ", ".join(dict.fromkeys(str(x.get("to") or "").upper() for x in ds if x.get("to"))),
            "vehicle": ", ".join(dict.fromkeys(str(x.get("truck") or "").upper() for x in ds if x.get("truck")))}

RATE_UNITS = {"BAG": "Per Bag / Package", "MT": "Per MT", "KG": "Per KG", "FIXED": "Fixed"}

def rate_txt(x):
    """Bill par rate: jaise '850.00/MT' ya '2.50/KG'; rate na ho to khaali."""
    r = num(x.get("rate"))
    if not r:
        return ""
    u = str(x.get("runit") or "").upper()
    return inr(r) + (f"/{u}" if u in ("MT", "KG") else "")

def rate_amount(qty, rate, unit):
    """Quantity x Rate (MT/KG badal kar). Fixed ho to rate hi amount. Na bane to None."""
    r = num(rate)
    if not r:
        return None
    unit = str(unit or "").upper()
    if unit == "FIXED":
        return round(r, 2)
    m = re.match(r"\s*([\d,]*\.?\d+)\s*([A-Za-z]*)", str(qty or ""))
    if not m:
        return None
    q = float(m.group(1).replace(",", "")); qu = m.group(2).upper()
    if unit == "BAG" and qu in ("MT", "KG", "FIXED") or unit in ("MT", "KG") and qu not in ("MT", "KG", ""):
        return None   # bag ka rate weight par (ya ulta) nahi lagta
    if qu == "MT" and unit == "KG":
        q *= 1000
    elif qu == "KG" and unit == "MT":
        q /= 1000
    return round(q * r, 2)

def bill_lines(d, b):
    """Bill ki saari lines (purane ek-LR wale bill ke liye bhi)."""
    ls = [x for x in (b.get("lines") or []) if isinstance(x, dict)]
    if ls:
        return ls
    return [{"lr_no": str(d.get("lr_no", "")), "descr": b.get("descr", ""), "qty": b.get("qty", ""),
             "rate": b.get("rate", ""), "runit": b.get("runit", ""), "amount": b.get("amount", "")}]

def qty_total(lines):
    """Sab line ka unit ek ho to jod (jaise 3 Fixed), warna khaali."""
    tot, unit = 0.0, None
    for ln in lines:
        m = re.match(r"\s*([\d,]*\.?\d+)\s*(.*)$", str(ln.get("qty", "") or ""))
        if not m:
            return ""
        u = m.group(2).strip().upper()
        if unit is None:
            unit = u
        elif u != unit:
            return ""
        tot += float(m.group(1).replace(",", ""))
    if unit is None:
        return ""
    u0 = next((re.match(r"\s*[\d,.]+\s*(.*)$", str(l.get("qty"))).group(1).strip() for l in lines), unit)
    return f"{tot:g} {u0}"

def _bill_defaults_lr(d):
    """LR se bill ke shuru ke details."""
    ln = lr_line(d)
    return {"lines": [ln], "lrs": [str(d.get("lr_no", ""))], "inv_no": next_bill_no(), "inv_date": str(dt.date.today()), "bill_to": "Consignee",
            "buyer": d.get("consignee", ""), "ship_same": True, "shipto": d.get("consignee", ""),
            "through": "", "order": d.get("po_no", ""), "order_date": "", "terms": cfg("BILL_TERMS"), "lading": "", "vessel": "", "receipt": "",
            "loading": "", "discharge": "", "descr": ln["descr"], "hsn": cfg("BILL_HSN"), "qty": ln["qty"],
            "amount": str(d.get("freight", "") or ""), "sign": True, **bill_lr_info([d])}

def bill_defaults(d, *a, **k):
    """LR se bill ke shuru ke details (bina LR ho to sab khaali)."""
    b = _bill_defaults_lr(d, *a, **k)
    if is_nolr(d):
        if str(b.get("inv_no", "")).startswith(NOLR_PRE):   # bill no. LR no. se banta tha - bina LR mein naya number
            try:
                _u = {str((x.get("bill") or {}).get("inv_no", "")).strip().upper() for x in lr_all(True)}
            except Exception:
                _u = set()
            _n = 1
            while f"B-{_n}" in _u:
                _n += 1
            b["inv_no"] = f"B-{_n}"
        for k_ in ("buyer", "shipto", "dn", "disp_doc", "through", "dest", "vehicle", "descr", "qty", "amount", "rate", "lading"):
            if k_ in b:
                b[k_] = ""
        if "bill_to" in b:
            b["bill_to"] = "Doosri party"
        b["lines"] = [{"lr_no": d["lr_no"], "descr": "", "qty": "", "rate": "", "runit": "FIXED", "amount": ""}]
        b["lrs"] = [d["lr_no"]]
    return b

def _rupee(c, x, y, sz):
    """Rupee ka nishaan (Helvetica mein nahi hota), x,y = baseline ka baayan kona."""
    w = sz * 0.55; t = y + sz * 0.70
    c.setLineWidth(sz * 0.07); c.setStrokeColorRGB(0, 0, 0)
    c.line(x, t, x + w, t); c.line(x, t - sz * 0.22, x + w, t - sz * 0.22)
    p = c.beginPath(); p.moveTo(x, t); p.curveTo(x + w * 0.95, t, x + w * 0.95, t - sz * 0.42, x, t - sz * 0.42)
    c.drawPath(p, stroke=1, fill=0)
    c.line(x, t - sz * 0.42, x + w * 0.8, y)
    return w + sz * 0.25

BANK_FIELDS = [("BANK_NAME", "Bank ka naam", ""), ("BANK_AC", "Bank A/c No.", ""), ("BANK_BRANCH", "Bank Branch", ""),
               ("BANK_IFSC", "IFS Code", ""), ("BANK_SWIFT", "SWIFT Code (na ho to khaali)", "")]

def bill_groups(lines, gst):
    """Ek jaise maal + rate wali LR ek hi line mein (jaise CEMENT 960 BAG @80)."""
    out, idx = [], {}
    oth = 0.0
    for x in lines:
        oth += num(x.get("oth"))
        goods = re.sub(r"\s+", " ", str(x.get("descr") or "")).strip().upper()
        m = re.match(r"\s*([\d,]*\.?\d+)\s*(.*)$", str(x.get("qty") or ""))
        q, u = (float(m.group(1).replace(",", "")), m.group(2).strip().upper()) if m else (None, str(x.get("qty") or ""))
        r = num(x.get("rate")) if str(x.get("runit")) != "FIXED" else 0
        key = (goods, u, r, x.get("runit") if r else "") if q is not None else (goods, len(out))
        if key in idx:
            g = out[idx[key]]; g["q"] += q; g["amt"] += num(x.get("amount"))
        else:
            idx[key] = len(out)
            out.append({"goods": goods, "q": q, "u": u, "rate": r, "runit": x.get("runit"), "amt": num(x.get("amount"))})
    pc = f" ({gst:g}%)" if gst else ""
    res = []
    for g in out:
        qt = (f"{g['q']:g} {g['u']}".strip() if g["q"] is not None else g["u"])
        if qt.upper() == "1 FIXED":
            qt = ""
        per = f"/{g['runit']}" if g["runit"] in ("MT", "KG") else ""
        sub = " ".join(x for x in (g["goods"], qt, f"@{g['rate']:g}{per}" if g["rate"] else "") if x)
        res.append((f"{cfg('BILL_TITLE', 'TRANSPORTATION FOR')} {g['goods']}".strip() + pc, sub if (qt or g["rate"]) else "", g["amt"]))
    if oth:
        res.append(("OTHER CHARGES" + pc, "HAMALI / RISK / STATISTICAL / DD / COLLECTION", oth))
    return res

def make_bill_pdf(d, b):
    """Tax Invoice - BIKASH AGARWAL ki apni invoice copy (Tally format) jaisa, A4."""
    from reportlab.lib.utils import simpleSplit, ImageReader
    from reportlab.pdfbase.pdfmetrics import stringWidth
    W, H = 595.0, 842.0
    Q = W / 1052.0
    buf = io.BytesIO()
    c = canvas.Canvas(buf, pagesize=(W, H))
    c.setTitle(f"Invoice {b.get('inv_no', '')}")
    R, B, I = "Helvetica", "Helvetica-Bold", "Helvetica-Oblique"
    X = lambda x: x * Q
    Y = lambda y: H - y * Q
    def T(x, y, s, sz=8.6, f=R, al="l", maxw=None):
        s = str(s or "")
        if not s:
            return
        while maxw and stringWidth(s, f, sz) > maxw * Q and sz > 3.5:
            sz -= 0.2
        c.setFillColorRGB(0, 0, 0); c.setFont(f, sz)
        {"l": c.drawString, "c": c.drawCentredString, "r": c.drawRightString}[al](X(x), Y(y), s)
    def L(x1, y1, x2, y2, w=0.6):
        c.setStrokeColorRGB(0.1, 0.1, 0.1); c.setLineWidth(w); c.line(X(x1), Y(y1), X(x2), Y(y2))
    def wrap(s, f, sz, w):
        out = []
        for part in str(s or "").split("\n"):
            out += simpleSplit(part, f, sz, w * Q) or [""]
        return out
    def fitwrap(s, f, sz, w, nmax, lo=4.2):
        ls = wrap(s, f, sz, w)
        while len(ls) > nmax and sz > lo:
            sz -= 0.2; ls = wrap(s, f, sz, w)
        return ls[:nmax], sz

    COMPANY = cfg("COMPANY_NAME", "BIKASH AGARWAL").upper()
    cg = str(cfg("GSTIN")).strip().upper()
    ccode, cstate = state_of(cg, "19")
    rate, igst, taxable, tax, grand = tax_calc(b)
    mode = tax_mode(b.get("tax"))
    fwd = mode.startswith("FCM")
    blines = bill_lines(d, b)
    copies = [x.strip().upper() for x in str(cfg("BILL_COPIES", "")).split(",") if x.strip()] or [""]
    X0, XM, XN, X1 = 60, 597, 774, 957

    for COPY in copies:
        c.setFillColorRGB(1, 1, 1); c.rect(0, 0, W, H, stroke=0, fill=1)
        T(500, 51, "Tax Invoice" if mode != "NONE" else "Invoice", 9, B, "c")
        if COPY:
            T(X1, 51, f"({COPY})", 7.5, I, "r")
        # ---- company ----
        T(63, 75, COMPANY, 9.2, B, maxw=520)
        ad, sz = fitwrap(cfg("COMPANY_ADDRESS"), R, 8.6, 520, 2)
        y = 92
        for ln in ad:
            T(63, y, ln, sz); y += 16
        for ln in (f"GSTIN/UIN: {cg}", f"State Name :  {cstate}, Code : {ccode}", f"Contact : {cfg('MOBILES')}" if cfg("MOBILES") else "",
                   f"E-Mail : {cfg('EMAIL')}" if cfg("EMAIL") else ""):
            if ln:
                T(63, y, ln, 8.6, maxw=520); y += 16.3
        # ---- consignee / buyer ----
        def party(y, lab, name, addr, gstin, sc, pos=False):
            T(63, y, lab, 8.2)
            T(63, y + 17, str(name or "").upper(), 9, B, maxw=520); yy = y + 35
            al_, s_ = fitwrap(str(addr or "").replace("\n", ", ").strip(", "), R, 8.6, 520, 3)
            for ln in [x for x in al_ if x]:
                T(63, yy, ln, s_); yy += 16
            sn = GST_STATES.get(sc or "", "")
            rows = [("GSTIN/UIN", gstin)] if gstin else []
            if sn:
                rows.append(("State Name", f"{sn}, Code : {sc}"))
                if pos:
                    rows.append(("Place of Supply", sn))
            for k, v in rows:
                T(63, yy, k, 8.6); T(179, yy, f": {v}", 8.6, maxw=405); yy += 16.3
        bu = [b.get(k) for k in ("buyer", "buyer_addr", "buyer_gstin", "buyer_state")]
        sh = bu if b.get("ship_same", True) else [b.get(k) for k in ("shipto", "ship_addr", "ship_gstin", "ship_state")]
        L(X0, 183, XM, 183); party(201, "Consignee (Ship to)", *sh)
        L(X0, 292, XM, 292); party(310, "Buyer (Bill to)", *bu, pos=True)
        # ---- daayan: invoice details ----
        dx = lambda k: b.get(k) or ""
        grid = [("Invoice No.", dx("inv_no"), 1, "Dated", fmt_d(dx("inv_date")), 1),
                ("Delivery Note", dx("dn"), 1, "Mode/Terms of Payment", dx("terms"), 1),
                ("Buyer's Order No.", dx("order"), 1, "Dated", dx("order_date"), 1),
                ("Dispatch Doc No.", dx("disp_doc"), 1, "Delivery Note Date", dx("dn_date"), 1),
                ("Dispatched through", dx("through"), 1, "Destination", dx("dest"), 1),
                ("Vessel/Flight No.", dx("vessel"), 1, "Place of receipt by shipper:", dx("receipt"), 1),
                ("City/Port of Loading", dx("loading"), 1, "City/Port of Discharge", dx("discharge"), 1)]
        for i, (k1, v1, _1, k2, v2, _2) in enumerate(grid):
            yt = 55 + i * 34
            for x, w, k, v in ((XM + 3, 172, k1, v1), (XN + 3, 178, k2, v2)):
                T(x, yt + 13.5, k, 7.9, maxw=w)
                v = re.sub(r"\s+", " ", str(v))
                ls, s_ = fitwrap(v, B, 8.6, w, 1, 4.6)
                if stringWidth(v, B, s_) > w * Q + 1:   # bahut lambi list: 2 chhoti line
                    ls, s_ = fitwrap(v, B, 4.6, w, 2, 2.6)
                    for q_, ln in enumerate(ls):
                        T(x, yt + 22 + 8.5 * q_, ln, s_, B, maxw=w)
                else:
                    T(x, yt + 28, v, s_, B, maxw=w)
            if i:
                L(XM, yt, X1, yt)
        L(XM, 293, X1, 293); L(XN, 55, XN, 293); L(XM, 55, XM, 425)
        T(XM + 3, 312, "Terms of Delivery", 7.9)
        for q_, ln in enumerate(wrap(dx("lading"), B, 8, 225)[:5]):
            T(XM + 3, 330 + 16 * q_, ln, 8, B, maxw=225)
        try:
            _draw_qr(c, bill_qr_payload(d, b), X(X1 - 118), 298 * Q, 112 * Q, H)
            T(X1 - 62, 420, "Scan to view bill" if cfg("APP_URL") else "Scan: bill details", 5.5, R, "c")
        except Exception:
            pass
        # ---- items ----
        CX = [60, 78, 432, 512, 564, 642, 724, 804, 836, 957]
        L(X0, 425, X1, 425); L(X0, 465, X1, 465)
        T(63, 441, "Sl", 7); T(62, 460, "No.", 5.8)
        for i, h in ((1, "Particulars"), (2, "HSN/SAC"), (4, "Part No."), (5, "Quantity"), (6, "Rate"), (7, "per"), (8, "Amount")):
            T((CX[i] + CX[i + 1]) / 2, 442, h, 7.3, R, "c", maxw=CX[i + 1] - CX[i] - 3)
        T(538, 442, "GST", 7.3, R, "c"); T(533, 463, "Rate", 7.3, R, "c")
        END, TB = 1255, 1278
        for x in CX[1:-1]:
            L(x, 425, x, TB)
        gl = bill_groups(blines, rate if fwd else 0)
        room = 1255 - 492 - 90
        sc = 1.0
        while True:
            wr = [(wrap(t, B, 8.6 * sc, 330 if False else 345), wrap(s, I, 8.4 * sc, 300) if s else [], a) for t, s, a in gl]
            need = sum((len(t) + len(s)) * 19 * sc + 9 * sc for t, s, a in wr)
            if need <= room or sc < 0.3:
                break
            sc -= 0.05
        y = 492
        for i, (t, s, a) in enumerate(wr):
            T(69, y, str(i + 1), 8.6 * sc, R, "c", maxw=15)
            T(434, y + 2, b.get("hsn"), 8.4 * sc, maxw=76)
            if rate:
                T(538, y + 2, f"{rate:g} %", 8.4 * sc, R, "c")
            T(942, y, inr(a), 8.8 * sc, B, "r", maxw=104)
            for ln in t:
                T(426 if False else 84, y, ln, 8.6 * sc, B, maxw=345); y += 19 * sc
            for ln in s:
                T(123, y, ln, 8.4 * sc, I, maxw=305); y += 19 * sc
            y += 9 * sc
        if fwd and tax:
            L(838, y - 14, 942, y - 14)
            T(942, y + 4, inr(taxable), 8.6, R, "r"); y += 20
            half = round(tax / 2, 2)
            for lab, v in ([("IGST", tax)] if igst else [("CGST", half), ("SGST", round(tax - half, 2))]):
                T(416, y, lab, 8.6, B, "r"); T(942, y, inr(v), 8.8, B, "r"); y += 18
        elif mode.startswith("RCM"):
            T(84, y + 10, f"Tax payable under Reverse Charge ({'IGST' if igst else 'CGST+SGST'} {rate:g}%): Rs {inr(tax)}", 7.6, I, maxw=345)
        # ---- total ----
        L(X0, END, X1, END); L(X0, TB, X1, TB)
        T(417, 1273.5, "TOTAL", 11.5, B, "r")   # bada aur bold
        gs, gz = inr(grand), 12
        while stringWidth(gs, B, gz) + gz > 112 * Q and gz > 5:
            gz -= 0.2
        T(942, 1273, gs, gz, B, "r")
        _rupee(c, X(942) - stringWidth(gs, B, gz) - gz * 0.85, Y(1273), gz - 1)
        T(63, 1294, "Amount Chargeable (in words)", 7); T(945, 1294, "E. & O.E", 7.6, I, "r")
        ls, s_ = fitwrap(amount_words(grand), B, 8.6, 435, 2)
        for q_, ln in enumerate(ls):
            T(63, 1315 + 15 * q_, ln, s_, B)
        # ---- bank ----
        T(512, 1312, "Company's Bank Details", 8)
        yb = 1328
        for k, v in (("Bank Name", cfg("BANK_NAME")), ("A/c No.", cfg("BANK_AC")),
                     ("Branch & IFS Code", " & ".join(x for x in (cfg("BANK_BRANCH"), cfg("BANK_IFSC")) if x)), ("SWIFT Code", cfg("BANK_SWIFT"))):
            T(512, yb, k, 8, maxw=112); T(627, yb, ":", 8); T(635, yb, v, 8, B, maxw=316); yb += 16
        # ---- remarks ----
        rem = re.sub(r"\s+", " ", str(b.get("remarks", "") or "")).strip()
        if rem:
            sz_ = 8.2
            while True:
                rl = wrap(rem.upper(), R, sz_, 440); st_ = sz_ * 1.95
                if len(rl) * st_ <= 88 or sz_ < 3.4:
                    break
                sz_ -= 0.2
            y = 1430 - (len(rl) - 1) * st_
            T(64, y - 17, "Remarks:", 7.2, I)
            for ln in rl:
                T(64, y, ln, sz_); y += st_
        # ---- signature ----
        L(510, 1376 + 4, X1, 1380); L(510, 1380, 510, 1437)
        T(940, 1393, f"for {COMPANY}", 7.4, B, "r", maxw=420)
        if b.get("sign", True):
            for f_, x_, w_ in ((STAMP, 520, 170), (SIGN, 700, 120)):
                if os.path.exists(f_):
                    try:
                        c.drawImage(ImageReader(f_), X(x_), Y(1434), X(w_), 48 * Q, preserveAspectRatio=True, anchor="c", mask="auto")
                    except Exception:
                        pass
        T(937, 1433, "Authorised Signatory", 7, R, "r")
        c.setLineWidth(0.8); c.setStrokeColorRGB(0.1, 0.1, 0.1); c.rect(X(X0), Y(1437), X(X1 - X0), (1437 - 55) * Q, stroke=1, fill=0)
        T(488, 1456, f"SUBJECT TO {cfg('JURISDICTION').upper()} JURISDICTION", 7, R, "c")
        T(488, 1480, "This is a Computer Generated Invoice", 6.6, R, "c")
        c.showPage()
    c.save()
    return buf.getvalue()

# ---- Bill ka QR: scan karne par yahi bill khulta hai (LR wale QR jaisa) ----
_BF = ["inv_no", "inv_date", "buyer", "buyer_addr", "buyer_gstin", "buyer_state", "ship_same", "shipto", "ship_addr",
       "ship_gstin", "ship_state", "dn", "dn_date", "disp_doc", "through", "dest", "vehicle", "order", "order_date", "terms",
       "vessel", "receipt", "loading", "discharge", "remarks", "lading", "descr", "hsn", "qty", "amount", "tax", "sign", "rate", "runit"]

def bill_token(d, b, addr_max=None):
    vals = []
    for k in _BF:
        v = b.get(k, "")
        if k in ("ship_same", "sign"):
            v = "1" if v in (True, "1", None) or (k == "ship_same" and v == "") else "0"
        v = _clean(v)
        if addr_max and k in ("buyer_addr", "ship_addr"):
            v = v[:addr_max]
        vals.append(v)
    ls = b.get("lines") or []
    if ls:   # lines bhi wala bill: lines bhi (description chhoti)
        vals.append("\x1e".join("\x1d".join(_clean(x.get(k, ""))[:70 if k == "descr" else 40] for k in ("lr_no", "descr", "qty", "amount", "rate", "runit", "oth")) for x in ls))
    raw = ("\x1f".join([_clean(d.get("lr_no", ""))] + vals)).encode("utf-8")
    co = zlib.compressobj(9, zlib.DEFLATED, -15)
    comp = co.compress(raw) + co.flush()
    sig = hmac.new(_qr_secret() + b"/bill", comp, hashlib.sha256).digest()[:6]
    return base64.urlsafe_b64encode(sig + comp).decode().rstrip("=")

def bill_from_token(tok):
    raw = base64.urlsafe_b64decode(tok + "=" * (-len(tok) % 4))
    sig, comp = raw[:6], raw[6:]
    if not hmac.compare_digest(sig, hmac.new(_qr_secret() + b"/bill", comp, hashlib.sha256).digest()[:6]):
        raise ValueError("signature galat")
    p = zlib.decompressobj(-15).decompress(comp, 20000).decode("utf-8").split("\x1f")
    d = {"lr_no": p[0]}
    b = {k: (p[i + 1] if i + 1 < len(p) else "") for i, k in enumerate(_BF)}
    b["ship_same"] = b["ship_same"] != "0"; b["sign"] = b["sign"] != "0"
    if len(p) > len(_BF) + 1 and p[len(_BF) + 1]:
        b["lines"] = [dict(zip(("lr_no", "descr", "qty", "amount", "rate", "runit", "oth"), x.split("\x1d"))) for x in p[len(_BF) + 1].split("\x1e")]
    return d, b

def bill_qr_payload(d, b):
    """APP_URL ho to bill kholne ka link, warna bill ki details ka text."""
    base = str(cfg("APP_URL")).strip().rstrip("/")
    if len(b.get("lrs") or []) > 12:   # bahut LR: chhota QR, isliye link ki jagah chhota text
        base = ""
    if base:
        if not base.startswith("http"):
            base = "https://" + base
        url = base + "/?bill=" + bill_token(d, b)
        if len(url) > 420:   # QR chhota aur aasaani se scan hone layak rahe
            url = base + "/?bill=" + bill_token(d, b, addr_max=60)
        if len(url) > 560:   # bahut saari LR: link ki jagah details ka text (QR saaf scan ho)
            base = ""
        if base:
            return url
    rate, igst, taxable, tax, grand = tax_calc(b)
    rows = [("Invoice", b.get("inv_no")), ("Date", fmt_d(b.get("inv_date"))), ("Party", b.get("buyer")),
            ("GSTIN", b.get("buyer_gstin")),
            ("LR", (lambda l: ", ".join(l) if len(l) <= 5 else f"{l[0]} ... {l[-1]} ({len(l)} LR)")([x for x in (lr_show(x) for x in (b.get("lrs") or [d.get("lr_no", "")])) if x])),
            ("Truck", b.get("vehicle") if len(b.get("lrs") or []) <= 5 else ""),
            ("Amount", "Rs " + inr(grand)), ("From", cfg("COMPANY_NAME"))]
    return "\n".join(f"{k}: {v}" for k, v in rows if v)

def _draw_qr(c, text, x, ytop, size, H):
    mat = qr_matrix(text); n = len(mat); cq = size / n
    c.setFillColorRGB(1, 1, 1); c.rect(x - 2, H - ytop - size - 2, size + 4, size + 4, stroke=0, fill=1)   # safed patti taaki scan ho
    c.setFillColorRGB(0, 0, 0)
    for r_, row_ in enumerate(mat):
        for k_, v_ in enumerate(row_):
            if v_:
                c.rect(x + k_ * cq, H - (ytop + (r_ + 1) * cq), cq + 0.1, cq + 0.1, stroke=0, fill=1)

def bill_pdf_name(d, b):
    s = re.sub(r"[^A-Za-z0-9 ._-]+", " ", f"Bill {b.get('inv_no', '')} {b.get('buyer', '')}" + (f" LR {d.get('lr_no', '')}" if lr_show(d.get("lr_no")) else ""))
    return re.sub(r"\s+", "_", s.strip())[:120] + ".pdf"

def save_bill_print_cb(d, b):
    if save_bill(d, b):
        st.session_state["do_print_bill"] = True

def save_bill(d, b, auto=False):
    """Bill ko usi LR ke saath save karta hai, aur party ke details yaad rakhta hai."""
    ss = st.session_state
    if not str(b.get("inv_no", "")).strip():
        ss["bmsg"] = ("error", "Invoice No zaroori hai."); return False
    if not str(b.get("buyer", "")).strip():
        ss["bmsg"] = ("error", "Buyer (Bill to) ka naam zaroori hai."); return False
    used = bill_numbers(skip_lr=d["lr_no"])
    if _norm_no(b["inv_no"]) in used:
        ss["bmsg"] = ("error", f"Invoice No {b['inv_no']} pehle se LR {used[_norm_no(b['inv_no'])]} ke bill mein hai. Bill save nahi hua.")
        return False
    try:
        lrs = [x for x in (b.get("lrs") or [d["lr_no"]]) if x]
        prev = ((lr_get(d["lr_no"]) or {}).get("bill") or {}).get("lrs") or []
        for o in lrs[1:]:   # pakka karo ki ye LR kisi aur bill mein na ho
            od = lr_get(o) or {}
            bi = od.get("billed_in") or {}
            if od.get("bill") or (bi and _norm_no(bi.get("lr")) != _norm_no(d["lr_no"])):
                ss["bmsg"] = ("error", f"LR {o} pehle se doosre bill ({(od.get('bill') or bi).get('inv_no')}) mein hai. Bill save nahi hua.")
                return False
        nd = dict(d); nd["bill"] = b; nd["billed_in"] = None
        lr_save(nd)
        for o in lrs[1:]:
            od = lr_get(o)
            if od:
                od = dict(od); od["billed_in"] = {"inv_no": b["inv_no"], "lr": d["lr_no"]}; lr_save(od)
        for o in prev:   # bill se hatai gayi LR ka link hatao
            if o not in lrs and _norm_no(o) != _norm_no(d["lr_no"]):
                od = lr_get(o)
                if od and od.get("billed_in"):
                    od = dict(od); od["billed_in"] = None; lr_save(od)
        bill_party_save(b["buyer"], b.get("buyer_addr", ""), b.get("buyer_gstin", ""), b.get("buyer_state", ""), b.get("tax", "FCM18"))
        if not b.get("ship_same", True):
            old = bill_parties().get(_pkey(b.get("shipto", "")), {})
            bill_party_save(b.get("shipto", ""), b.get("ship_addr", ""), b.get("ship_gstin", ""), b.get("ship_state", ""), old.get("tax", "FCM18"))
        ss["bmsg"] = ("success", f"Bill {b['inv_no']} " + ("(bina LR)" if is_nolr(d) else f"(LR {', '.join(lrs)})") + " save ho gaya.")
        if is_nolr(d):
            ss["_nolr_next"] = d["lr_no"]; ss.pop("b_nolr_new", None)   # agli baar yahi bill chuna rahe
        return True
    except Exception as e:
        ss["bmsg"] = ("error", f"Bill save nahi hua: {e}")
        return False

def open_bill_cb(lr_no):
    bi = (lr_get(lr_no) or {}).get("billed_in") or {}
    if bi.get("lr"):
        lr_no = bi["lr"]   # ye LR kisi aur LR ke bill mein hai - wahi bill kholo
    st.session_state["bill_lr"] = lr_no
    st.session_state["b_for"] = None
    st.session_state["page"] = "🧾 Bill"

def bill_from_form_cb(d):
    """Naya LR page se: LR save karke uska bill kholo."""
    ss = st.session_state
    if not (_norm_no(d.get("lr_no")) in lr_numbers() and _norm_no(ss.get("edit_lr")) == _norm_no(d.get("lr_no"))):
        if not save_current(d):
            return
    open_bill_cb(d["lr_no"])

def _fill_party(prefix):
    """Party ka naam badla to uske yaad rakhe hue address/GSTIN/tax bhar do."""
    ss = st.session_state
    nm = _pkey(ss.get(f"b_{prefix}", ""))
    p = bill_parties().get(nm)
    if p:
        if p.get("name"):
            ss[f"b_{prefix}" if prefix == "buyer" else "b_shipto"] = p["name"]   # Parties list wala sahi naam
        ss[f"b_{prefix}_addr"] = p.get("addr", ""); ss[f"b_{prefix}_gstin"] = p.get("gstin", "")
        if p.get("state") in GST_STATES:
            ss[f"b_{prefix}_state"] = p["state"]
        if prefix == "buyer" and p.get("tax"):
            ss["b_tax"] = tax_mode(p["tax"])

def _lr_gst_into(prefix, gstin):
    """LR mein bhara GSTIN bill mein lagao (state bhi usi se)."""
    g = str(gstin or "").strip().upper()
    if g:
        ss = st.session_state
        ss[f"b_{prefix}_gstin"] = g
        code = state_of(g)[0]
        if code in GST_STATES:
            ss[f"b_{prefix}_state"] = code

def _bill_to_cb(d):
    ss = st.session_state
    ch = ss.get("b_bill_to")
    if ch == "Consignor":
        ss["b_buyer"] = d.get("consignor", "")
    elif ch == "Consignee":
        ss["b_buyer"] = d.get("consignee", "")
    if ch not in ("Consignor", "Consignee"):   # teesri party: naam khud likhein (ya saved party chunein)
        for k_ in ("b_buyer", "b_buyer_addr", "b_buyer_gstin"):
            ss[k_] = ""
        ss["b_tp_pick"] = None
    _fill_party("buyer")
    if ch in ("Consignor", "Consignee"):
        _lr_gst_into("buyer", d.get(ch.lower() + "_gst"))

def _set_line_state(x):
    ss = st.session_state; k = str(x.get("lr_no", ""))
    ss[f"bl_d_{k}"] = str(x.get("descr", "") or ""); ss[f"bl_q_{k}"] = str(x.get("qty", "") or "")
    ss[f"bl_a_{k}"] = str(x.get("amount", "") or "")
    ss[f"bl_r_{k}"] = str(x.get("rate", "") or ""); ss[f"bl_o_{k}"] = str(x.get("oth", "") or "")
    u = str(x.get("runit") or "").upper()
    if u not in RATE_UNITS:
        m = re.search(r"(MT|KG)\b", str(x.get("qty", "")).upper())
        u = m.group(1) if m else "FIXED"
    ss[f"bl_u_{k}"] = u

def _rate_cb(k):
    """Rate / unit / quantity badla to Amount apne aap: Quantity x Rate."""
    ss = st.session_state
    a = rate_amount(ss.get(f"bl_q_{k}"), ss.get(f"bl_r_{k}"), ss.get(f"bl_u_{k}"))
    if a is not None:
        ss[f"bl_a_{k}"] = f"{a:.2f}".rstrip("0").rstrip(".")

def _more_cb(d, byno):
    """Bill mein LR jodi/hatayi: nayi LR ki line bharo, dispatch details sab LR se."""
    ss = st.session_state
    lrs = [d["lr_no"]] + [x for x in ss.get("b_more", []) if x in byno]
    for k in lrs:
        if f"bl_d_{k}" not in ss:
            _set_line_state(lr_line(byno[k]))
    inf = bill_lr_info([byno[k] for k in lrs])
    if str(ss.get("b_remarks", "")).strip() not in ("", str(ss.get("b_rem_auto", "")).strip()):
        inf.pop("remarks")   # haath se likha remark mat mitao
    else:
        ss["b_rem_auto"] = inf["remarks"]
    for k, v in inf.items():
        ss["b_" + k] = v

def _load_bill_state(d):
    ss = st.session_state
    for k_ in [k_ for k_ in list(ss.keys()) if str(k_).startswith(("bl_d_", "bl_q_", "bl_a_", "bl_r_", "bl_u_", "bl_o_", "bl_show_"))]:
        del ss[k_]   # pichhle bill ki lines saaf
    b = dict(bill_defaults(d)); b.update(d.get("bill") or {})
    comp = state_of(cfg("GSTIN"), "19")[0] or "19"
    for k in ("inv_no", "bill_to", "buyer", "shipto", "dn", "dn_date", "disp_doc", "through", "dest", "vehicle",
              "order", "order_date", "terms", "vessel", "receipt", "loading", "discharge", "lading", "descr", "hsn", "qty", "amount", "remarks"):
        ss["b_" + k] = str(b.get(k, "") or "")
    try:
        ss["b_inv_date"] = dt.date.fromisoformat(str(b.get("inv_date")))
    except ValueError:
        ss["b_inv_date"] = dt.date.today()
    byno_ = {str(x["lr_no"]): x for x in lr_all()} if len(b.get("lrs") or []) > 1 else {}
    ss["b_rem_auto"] = bill_lr_info([byno_[x] for x in b["lrs"] if x in byno_] if byno_ else [d])["remarks"]
    ss["b_ship_same"] = bool(b.get("ship_same", True)); ss["b_sign"] = bool(b.get("sign", True))
    if ss["b_bill_to"] not in ("Consignor", "Consignee", "Doosri party"):
        ss["b_bill_to"] = "Consignee"
    for pre in ("buyer", "ship"):
        src = "buyer" if pre == "buyer" else "ship"
        ss[f"b_{pre}_addr"] = str(b.get(f"{src}_addr", "") or "")
        ss[f"b_{pre}_gstin"] = str(b.get(f"{src}_gstin", "") or "")
        ss[f"b_{pre}_state"] = b.get(f"{src}_state") if b.get(f"{src}_state") in GST_STATES else comp
    ss["b_tax"] = tax_mode(b.get("tax"))
    ls = bill_lines(d, b)
    ss["b_more"] = [str(x.get("lr_no")) for x in ls[1:] if x.get("lr_no")]
    for x in ls:
        _set_line_state(x)
    if not d.get("bill"):   # naya bill: party master se details, GSTIN LR se
        _fill_party("buyer")
        if ss["b_bill_to"] in ("Consignor", "Consignee"):
            _lr_gst_into("buyer", d.get(ss["b_bill_to"].lower() + "_gst"))
        p = bill_parties().get(_pkey(ss["b_shipto"]))
        if p:
            ss["b_ship_addr"] = p.get("addr", ""); ss["b_ship_gstin"] = p.get("gstin", "")
            if p.get("state") in GST_STATES:
                ss["b_ship_state"] = p["state"]
        _lr_gst_into("ship", d.get("consignee_gst"))
    ss["b_for"] = d["lr_no"]

def _gst_state_cb(prefix):
    ss = st.session_state
    g = str(ss.get(f"b_{prefix}_gstin", "")).strip().upper()
    ss[f"b_{prefix}_gstin"] = g
    code = state_of(g)[0]
    if code in GST_STATES:
        ss[f"b_{prefix}_state"] = code

def _tp_pick_cb():
    """Teesri party: saved party chuni to naam/address/GSTIN bhar do."""
    ss = st.session_state
    if ss.get("b_tp_pick"):
        ss["b_buyer"] = ss["b_tp_pick"]; _fill_party("buyer")

def _pn_list():
    try:
        return sorted({(p.get("name") or "").strip() for p in bill_parties().values() if (p.get("name") or "").strip()}, key=str.upper)
    except Exception:
        return []

B_MODE_LR, B_MODE_NOLR = "🚚 LR se bill", "📝 Bina LR ka bill (sirf Invoice)"

def _nolr_new_cb():
    st.session_state["b_nolr_new"] = NOLR_PRE + dt.datetime.now().strftime("%Y%m%d%H%M%S%f")
    st.session_state["b_nolr_pick"] = "__new__"; st.session_state["b_for"] = None

def bill_page():
    ss = st.session_state
    try:
        rows_all = lr_all(True)
    except Exception as e:
        st.error(f"Saved LR nahi mil paye: {e}"); return
    nl = {r["lr_no"]: r for r in rows_all if is_nolr(r)}
    if ss.get("bill_lr") in nl:   # Saved Bills se bina LR wala bill khola
        ss["b_mode"] = B_MODE_NOLR; ss["b_nolr_pick"] = ss["bill_lr"]; ss["bill_lr"] = None; ss["b_for"] = None
    st.radio("Bill kaise banayein?", [B_MODE_LR, B_MODE_NOLR], key="b_mode", horizontal=True,
             help="Kuch party ko LR nahi chahiye, sirf invoice - unke liye 'Bina LR ka bill' chunein.")
    if ss.get("b_mode") == B_MODE_NOLR:
        return _nolr_bill_page(nl)
    rows = [r for r in rows_all if not is_nolr(r)]
    if not rows:
        st.info("Pehle LR save karein, phir uska bill yahan banega. Bina LR ka bill banana ho to upar '📝 Bina LR ka bill' chunein."); return
    nos = [r["lr_no"] for r in rows]
    want = ss.get("bill_lr")
    if want in nos:
        ss["b_pick"] = want; ss["bill_lr"] = None
    if ss.get("b_pick") not in nos:
        ss["b_pick"] = nos[0]
    byno = {r["lr_no"]: r for r in rows}
    st.selectbox("Kis LR ka bill?", nos, key="b_pick",
                 format_func=lambda n: f"{n} | {byno[n]['consignor']} → {byno[n]['consignee']} | Rs {byno[n]['freight']}"
                                       + ("  ✅ Bill: " + str(byno[n]['bill'].get('inv_no')) if byno[n].get('bill') else "")
                                       + ("  🔗 Bill: " + str(byno[n]['billed_in'].get('inv_no')) if byno[n].get('billed_in') else ""))
    d = byno[ss["b_pick"]]
    bi = d.get("billed_in") or {}
    if bi.get("lr") in byno:
        st.info(f"LR {d['lr_no']} pehle se bill {bi.get('inv_no')} mein hai (LR {bi['lr']} ke saath).")
        st.button(f"🧾 Bill {bi.get('inv_no')} kholein", type="primary", on_click=open_bill_cb, args=(bi["lr"],))
        return
    _bill_body(d, rows, byno)

def _nolr_bill_page(nl):
    """Bina LR ka bill: party aur lines khud bharein."""
    ss = st.session_state
    opts = ["__new__"] + sorted(nl, key=lambda k: str((nl[k].get("bill") or {}).get("inv_date", "")), reverse=True)
    if ss.get("_nolr_next") in opts:   # abhi save hua bill hi chuna rahe
        ss["b_nolr_pick"] = ss.pop("_nolr_next")
    if ss.get("b_nolr_pick") not in opts:
        ss["b_nolr_pick"] = "__new__"
    if ss["b_nolr_pick"] == "__new__" and not ss.get("b_nolr_new"):
        ss["b_nolr_new"] = NOLR_PRE + dt.datetime.now().strftime("%Y%m%d%H%M%S%f")
    def _lab(k):
        if k == "__new__":
            return "➕ Naya bill (bina LR)"
        b_ = nl[k].get("bill") or {}
        return f"{b_.get('inv_no', '')} | {b_.get('buyer', '')} | {b_.get('inv_date', '')}"
    c1, c2 = st.columns([3, 1])
    c1.selectbox("Kaunsa bill?", opts, key="b_nolr_pick", format_func=_lab)
    c2.button("➕ Naya", use_container_width=True, on_click=_nolr_new_cb, key="b_nolr_newbtn")
    k = ss["b_nolr_pick"]
    if k == "__new__":
        d = {kk: "" for kk in KEYS}
        d.update({"lr_no": ss["b_nolr_new"], "no_lr": True, "items": [], "date": str(dt.date.today()), "sign": True})
    else:
        d = nl[k]
    _bill_body(d, [], {d["lr_no"]: d})

def _bill_body(d, rows, byno):
    ss = st.session_state
    nolr = is_nolr(d)
    if ss.get("b_for") != d["lr_no"] or "b_inv_no" not in ss:   # doosre page se laute to bhi bill dobara bharo
        _load_bill_state(d)
    if d.get("bill"):
        st.caption(f"Is LR ka bill {d['bill'].get('inv_no')} pehle se bana hai - badlaav karke dobara save/download kar sakte hain.")
    # kai LR ka ek bill: wahi LR jinka apna bill nahi hai aur jo kisi aur bill mein nahi judi
    def _free(r):
        if r["lr_no"] == d["lr_no"] or r.get("bill"):
            return False
        bi_ = r.get("billed_in") or {}
        return not bi_ or _norm_no(bi_.get("lr")) == _norm_no(d["lr_no"])
    free = [] if nolr else [r["lr_no"] for r in rows if _free(r)]
    ss["b_more"] = [x for x in ss.get("b_more", []) if x in free]
    st.multiselect("➕ Is bill mein aur LR jodein (ek se zyada LR ka ek bill)", free, key="b_more", on_change=_more_cb, args=(d, byno),
                   format_func=lambda n: f"{n} | {fmt_d(byno[n]['date'])} | {byno[n]['consignor']} → {byno[n]['consignee']} | Rs {byno[n]['freight']}")
    lrs = [d["lr_no"]] + list(ss.get("b_more", []))
    for k in lrs:
        if f"bl_d_{k}" not in ss:
            _set_line_state(lr_line(byno[k]))

    c1, c2 = st.columns(2)
    c1.text_input("Invoice No.", key="b_inv_no")
    c2.date_input("Bill Date", key="b_inv_date", format="DD-MM-YYYY", on_change=_bill_date_cb, args=(d,))
    used = bill_numbers(skip_lr=d["lr_no"], rows=rows)
    if _norm_no(ss["b_inv_no"]) in used:
        st.warning(f"⚠️ Invoice No {ss['b_inv_no']} pehle se LR {used[_norm_no(ss['b_inv_no'])]} ke bill mein hai! Doosra number daalein.")

    st.markdown("**Buyer (Bill to)**")
    if nolr:
        ss["b_bill_to"] = 'Doosri party'
    else:
        st.radio("Bill kiske naam?", ["Consignee", "Consignor", "Doosri party"], key="b_bill_to", format_func=lambda o: "Teesri party (naam likhein)" if o in ("Doosri party", "Third Party") else o, horizontal=True,
                 on_change=_bill_to_cb, args=(d,))
    if st.session_state.get("b_bill_to") in ("Doosri party", "Third Party") and _pn_list():
        st.selectbox("📋 Saved party chunein (ya neeche naya naam likhein)", _pn_list(), index=None, key="b_tp_pick",
                     placeholder="Naam type karke dhoondhein", on_change=_tp_pick_cb)
    st.text_input("Party ka naam", key="b_buyer", on_change=_fill_party, args=("buyer",))
    st.text_area("Address", key="b_buyer_addr", height=80, placeholder="Address (har line alag)")
    g1, g2 = st.columns(2)
    g1.text_input("GSTIN", key="b_buyer_gstin", on_change=_gst_state_cb, args=("buyer",))
    g2.selectbox("State", list(GST_STATES), key="b_buyer_state", format_func=lambda k: f"{GST_STATES[k]} ({k})")

    st.checkbox("Consignee (Ship to) bhi yahi party hai", key="b_ship_same")
    if not ss["b_ship_same"]:
        st.markdown("**Consignee (Ship to)**")
        st.text_input("Ship to - naam", key="b_shipto", on_change=_fill_party, args=("ship",))
        st.text_area("Ship to - address", key="b_ship_addr", height=80)
        s1, s2 = st.columns(2)
        s1.text_input("Ship to - GSTIN", key="b_ship_gstin", on_change=_gst_state_cb, args=("ship",))
        s2.selectbox("Ship to - State", list(GST_STATES), key="b_ship_state", format_func=lambda k: f"{GST_STATES[k]} ({k})")

    st.markdown(f"**Bill ki lines** ({len(lrs)} LR)")
    for i, k in enumerate(lrs):
        if f"bl_u_{k}" not in ss:
            ss[f"bl_u_{k}"] = "FIXED"
        l0, l2, l4, l5, l3, l6 = st.columns([0.9, 1.2, 1, 1.4, 1.2, 1.1])
        l0.text_input("LR No." if not nolr else "Line", value=k if not nolr else str(i + 1), disabled=True, key=f"bl_show_{k}")
        l2.text_input("Quantity", key=f"bl_q_{k}", on_change=_rate_cb, args=(k,))
        l4.text_input("Rate Rs.", key=f"bl_r_{k}", on_change=_rate_cb, args=(k,), placeholder="jaise 80",
                      help="Rate daalte hi Amount apne aap ban jaata hai (Quantity x Rate). Amount haath se bhi badal sakte hain.")
        l5.selectbox("Rate kis par", list(RATE_UNITS), key=f"bl_u_{k}", format_func=RATE_UNITS.get, on_change=_rate_cb, args=(k,))
        l3.text_input("Amount Rs.", key=f"bl_a_{k}")
        l6.text_input("Other Charges", key=f"bl_o_{k}", help="LR ki Hamali, Risk, Statistical, DD, Collection ka jod")
        st.text_input(f"Maal (LR {k})", key=f"bl_d_{k}")
    st.caption("Ek jaisa maal aur ek jaisa rate ho to PDF mein saari LR ek hi line ban jaati hain, jaise: CEMENT 960 BAG @80")
    st.text_input("HSN/SAC", key="b_hsn")
    st.text_area("Remarks (truck, bag aur date apne aap bharte hain)", key="b_remarks", height=72)
    st.radio("GST", list(TAX_OPTS), key="b_tax", format_func=lambda k: TAX_OPTS[k], horizontal=True,
             help="GST 18%: total mein judta hai - doosre state ki party par IGST, West Bengal ki party par CGST+SGST. RCM: sirf note chhapta hai. Non GST: tax nahi.")

    with st.expander("Dispatch details (LR se apne aap bhare hain)"):
        e1, e2 = st.columns(2)
        e1.text_input("Delivery Note (truck number)", key="b_dn"); e2.text_input("Delivery Note Date", key="b_dn_date")
        e1.text_input("Mode/Terms of Payment", key="b_terms"); e2.text_input("Destination", key="b_dest")
        e1.text_input("Dispatch Doc No. (LR number)", key="b_disp_doc"); e2.text_input("Dispatched through", key="b_through")
        e1.text_input("Buyer's Order No.", key="b_order"); e2.text_input("Buyer's Order - Dated", key="b_order_date")
        e1.text_input("Vessel/Flight No.", key="b_vessel"); e2.text_input("Place of receipt by shipper", key="b_receipt")
        e1.text_input("City/Port of Loading", key="b_loading"); e2.text_input("City/Port of Discharge", key="b_discharge")
        st.text_input("Terms of Delivery", key="b_lading")
    st.checkbox("✍️ Digital signature lagayein", key="b_sign")

    b = {k: ss["b_" + k] for k in ("inv_no", "bill_to", "buyer", "buyer_addr", "buyer_gstin", "buyer_state", "ship_same",
                                    "shipto", "ship_addr", "ship_gstin", "ship_state", "dn", "dn_date", "disp_doc", "through", "dest",
                                    "vehicle", "order", "order_date", "terms", "vessel", "receipt", "loading", "discharge", "lading", "hsn", "tax", "sign", "remarks")}
    b["lines"] = [{"lr_no": k, "descr": re.sub(r"\s*\n\s*", " ", str(ss.get(f"bl_d_{k}", ""))).strip(), "qty": str(ss.get(f"bl_q_{k}", "")).strip(),
                   "rate": str(ss.get(f"bl_r_{k}", "")).strip(), "runit": ss.get(f"bl_u_{k}", "FIXED"),
                   "amount": str(ss.get(f"bl_a_{k}", "")).strip(), "oth": str(ss.get(f"bl_o_{k}", "")).strip()} for k in lrs]
    b["rate"], b["runit"] = b["lines"][0]["rate"], b["lines"][0]["runit"]
    b["lrs"] = lrs
    b["descr"] = b["lines"][0]["descr"]
    b["qty"] = b["lines"][0]["qty"] if len(lrs) == 1 else qty_total(b["lines"])
    tot_ = round(sum(num(x["amount"]) + num(x["oth"]) for x in b["lines"]), 2)
    b["amount"] = f"{tot_:.2f}" if tot_ else ""
    b["inv_no"] = str(b["inv_no"]).strip()
    b["inv_date"] = str(ss["b_inv_date"])
    rate, igst, taxable, tax, grand = tax_calc(b)
    msg = f"**Taxable: Rs {inr(taxable)}**"
    if b["tax"] != "NONE":
        msg += f"  |  {'IGST' if igst else 'CGST+SGST'} {rate:g}%: Rs {inr(tax)}" + ("  (RCM - total mein nahi juda)" if b["tax"].startswith("RCM") else "")
    st.write(msg + f"  |  **Bill Total: Rs {inr(grand)}**")

    pdf = make_bill_pdf(d, b)
    k1, k2 = st.columns(2)
    k1.button("💾 Save + 🧾 Bill PDF", use_container_width=True, type="primary", key='dfr2083', on_click=_defer_cb, args=('dfr2083',))
    _run_defer('dfr2083', save_bill, (d, b, True), dl=(pdf, bill_pdf_name(d, b)))
    k2.button("💾 Save + 🖨️ Print", use_container_width=True, key='dfr2085', on_click=_defer_cb, args=('dfr2085',))
    _run_defer('dfr2085', save_bill_print_cb, (d, b))
    if ss.pop("do_print_bill", False):
        st.caption("Bill save ho gaya. Print window na khule (mobile par) to ye button dabayein:")
        print_button(pdf, "🖨️ Bill Print karein", "pbill", auto=True)
    if "bmsg" in ss:
        kind, txt = ss.pop("bmsg")
        getattr(st, kind)(txt)
    with st.expander("👁️ Bill ka preview"):
        try:
            st.image(pdf_to_png(pdf), use_container_width=True)
        except Exception as e:
            st.caption(f"Preview nahi bana: {e}")



# ---------- PARTIES: naam, GSTIN, address ek baar - LR aur Bill dono mein apne aap ----------
def _pt_load_cb():
    ss = st.session_state
    k = ss.get("pt_pick")
    p = bill_parties().get(k) if k and k != "__new__" else None
    ss["pt_name"] = (p or {}).get("name", ""); ss["pt_gstin"] = (p or {}).get("gstin", "")
    ss["pt_addr"] = (p or {}).get("addr", ""); ss["pt_tax"] = tax_mode((p or {}).get("tax"))

def _pt_save_cb():
    ss = st.session_state
    nm = str(ss.get("pt_name", "")).strip()
    g = re.sub(r"\s+", "", str(ss.get("pt_gstin", ""))).upper()
    if not nm:
        ss["ptmsg"] = ("error", "Party ka naam zaroori hai."); return
    if g and not GSTIN_RE.match(g):
        ss["ptmsg"] = ("error", f"GSTIN {g} sahi nahi lag raha (15 akshar, jaise 11ALIPS5279G1ZW)."); return
    old = ss.get("pt_pick")
    try:
        if old and old not in ("__new__", _pkey(nm)):   # naam badla
            bill_party_delete(old)
        code = state_of(g)[0]
        prev = bill_parties().get(_pkey(nm), {})
        bill_party_save(nm, str(ss.get("pt_addr", "")).strip(), g, code if code in GST_STATES else prev.get("state", ""), ss.get("pt_tax", "FCM18"))
        ss["ptmsg"] = ("success", f"Party '{nm}' save ho gayi. Ab LR aur Bill mein iska GSTIN/address apne aap aayega.")
        ss["pt_pick"] = _pkey(nm)
    except Exception as e:
        ss["ptmsg"] = ("error", f"Save nahi hua: {e}")

def _pt_del_cb():
    ss = st.session_state
    k = ss.get("pt_pick")
    if k and k != "__new__":
        try:
            bill_party_delete(k); ss["ptmsg"] = ("success", "Party hata di.")
            ss["pt_pick"] = "__new__"; _pt_load_cb()
        except Exception as e:
            ss["ptmsg"] = ("error", f"Nahi hati: {e}")

def _pt_edit_cb(k):
    st.session_state["pt_pick"] = k; _pt_load_cb()

def parties_page():
    import pandas as pd
    ss = st.session_state
    st.subheader("🏢 Parties (Consignor / Consignee / Bill wali party)")
    st.caption("Party ka naam, GSTIN aur address yahan ek baar daalein. LR form mein naam likhte hi GSTIN, aur Bill mein address + GSTIN apne aap aa jaayega. "
               "LR ya Bill save karne par bhi party yahan apne aap jud jaati hai.")
    try:
        parties = bill_parties()
    except Exception as e:
        st.error(f"Parties nahi mil payi: {e}"); return
    keys = sorted(parties, key=lambda k: parties[k].get("name", k))
    q = st.text_input("🔍 Party dhoondhein", key="pt_q").strip().lower()
    shown = [k for k in keys if not q or q in (parties[k].get("name", "") + " " + parties[k].get("gstin", "")).lower()]
    if shown:
        pick_table(pd.DataFrame([{"Party": parties[k].get("name", k), "GSTIN": parties[k].get("gstin", ""),
                                    "State": GST_STATES.get(parties[k].get("state", ""), ""),
                                    "Address": str(parties[k].get("addr", "")).replace("\n", ", "),
                                    "Bill GST": TAX_OPTS.get(tax_mode(parties[k].get("tax")), "")} for k in shown]), [{"e": (_pt_edit_cb, (k,)), "d": ("party", k)} for k in shown], "pt_tbl")
        st.caption(CLICK)
    st.write(f"**{len(keys)} party**")
    opts = ["__new__"] + keys
    if ss.get("pt_pick") not in opts:
        ss["pt_pick"] = "__new__"; _pt_load_cb()
    for k_ in ("pt_name", "pt_gstin", "pt_addr"):
        ss.setdefault(k_, "")
    ss.setdefault("pt_tax", "FCM18")
    st.selectbox("Nayi party jodein ya purani badlein", opts, key="pt_pick", on_change=_pt_load_cb,
                 format_func=lambda k: "➕ Nayi party" if k == "__new__" else f"✏️ {parties[k].get('name', k)}")
    with st.form("pt_form"):
        a, b = st.columns(2)
        a.text_input("Party ka naam", key="pt_name")
        b.text_input("GSTIN", key="pt_gstin", placeholder="na ho to khaali")
        st.text_area("Address (bill par chhapega)", key="pt_addr", height=80)
        st.radio("Bill mein GST", list(TAX_OPTS), key="pt_tax", format_func=lambda k: TAX_OPTS[k], horizontal=True)
        st.form_submit_button("💾 Party save karein", type="primary", use_container_width=True, on_click=_pt_save_cb)
    if ss.get("pt_pick") not in (None, "__new__"):
        delete_ui("party", ss["pt_pick"], f"Party {parties[ss['pt_pick']].get('name', '')}", "GSTIN aur address hat jaayega. Purani LR aur bill waise hi rahenge.")
    if "ptmsg" in ss:
        kind, txt = ss.pop("ptmsg"); getattr(st, kind)(txt)

# ---------- LR REGISTER (form se entry + software ki LR -> professional Excel) ----------
REG_KEY = "__LR_REGISTER__"

def reg_manual():
    try:
        return json.loads(kv_get(REG_KEY) or "[]")
    except Exception:
        return []

def reg_manual_save(rows):
    kv_set(REG_KEY, json.dumps(rows, ensure_ascii=False))

def reg_rows(include_saved=True):
    """Register ki saari lines: haath se jodi hui + software mein bani LR (ek LR do baar nahi)."""
    out, seen = [], set()
    if include_saved:
        try:
            for x in lr_all():
                out.append({"date": str(x.get("date", "")), "lr_no": x["lr_no"], "consignor": x.get("consignor", ""),
                            "consignee": x.get("consignee", ""), "frm": x.get("frm", ""), "to": x.get("to", ""),
                            "truck": x.get("truck", ""), "src": "Software"})
                seen.add(_norm_no(x["lr_no"]))
        except Exception:
            pass
    for i, m in enumerate(reg_manual()):
        if _norm_no(m.get("lr_no")) in seen:
            continue
        out.append(dict(m, src="Form", idx=i)); seen.add(_norm_no(m.get("lr_no")))
    def k(r):
        try:
            return (dt.date.fromisoformat(r["date"]), r["lr_no"])
        except ValueError:
            return (dt.date.max, r["lr_no"])
    return sorted(out, key=k)

def _xl_wrap_row(ws, r, cols_widths, base=18):
    """Lambe naam (jaise ek se zyada Consignor) agli line mein aa jaayein: wrap + row ki oonchai badhao."""
    import textwrap
    from openpyxl.styles import Alignment
    lines = 1
    for col, w in cols_widths:
        c = ws.cell(r, col)
        txt = str(c.value or "")
        if not txt:
            continue
        c.alignment = Alignment(horizontal=c.alignment.horizontal, vertical="center", wrap_text=True, indent=c.alignment.indent)
        cpl = max(4, int(w * 1.05) - 2)   # Arial 10 mein lagbhag itne akshar ek line mein
        n = sum(max(1, len(textwrap.wrap(part, cpl))) for part in txt.split("\n"))
        lines = max(lines, n)
    ws.row_dimensions[r].height = max(base, 13.5 * lines + 4)

def reg_xlsx(rows, period=""):
    """LR Register ki professional Excel (company naam, address, GSTIN ke saath)."""
    from openpyxl import Workbook
    from openpyxl.styles import Font, Alignment, PatternFill, Border, Side
    from openpyxl.worksheet.datavalidation import DataValidation
    ORANGE, BLUE, BAND = "E65100", "0D47A1", "F7F9FC"
    thin = Side(style="thin", color="9E9E9E"); box = Border(left=thin, right=thin, top=thin, bottom=thin)
    F = lambda **k: Font(name="Arial", **k)
    wb = Workbook(); ws = wb.active; ws.title = "LR Register"
    HEADS = ["SN", "Date", "LR Number", "Name of Consignor", "Name of Consignee", "From", "To", "Truck Number"]
    KEYS_ = [None, "date", "lr_no", "consignor", "consignee", "frm", "to", "truck"]
    COLS = "ABCDEFGH"; LC = COLS[len(HEADS) - 1]; CENTER = (1, 2, 3, 8)
    for col, w in zip(COLS, (6, 12, 12, 32, 32, 16, 16, 15)):
        ws.column_dimensions[col].width = w
    def band(row, text, size, color, bold=True, fill=None, h=None):
        ws.merge_cells(f"A{row}:{LC}{row}"); c = ws[f"A{row}"]; c.value = text
        c.font = F(size=size, bold=bold, color=color); c.alignment = Alignment(horizontal="center", vertical="center", wrap_text=True)
        if fill:
            for col in COLS:
                ws[f"{col}{row}"].fill = PatternFill("solid", fgColor=fill)
        if h:
            ws.row_dimensions[row].height = h
    band(1, cfg("COMPANY_NAME", "Transport Company").upper(), 18, ORANGE, h=30)
    band(2, cfg("COMPANY_ADDRESS").replace("\n", ", "), 10, "333333", bold=False, h=16)
    info = [x for x in (f"GSTIN: {cfg('GSTIN')}" if cfg("GSTIN") else "", f"Mob: {cfg('MOBILES')}" if cfg("MOBILES") else "", cfg("EMAIL")) if x]
    band(3, "     |     ".join(info), 9.5, "333333", bold=False, h=16)
    band(4, "LR REGISTER" + (f"   ({period})" if period else ""), 13, "FFFFFF", fill=BLUE, h=24)
    ws.row_dimensions[5].height = 6
    HDR, FIRST = 6, 7
    for i, h in enumerate(HEADS):
        c = ws.cell(HDR, i + 1, h)
        c.font = F(size=10.5, bold=True, color="FFFFFF"); c.fill = PatternFill("solid", fgColor=ORANGE)
        c.alignment = Alignment(horizontal="center", vertical="center"); c.border = box
    ws.row_dimensions[HDR].height = 22
    extra = 50   # aage haath se likhne ke liye khaali lines
    LAST = FIRST + len(rows) + extra - 1
    for n in range(len(rows) + extra):
        r = FIRST + n
        if n < len(rows):
            x = rows[n]
            ws.cell(r, 1, n + 1)
            try:
                ws.cell(r, 2, dt.date.fromisoformat(str(x.get("date"))))
            except ValueError:
                ws.cell(r, 2, str(x.get("date") or ""))
            for col in range(3, len(HEADS) + 1):
                ws.cell(r, col, str(x.get(KEYS_[col - 1]) or ""))
        else:
            ws.cell(r, 1, f'=IF(C{r}="","",MAX($A${FIRST}:A{r - 1})+1)')
        for col in range(1, len(HEADS) + 1):
            c = ws.cell(r, col); c.border = box; c.font = F(size=10)
            c.alignment = Alignment(horizontal="center" if col in CENTER else "left", vertical="center", indent=0 if col in CENTER else 1)
            if n % 2:
                c.fill = PatternFill("solid", fgColor=BAND)
            if col >= 3:
                c.number_format = "@"
        ws.cell(r, 2).number_format = "dd-mm-yyyy"
        ws.row_dimensions[r].height = 18
        if n < len(rows):
            _xl_wrap_row(ws, r, [(4, 32), (5, 32), (6, 16), (7, 16), (8, 15)])
    dv = DataValidation(type="date", operator="greaterThan", formula1="DATE(2000,1,1)", allow_blank=True, showErrorMessage=True,
                        errorTitle="Date galat hai", error="Date dd-mm-yyyy mein likhein, jaise 10-12-2026")
    ws.add_data_validation(dv); dv.add(f"B{FIRST}:B{LAST}")
    ws.freeze_panes = f"A{FIRST}"; ws.auto_filter.ref = f"A{HDR}:{LC}{LAST}"
    ws.print_title_rows = f"{HDR}:{HDR}"; ws.print_area = f"A1:{LC}{LAST}"
    ws.page_setup.orientation = "landscape"; ws.page_setup.paperSize = ws.PAPERSIZE_A4
    ws.page_setup.fitToWidth = 1; ws.page_setup.fitToHeight = 0; ws.sheet_properties.pageSetUpPr.fitToPage = True
    ws.print_options.horizontalCentered = True
    ws.page_margins.left = ws.page_margins.right = 0.4; ws.page_margins.top = 0.5; ws.page_margins.bottom = 0.6
    ws.oddFooter.center.text = "Page &P of &N"; ws.oddFooter.right.text = cfg("COMPANY_NAME"); ws.oddFooter.right.size = 8
    ws.sheet_view.showGridLines = False
    buf = io.BytesIO(); wb.save(buf)
    return buf.getvalue()

def _reg_add_cb():
    ss = st.session_state
    no = str(ss.get("rg_lr", "")).strip()
    if not no:
        ss["rgmsg"] = ("error", "LR Number zaroori hai."); return
    if not (str(ss.get("rg_cnor", "")).strip() or str(ss.get("rg_cnee", "")).strip()):
        ss["rgmsg"] = ("error", "Consignor ya Consignee ka naam daalein."); return
    ed = ss.get("rg_edit")
    if any(_norm_no(r["lr_no"]) == _norm_no(no) and not (ed is not None and r.get("idx") == ed) for r in reg_rows(True)):
        ss["rgmsg"] = ("error", f"LR {no} pehle se register mein hai. Dobara nahi joda."); return
    rows = reg_manual()
    new = ({"date": str(ss["rg_date"]), "lr_no": no, "consignor": str(ss.get("rg_cnor", "")).strip(),
                 "consignee": str(ss.get("rg_cnee", "")).strip(), "frm": str(ss.get("rg_frm", "")).strip(),
                 "to": str(ss.get("rg_place_to", "")).strip(), "truck": str(ss.get("rg_truck", "")).strip().upper()})
    if ed is not None and ed < len(rows):
        rows[ed] = new
    else:
        rows.append(new)
    try:
        reg_manual_save(rows)
        ss["rgmsg"] = ("success", f"LR {no} " + ("badal di gayi." if ed is not None else "register mein jud gayi."))
        ss["rg_edit"] = None
        for k in ("rg_lr", "rg_cnor", "rg_cnee", "rg_frm", "rg_place_to", "rg_truck"):
            ss[k] = ""
    except Exception as e:
        ss["rgmsg"] = ("error", f"Save nahi hua: {e}")

def _reg_edit_cb(r):
    ss = st.session_state; ss["rg_edit"] = r["idx"]
    try:
        ss["rg_date"] = dt.date.fromisoformat(r["date"])
    except ValueError:
        pass
    for k, f in (("rg_lr", "lr_no"), ("rg_cnor", "consignor"), ("rg_cnee", "consignee"), ("rg_frm", "frm"), ("rg_place_to", "to"), ("rg_truck", "truck")):
        ss[k] = str(r.get(f, "") or "")

def _reg_del_cb(idx):
    st.session_state["rg_edit"] = None
    rows = reg_manual()
    if 0 <= idx < len(rows):
        gone = rows.pop(idx)
        reg_manual_save(rows)
        st.session_state["rgmsg"] = ("success", f"LR {gone.get('lr_no')} register se hata di.")

def register_page():
    ss = st.session_state
    st.subheader("📒 LR Register")
    st.caption("Software mein bani LR apne aap register mein aati hain. Bahar (haath se) bani LR neeche form se jodein.")
    ss.setdefault("rg_date", dt.date.today())
    with st.form("rg_form"):
        a, b = st.columns(2)
        a.date_input("Date", key="rg_date", format="DD-MM-YYYY")
        b.text_input("LR Number", key="rg_lr")
        a.text_input("Name of Consignor", key="rg_cnor")
        b.text_input("Name of Consignee", key="rg_cnee")
        a.text_input("From", key="rg_frm")
        b.text_input("To", key="rg_place_to")
        a.text_input("Truck Number", key="rg_truck")
        st.form_submit_button("💾 Badlav save karein" if ss.get("rg_edit") is not None else "➕ Register mein jodein", type="primary", use_container_width=True, on_click=_reg_add_cb)
    if "rgmsg" in ss:
        kind, txt = ss.pop("rgmsg"); getattr(st, kind)(txt)

    rows_all = reg_rows(st.checkbox("Software mein bani LR bhi register mein dikhayein", value=True, key="rg_inc"))
    dates = []
    for r in rows_all:
        try:
            dates.append(dt.date.fromisoformat(r["date"]))
        except ValueError:
            pass
    f1, f2 = st.columns(2)
    d_from = f1.date_input("Kab se", value=min(dates) if dates else dt.date.today(), format="DD-MM-YYYY", key="rg_from")
    d_to = f2.date_input("Kab tak", value=max(dates + [dt.date.today()]), format="DD-MM-YYYY", key="rg_to")
    def inrange(r):
        try:
            return d_from <= dt.date.fromisoformat(r["date"]) <= d_to
        except ValueError:
            return True
    rows = [r for r in rows_all if inrange(r)]
    st.write(f"**{len(rows)} LR**  ({d_from.strftime('%d-%m-%Y')} se {d_to.strftime('%d-%m-%Y')})")
    if rows:
        import pandas as pd
        lr_by = {_norm_no(x["lr_no"]): x for x in lr_all()}
        pick_table(pd.DataFrame([{"SN": i + 1, "Date": fmt_d(r["date"]), "LR Number": r["lr_no"], "Name of Consignor": r["consignor"],
                                    "Name of Consignee": r["consignee"], "From": r.get("frm", ""), "To": r.get("to", ""),
                                    "Truck Number": r["truck"], "Kahan se": r["src"]}
                                   for i, r in enumerate(rows)]), [{"e": (_reg_edit_cb, (dict(r),)), "d": ("reg", str(r["idx"]))} if r["src"] == "Form" else A_lr(lr_by[_norm_no(r["lr_no"])]) if _norm_no(r["lr_no"]) in lr_by else None for r in rows], "rg_tbl")
        st.caption(CLICK)
    period = f"{d_from.strftime('%d-%m-%Y')} to {d_to.strftime('%d-%m-%Y')}" if rows else ""
    st.download_button("📥 Excel Register download karein", reg_xlsx(rows, period),
                       file_name=f"LR_Register_{d_from.strftime('%d-%m-%Y')}_to_{d_to.strftime('%d-%m-%Y')}.xlsx",
                       mime="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
                       type="primary", use_container_width=True)
    rk_reg_pdf(rows, period)

def _bill_table(df, acts):
    """Saved Bills list: line par click karke bill chunein."""
    st.caption("👇 List mein kisi bhi bill ki line par click karein, neeche uske PDF / Print button aa jayenge. " + CLICK)
    try:
        d, cc, sig = act_cols(df, acts, "sb_table")
        ev = st.dataframe(d, hide_index=True, use_container_width=True, on_select="rerun", column_config=cc,
                          selection_mode="single-row", key=sig)
        return list(ev.selection.rows) if ev is not None else []
    except TypeError:
        st.dataframe(df, hide_index=True, use_container_width=True)
        return []


def _bill_pick_ui(shown, sel):
    """List click ya Bill number se ek bill chunein; kuch na chuna ho to None."""
    _click_wins(sel, "sb_jump", "_sb_last")
    j1, _j2 = st.columns([3, 1])
    jn = j1.text_input("Ya Bill number likhein", key="sb_jump", placeholder="Bill number").strip().upper()
    if jn:
        hit = [i for i, r in enumerate(shown) if str((r.get("bill") or {}).get("inv_no", "")).strip().upper() == jn]
        if not hit:
            j1.caption("Ye Bill number list mein nahi mila.")
            return None
        pick = hit[0]
    elif sel and sel[0] < len(shown):
        pick = sel[0]
    else:
        st.info("Upar list mein bill par click karein (ya Bill number likhein).")
        return None
    r_ = shown[pick]; b_ = r_.get("bill") or {}
    st.markdown(f"**Chuna gaya Bill: {b_.get('inv_no', '')}** | {b_.get('buyer', '')} | LR {r_.get('lr_no', '')}")
    return pick


# ---------- LR / Bill delete ----------
# Ek click mein turant delete. Judi hui cheezein software khud sambhalta hai, aur "Wapas laayein" se sab laut aata hai.
def _lr_op(x):
    return ("lr", dict(x, bill=x.get("bill"), billed_in=x.get("billed_in")))

def _pay_unlink(ops, test, change):
    """Judi hui payment / kharcha entry ka link hatao; paisa hisab mein rehta hai."""
    for e in fin_all():
        if test(e):
            ops.append(("fin", dict(e))); fin_save({**e, **change(e)})

def bill_delete(lr_no, ops):
    """LR ka bill hatao. LR rehte hain; is bill ka payment un LR par hi gina jaata hai."""
    rows = lr_all(); n = _norm_no(lr_no)
    main = next((x for x in rows if _norm_no(x["lr_no"]) == n), None)
    if not main or not main.get("bill"):
        raise RuntimeError("ye bill ab list mein nahi hai")
    inv = str(main["bill"].get("inv_no", ""))
    for x in rows:
        if _norm_no((x.get("billed_in") or {}).get("lr")) == n:
            ops.append(_lr_op(x)); lr_save(dict(x, bill=x.get("bill"), billed_in=None))
    ops.append(_lr_op(main)); lr_save(dict(main, bill=None, billed_in=main.get("billed_in")))
    _pay_unlink(ops, lambda e: e.get("kind") == "pay" and e.get("bill") and _norm_no(e["bill"]) == _norm_no(inv), lambda e: {"bill": ""})
    return inv

def _bill_drop_lr(rows, main, n, ops):
    """Kai LR wale bill se ek LR nikaalo; bill baaki LR ka bana rehta hai."""
    b = json.loads(json.dumps(main["bill"])); lines = bill_lines(main, b)
    keep = [x for x in lines if _norm_no(x.get("lr_no")) != n]
    by = {_norm_no(x["lr_no"]): x for x in rows}
    left = [by[_norm_no(x.get("lr_no"))] for x in keep if _norm_no(x.get("lr_no")) in by]
    if not left:
        return bill_delete(main["lr_no"], ops)
    old = bill_lr_info([by[_norm_no(x.get("lr_no"))] for x in lines if _norm_no(x.get("lr_no")) in by]); new = bill_lr_info(left)
    for k, v in new.items():   # haath se badla hua mat chhedo
        if str(b.get(k) or "") == str(old.get(k) or ""):
            b[k] = v
    b["lines"] = keep; b["lrs"] = [str(x["lr_no"]) for x in left]
    b["rate"], b["runit"], b["descr"] = keep[0].get("rate", ""), keep[0].get("runit", ""), keep[0].get("descr", "")
    b["qty"] = keep[0].get("qty", "") if len(keep) == 1 else qty_total(keep)
    b["amount"] = f"{sum(num(x.get('amount')) + num(x.get('oth')) for x in keep):.2f}"
    head = main if _norm_no(main["lr_no"]) != n else left[0]
    for x in left:
        ops.append(_lr_op(x))
        me = _norm_no(x["lr_no"]) == _norm_no(head["lr_no"])
        lr_save(dict(x, bill=b if me else None, billed_in=None if me else {"inv_no": b.get("inv_no", ""), "lr": head["lr_no"]}))
    return ""

def lr_delete(no, ops):
    """Ek LR hatao. Bill mein ho to bill se bhi nikal jaata hai (akela LR ho to bill bhi hat jaata hai)."""
    rows = lr_all(); n = _norm_no(no)
    d = next((x for x in rows if _norm_no(x["lr_no"]) == n), None)
    if not d:
        raise RuntimeError("ye LR ab list mein nahi hai")
    ops.append(("newlr", _lr_op(d)[1])); more = ""
    main = d if d.get("bill") else next((x for x in rows if x.get("bill") and _norm_no(x["lr_no"]) == _norm_no((d.get("billed_in") or {}).get("lr"))), None)
    if main:
        inv = str(main["bill"].get("inv_no", ""))
        more = f" Uska Bill {inv} bhi delete ho gaya." if _bill_drop_lr(rows, main, n, ops) else f" Bill {inv} ab baaki LR ka hai."
    _pay_unlink(ops, lambda e: n in [_norm_no(x) for x in e.get("lrs") or []], lambda e: {"lrs": [x for x in e["lrs"] if _norm_no(x) != n], **({"bill": ""} if len(e["lrs"]) == 1 else {})})
    _pay_unlink(ops, lambda e: e.get("trip_lr") and _norm_no(e["trip_lr"]) == n, lambda e: {"trip_lr": ""})
    sb = _sb()
    if sb:
        import requests
        from urllib.parse import quote
        h = dict(sb[1]); h["Prefer"] = "return=representation"
        r = requests.delete(sb[0] + "/rest/v1/" + TABLE + "?lr_no=eq." + quote(str(d["lr_no"]), safe=""), headers=h, timeout=20)
        _chk(r)
        if not r.json():
            raise RuntimeError("Supabase ne LR nahi hataya")
    else:
        with db() as c:
            c.execute("delete from lr where lr_no=?", (d["lr_no"],))
    return more

def _clear_lists():
    for g in (lr_numbers, party_names, place_names, truck_names):
        g.clear()

def _undo_ops(ops):
    for kind, v in ops:
        if kind == "newlr" and lr_exists(v["lr_no"]):
            raise RuntimeError(f"LR {v['lr_no']} number se nayi LR ban chuki hai")
    for kind, v in reversed(ops):
        if kind in ("lr", "newlr"):
            lr_save(v)
        elif kind == "fin":
            fin_save(v)
        elif kind == "kv":
            kv_set(*v)
        elif kind == "file":
            open(v[0], "wb").write(v[1])

def _undo_cb():
    ss = st.session_state; u = ss.pop("undo", None)
    if not u:
        return
    try:
        _undo_ops(u["ops"]); ss["delmsg"] = ("success", "Wapas aa gaya.")
    except Exception as e:
        ss["undo"] = u; ss["delmsg"] = ("error", f"Wapas nahi aaya: {e}.")
    _clear_lists(); ss["_tbl_gen"] = ss.get("_tbl_gen", 0) + 1

def _delete_cb(kind, no):
    ss = st.session_state; ops = []
    try:
        if kind == "bill":
            msg = f"Bill {bill_delete(no, ops)} delete ho gaya. Uske LR saved hain."
        elif kind == "fin":
            msg = _fin_entry_delete(no, ops)
        elif kind == "part":
            i_, fld = no.split("|"); e = next((x for x in fin_all() if x["id"] == i_), None)
            if not e:
                raise RuntimeError("ye trip ab list mein nahi hai")
            ops.append(("fin", dict(e))); fin_save({**e, fld: 0}); msg = "Trip se ye rakam delete ho gayi. Trip bani hui hai."
        elif kind == "trip":
            t = json.loads(no); more = ""
            for i_ in t["reg"]:
                _fin_entry_delete(i_, ops)
            for n_ in t["lr"]:
                more += f" LR {n_} bhi delete ho gaya." + lr_delete(n_, ops)
                if _norm_no(ss.get("edit_lr")) == _norm_no(n_):
                    reset_form()
            msg = "Trip delete ho gayi." + more
        elif kind == "party":
            ps = bill_parties(); ops.append(("kv", (PARTY_KEY, json.dumps(ps, ensure_ascii=False))))
            bill_party_delete(no); msg = f"Party {ps.get(no, {}).get('name', no)} delete ho gayi."
            if ss.get("pt_pick") == no:
                ss["pt_pick"] = "__new__"; _pt_load_cb()
        elif kind == "reg":
            ops.append(("kv", (REG_KEY, json.dumps(reg_manual(), ensure_ascii=False))))
            _reg_del_cb(int(no)); ss.pop("rgmsg", None); msg = "Register ki entry delete ho gayi."
        elif kind == "fleet":
            f = fleet_get(); ops.append(("kv", (FLEET_KEY, json.dumps(f, ensure_ascii=False))))
            nm = f.pop(no, {}).get("name", no); kv_set(FLEET_KEY, json.dumps(f, ensure_ascii=False)); ss.pop("fl_pick", None); msg = f"{nm} list se delete ho gayi."
        elif kind == "img":
            p = {"sign": SIGN, "stamp": STAMP}[no]; ops.append(("file", (p, open(p, "rb").read()))); os.remove(p); msg = "Photo delete ho gayi."
        else:
            msg = f"LR {no} delete ho gaya." + lr_delete(no, ops)
            if _norm_no(ss.get("edit_lr")) == _norm_no(no):
                reset_form()          # form mein khula tha - galti se dobara save na ho
    except Exception as e:
        try:   # beech mein ruka to jo badla tha use wapas karo
            _undo_ops([o for o in ops if o[0] != "newlr"])
        except Exception:
            pass
        _clear_lists(); ss["delmsg"] = ("error", f"Delete nahi hua: {e}."); return
    _clear_lists()
    ss["undo"] = {"ops": ops, "msg": msg, "page": ss.get("page")}
    ss["bill_lr"] = ss["b_for"] = None; ss.pop("b_pick", None)
    ss["lr_jump"] = ss["sb_jump"] = ""
    ss["_tbl_gen"] = ss.get("_tbl_gen", 0) + 1   # list ka purana selection hatao

def _del_msg():
    ss = st.session_state
    if "delmsg" in ss:
        k_, t_ = ss.pop("delmsg"); getattr(st, k_)(t_)
    u = ss.get("undo")
    if u and u["page"] != ss.get("page"):
        ss.pop("undo"); u = None
    if u:
        c1, c2 = st.columns([3, 1])
        c1.success("🗑️ " + u["msg"]); c2.button("↩️ Wapas laayein", key="undo_btn", use_container_width=True, on_click=_undo_cb)

def delete_ui(kind, no, label, note="", k=""):
    """Ek click = turant delete. k = ek hi page par do jagah ho to alag key."""
    st.button(f"🗑️ {label} Delete karein", key=f"del_{kind}_{no}{k}", help=note or None, use_container_width=True, on_click=_delete_cb, args=(kind, no))

def _df_sig(df):
    """List badalte hi purana click hat jaaye - warna wahi line number doosri entry par lag jaata."""
    return f"{zlib.crc32(df.to_csv(index=False).encode('utf-8')):x}_{st.session_state.get('_tbl_gen', 0)}"

def _click_wins(sel, jump, last):
    """List mein nayi line par click hua to upar likha purana number hata do."""
    ss = st.session_state
    if sel and sel != ss.get(last):
        ss[jump] = ""
    ss[last] = list(sel or [])

HAS_BTN = hasattr(st.column_config, "ButtonColumn")   # table ke andar button (naya Streamlit)

def _row_cb(ck, acts, which):
    """List ki line ka Edit / Delete dabaya."""
    c = st.session_state.get(ck)
    x = acts[c["row"]].get(which) if c and c["row"] < len(acts) else None
    if x and which == "d":
        _delete_cb(*x)
    elif x:
        x[0](*x[1])

def act_cols(df, acts, key):
    """Har line ke aakhir mein Edit aur Delete button. acts[i] = {"e": (function, args), "d": (kind, no)}, na ho to None."""
    sig = f"{key}_{_df_sig(df)}"
    if not HAS_BTN:
        return df, {}, sig
    df = df.copy(); cc = {}
    for w, h, lab in (("e", "Edit", "✏️ Edit"), ("d", "Delete", "🗑️ Delete")):
        df[h] = [lab if x and x.get(w) else None for x in acts]
        cc[h] = st.column_config.ButtonColumn(h, width=92, type="secondary", key=f"{w}_{sig}", on_click=_row_cb, args=(f"{w}_{sig}", [x or {} for x in acts], w))
    return df, cc, sig

def _row_btns(x, key):
    """Purane Streamlit mein: chuni hui line ke button neeche."""
    c1, c2 = st.columns(2)
    if x and x.get("e"):
        c1.button("✏️ Edit", key="re_" + key, use_container_width=True, on_click=x["e"][0], args=x["e"][1])
    if x and x.get("d"):
        c2.button("🗑️ Delete", key="rd_" + key, use_container_width=True, on_click=_delete_cb, args=x["d"])

def pick_table(df, acts, key):
    d, cc, sig = act_cols(df, acts, key)
    if HAS_BTN:
        st.dataframe(d, hide_index=True, use_container_width=True, column_config=cc, key=sig)
        return
    ev = st.dataframe(d, hide_index=True, use_container_width=True, on_select="rerun", selection_mode="single-row", key=sig)
    s = list(ev.selection.rows) if ev is not None else []
    if s and s[0] < len(acts):
        _row_btns(acts[s[0]], key)

def A_lr(r):
    return {"e": (edit_lr_cb, (r,)), "d": ("lr", str(r["lr_no"]))}

def A_exp(e):
    """Kharcha / payment / advance. Trip Register ki trip ka hissa ho to delete par sirf wahi rakam hatti hai, poori trip nahi."""
    if e.get("_part"):
        return {"e": (_fin_edit_cb, (e["id"], "trip")), "d": ("part", f"{e['id']}|{e['_part']}")}
    return {"e": (_fin_edit_cb, (e["id"], e["kind"])), "d": ("fin", e["id"])}

def A_trip(t):
    e = (_fin_edit_cb, (t["reg"][0]["id"], "trip")) if t["reg"] else (edit_lr_cb, (t["lrs"][0],))
    return {"e": e, "d": ("trip", json.dumps({"reg": [x["id"] for x in t["reg"]], "lr": [str(r["lr_no"]) for r in t["lrs"]]}))}

CLICK = "👉 Har line ke aakhir mein ✏️ Edit aur 🗑️ Delete hai (mobile par list ko side mein khiskayein)." if HAS_BTN else "👆 Line par click karein, neeche Edit aur Delete aayega."
LR_NOTE = "Ek click mein delete hoga. LR bill mein ho to bill se bhi nikal jaayega."

def _fin_entry_delete(eid, ops):
    ss = st.session_state; fins = fin_all()
    e = next((x for x in fins if x["id"] == eid), None)
    if not e:
        raise RuntimeError("ye entry ab list mein nahi hai")
    ops.append(("fin", dict(e)))
    if e["kind"] == "trip":
        _pay_unlink(ops, lambda x: x.get("kind") == "pay" and x.get("trip") == eid, lambda x: {"trip": ""})
    fin_delete(eid)
    for k, gen in (("fin_edit", "fin_gen"), ("treg_edit", "treg_gen"), ("emi_edit", "emi_gen")):
        if ss.get(k) == eid:
            ss[k] = None; ss[gen] = ss.get(gen, 0) + 1
    return "Loan delete ho gaya. Bhari hui EMI kharche mein bani rahegi." if e["kind"] == "loan" else "Trip delete ho gayi." if e["kind"] == "trip" else "Entry delete ho gayi."

def _fin_edit_cb(eid, kind):
    """Entry ko uske apne page par badalne ke liye kholo."""
    ss = st.session_state
    pg, k, gen = {"trip": ("📋 Trip Register", "treg_edit", "treg_gen"), "loan": ("📈 Dashboard / Hisab", "emi_edit", "emi_gen")}.get(kind, ("💸 Kharcha / Payment", "fin_edit", "fin_gen"))
    if kind == "loan":
        ss["hs_sec"] = "🏦 EMI / Loan"
    ss["page"] = pg; ss[k] = eid; ss[gen] = ss.get(gen, 0) + 1; ss["_tbl_gen"] = ss.get("_tbl_gen", 0) + 1

def saved_bills_page():
    ss = st.session_state
    st.subheader("🗂️ Saved Bills")
    try:
        rows = [r for r in lr_all(True) if (r.get("bill") or {}).get("inv_no")]
    except Exception as e:
        st.error(f"Bills nahi mil paye: {e}"); return
    if not rows:
        st.info("Abhi koi bill save nahi hua. LR ka bill '🧾 Bill' section se banayein."); return
    def bdate(r):
        try:
            return dt.date.fromisoformat(str(r["bill"].get("inv_date")))
        except ValueError:
            return None
    q = st.text_input("🔍 Dhoondhein (Invoice No / Party / GSTIN / LR No / Truck)", key="sb_q").strip().lower()
    ds = [x for x in (bdate(r) for r in rows) if x]
    f1, f2 = st.columns(2)
    d_from = f1.date_input("Kab se", value=min(ds) if ds else dt.date.today(), format="DD-MM-YYYY", key="sb_from")
    d_to = f2.date_input("Kab tak", value=max(ds + [dt.date.today()]), format="DD-MM-YYYY", key="sb_to")
    def keep(r):
        b = r["bill"]; dd = bdate(r)
        if dd and not (d_from <= dd <= d_to):
            return False
        hay = " ".join(str(x) for x in (b.get("inv_no"), b.get("buyer"), b.get("buyer_gstin"), r["lr_no"], " ".join(b.get("lrs") or []), b.get("vehicle"), r.get("truck"))).lower()
        return q in hay if q else True
    shown = sorted([r for r in rows if keep(r)], key=lambda r: (bdate(r) or dt.date.min, str(r["bill"].get("inv_no"))), reverse=True)
    tot_t = tot_g = 0.0
    table = []
    for r in shown:
        b = r["bill"]; rate, igst, taxable, tax, grand = tax_calc(b)
        tot_t += taxable; tot_g += grand
        table.append({"Invoice No": b.get("inv_no"), "Date": fmt_d(b.get("inv_date")), "LR No": "Bina LR" if is_nolr(r) else ", ".join(b.get("lrs") or [r["lr_no"]]),
                      "Party (Bill to)": b.get("buyer"), "GSTIN": b.get("buyer_gstin", ""),
                      "GST": TAX_OPTS.get(tax_mode(b.get("tax")), ""), "Amount": inr(taxable),
                      "GST Amount": inr(tax) if tax else "", "Bill Total": inr(grand)})
    st.write(f"**{len(shown)} bill**  |  Amount: Rs {inr(tot_t)}  |  Bill Total: Rs {inr(tot_g)}")
    if not shown:
        st.info("In filters mein koi bill nahi mila."); return
    import pandas as pd
    _sel = _bill_table(pd.DataFrame(table), [{"e": (open_bill_cb, (r["lr_no"],)), "d": ("bill", str(r["lr_no"]))} for r in shown])
    idx = _bill_pick_ui(shown, _sel)
    if idx is None:
        return
    r = shown[idx]; b = r["bill"]
    try:
        pdf = make_bill_pdf(r, b)
    except Exception as e:
        st.error(f"Bill PDF nahi bani: {e}")
        delete_ui("bill", r["lr_no"], f"Bill {b.get('inv_no', '')}", f"Sirf bill hatega. LR {', '.join(b.get('lrs') or [r['lr_no']])} saved rahenge.")
        return
    c1, c2 = st.columns(2)
    c1.button("✏️ Bill kholein / badlein", type="primary", use_container_width=True, on_click=open_bill_cb, args=(r["lr_no"],))
    c2.download_button("📄 Bill PDF download", pdf, file_name=bill_pdf_name(r, b), mime="application/pdf", use_container_width=True)
    delete_ui("bill", r["lr_no"], f"Bill {b.get('inv_no', '')}", f"Sirf bill hatega. LR {', '.join(b.get('lrs') or [r['lr_no']])} saved rahenge.")
    p1, p2 = st.columns(2)
    with p1:
        print_button(pdf, f"🖨️ Bill {b.get('inv_no', '')} Print", "sbp")
    with p2:
        try:
            print_button(make_pdf(r), f"🖨️ LR {r['lr_no']} Print", "sbl")
        except Exception:
            pass
    with st.expander("👁️ Bill ka preview"):
        try:
            st.image(pdf_to_png(pdf), use_container_width=True)
        except Exception as e:
            st.caption(f"Preview nahi bana: {e}")

# ---------- REPORTS: din-wise / mahine-wise LR report (screen + Excel) ----------
def _lr_date(r):
    try:
        return dt.date.fromisoformat(str(r.get("date")))
    except ValueError:
        return None

def report_data(d_from, d_to):
    rows = []
    for r in lr_all():
        dd = _lr_date(r)
        if dd and d_from <= dd <= d_to:
            rows.append(r)
    return sorted(rows, key=lambda r: (_lr_date(r), str(r["lr_no"])))

def _months(d_from, d_to):
    out, y, m = [], d_from.year, d_from.month
    while (y, m) <= (d_to.year, d_to.month):
        out.append(dt.date(y, m, 1)); m += 1
        if m == 13:
            y, m = y + 1, 1
    return out

def report_xlsx(rows, d_from, d_to):
    """3 sheet: Day-wise, Month-wise (dono formulas se LR Details par), aur LR Details."""
    from openpyxl import Workbook
    from openpyxl.styles import Font, Alignment, PatternFill, Border, Side
    ORANGE, BLUE, BAND, TOT = "E65100", "0D47A1", "F7F9FC", "FFF3E0"
    thin = Side(style="thin", color="9E9E9E"); box = Border(left=thin, right=thin, top=thin, bottom=thin)
    F = lambda **k: Font(name="Arial", **k)
    MONEY = '#,##0.00;-#,##0.00;"-"'; CNT = '0;-0;"-"'
    period = f"{d_from.strftime('%d-%m-%Y')} to {d_to.strftime('%d-%m-%Y')}"
    wb = Workbook()

    def header(ws, title, ncol, widths):
        cols = [chr(65 + i) for i in range(ncol)]; lc = cols[-1]
        for col, w in zip(cols, widths):
            ws.column_dimensions[col].width = w
        def band(row, text, size, color, bold=True, fill=None, h=None):
            ws.merge_cells(f"A{row}:{lc}{row}"); c = ws[f"A{row}"]; c.value = text
            c.font = F(size=size, bold=bold, color=color); c.alignment = Alignment(horizontal="center", vertical="center", wrap_text=True)
            if fill:
                for col in cols:
                    ws[f"{col}{row}"].fill = PatternFill("solid", fgColor=fill)
            if h:
                ws.row_dimensions[row].height = h
        band(1, cfg("COMPANY_NAME", "Transport Company").upper(), 16, ORANGE, h=26)
        band(2, cfg("COMPANY_ADDRESS").replace("\n", ", "), 9.5, "333333", bold=False, h=15)
        info = [x for x in (f"GSTIN: {cfg('GSTIN')}" if cfg("GSTIN") else "", f"Mob: {cfg('MOBILES')}" if cfg("MOBILES") else "") if x]
        band(3, "     |     ".join(info), 9, "333333", bold=False, h=15)
        band(4, f"{title}   ({period})", 12.5, "FFFFFF", fill=BLUE, h=22)
        ws.row_dimensions[5].height = 6
        ws.sheet_view.showGridLines = False
        ws.page_setup.paperSize = ws.PAPERSIZE_A4; ws.page_setup.fitToWidth = 1; ws.page_setup.fitToHeight = 0
        ws.sheet_properties.pageSetUpPr.fitToPage = True; ws.print_options.horizontalCentered = True
        ws.page_margins.left = ws.page_margins.right = 0.4
        ws.oddFooter.center.text = "Page &P of &N"; ws.oddFooter.right.text = cfg("COMPANY_NAME"); ws.oddFooter.right.size = 8
        return cols

    def head_row(ws, heads, r=6):
        for i, h in enumerate(heads):
            c = ws.cell(r, i + 1, h); c.font = F(size=10, bold=True, color="FFFFFF")
            c.fill = PatternFill("solid", fgColor=ORANGE); c.alignment = Alignment(horizontal="center", vertical="center", wrap_text=True); c.border = box
        ws.row_dimensions[r].height = 30

    def style_row(ws, r, n, ncol, center=(), fmt=None, total=False):
        for col in range(1, ncol + 1):
            c = ws.cell(r, col); c.border = box; c.font = F(size=10, bold=total)
            c.alignment = Alignment(horizontal="center" if col in center else ("right" if fmt and col in fmt else "left"), vertical="center", indent=0 if (col in center or (fmt and col in fmt)) else 1)
            if total:
                c.fill = PatternFill("solid", fgColor=TOT)
            elif n % 2:
                c.fill = PatternFill("solid", fgColor=BAND)
            if fmt and col in fmt:
                c.number_format = fmt[col]

    # ---- LR Details (pehle bana lete hain, baaki sheet isse formulas lete hain) ----
    det = wb.active; det.title = "LR Details"
    wd = header(det, "LR DETAILS", 13, (6, 11, 11, 26, 26, 13, 13, 13, 11, 10, 13, 13, 13))
    head_row(det, ["SN", "Date", "LR Number", "Consignor", "Consignee", "From", "To", "Truck No.", "Weight", "Freight Type",
                   "Total Freight (Rs)", "Advance (Rs)", "Balance (Rs)"])
    FIRST = 7
    for n, r in enumerate(rows):
        i = FIRST + n
        vals = [n + 1, _lr_date(r), str(r["lr_no"]), r.get("consignor", ""), r.get("consignee", ""), r.get("frm", ""), r.get("to", ""),
                r.get("truck", ""), wtxt(r), r.get("ftype", ""), lr_total(r), num(r.get("advance"))]
        for col, v in enumerate(vals, 1):
            det.cell(i, col, v)
        det.cell(i, 13, f"=K{i}-L{i}")
        style_row(det, i, n, 13, center=(1, 2, 3, 8, 10), fmt={11: MONEY, 12: MONEY, 13: MONEY})
        det.cell(i, 2).number_format = "dd-mm-yyyy"
        _xl_wrap_row(det, i, [(4, 26), (5, 26), (6, 13), (7, 13), (8, 13), (9, 11)])
    last = FIRST + max(len(rows), 1) - 1
    tr = last + 1
    det.cell(tr, 1, "Total"); det.merge_cells(f"A{tr}:J{tr}")
    for col, L in ((11, "K"), (12, "L"), (13, "M")):
        det.cell(tr, col, f"=SUM({L}{FIRST}:{L}{last})")
    style_row(det, tr, 0, 13, center=(1,), fmt={11: MONEY, 12: MONEY, 13: MONEY}, total=True)
    det.freeze_panes = f"A{FIRST}"; det.auto_filter.ref = f"A6:M{last}"; det.print_title_rows = "6:6"
    det.page_setup.orientation = "landscape"
    RNG = lambda col: f"'LR Details'!${col}${FIRST}:${col}${last}"

    # ---- Day-wise ----
    dw = wb.create_sheet("Day-wise", 0)
    header(dw, "DAY-WISE LR REPORT", 7, (6, 13, 12, 10, 16, 16, 16))
    head_row(dw, ["SN", "Date", "Day", "No. of LR", "Total Freight (Rs)", "Advance (Rs)", "Balance (Rs)"])
    days = [d_from + dt.timedelta(days=k) for k in range((d_to - d_from).days + 1)]
    for n, day in enumerate(days):
        i = FIRST + n
        dw.cell(i, 1, n + 1); dw.cell(i, 2, day); dw.cell(i, 3, day.strftime("%A"))
        dw.cell(i, 4, f"=COUNTIFS({RNG('B')},B{i})")
        dw.cell(i, 5, f"=SUMIFS({RNG('K')},{RNG('B')},B{i})")
        dw.cell(i, 6, f"=SUMIFS({RNG('L')},{RNG('B')},B{i})")
        dw.cell(i, 7, f"=E{i}-F{i}")
        style_row(dw, i, n, 7, center=(1, 2, 3, 4), fmt={4: CNT, 5: MONEY, 6: MONEY, 7: MONEY})
        dw.cell(i, 2).number_format = "dd-mm-yyyy"
    dl = FIRST + len(days) - 1; t = dl + 1
    dw.cell(t, 1, "Total"); dw.merge_cells(f"A{t}:C{t}")
    for col, L in ((4, "D"), (5, "E"), (6, "F"), (7, "G")):
        dw.cell(t, col, f"=SUM({L}{FIRST}:{L}{dl})")
    style_row(dw, t, 0, 7, center=(1, 4), fmt={4: CNT, 5: MONEY, 6: MONEY, 7: MONEY}, total=True)
    dw.freeze_panes = f"A{FIRST}"; dw.print_title_rows = "6:6"; dw.page_setup.orientation = "portrait"

    # ---- Month-wise ----
    mw = wb.create_sheet("Month-wise", 1)
    header(mw, "MONTH-WISE LR REPORT", 6, (6, 16, 10, 17, 17, 17))
    head_row(mw, ["SN", "Month", "No. of LR", "Total Freight (Rs)", "Advance (Rs)", "Balance (Rs)"])
    months = _months(d_from, d_to)
    for n, m1 in enumerate(months):
        i = FIRST + n
        nxt = dt.date(m1.year + (m1.month == 12), m1.month % 12 + 1, 1)
        lo, hi = max(m1, d_from), min(nxt - dt.timedelta(days=1), d_to)
        mw.cell(i, 1, n + 1); mw.cell(i, 2, m1.strftime("%B %Y"))
        cond = f'{RNG("B")},">="&DATE({lo.year},{lo.month},{lo.day}),{RNG("B")},"<="&DATE({hi.year},{hi.month},{hi.day})'
        mw.cell(i, 3, f"=COUNTIFS({cond})")
        mw.cell(i, 4, f"=SUMIFS({RNG('K')},{cond})")
        mw.cell(i, 5, f"=SUMIFS({RNG('L')},{cond})")
        mw.cell(i, 6, f"=D{i}-E{i}")
        style_row(mw, i, n, 6, center=(1, 2, 3), fmt={3: CNT, 4: MONEY, 5: MONEY, 6: MONEY})
    ml = FIRST + len(months) - 1; t = ml + 1
    mw.cell(t, 1, "Total"); mw.merge_cells(f"A{t}:B{t}")
    for col, L in ((3, "C"), (4, "D"), (5, "E"), (6, "F")):
        mw.cell(t, col, f"=SUM({L}{FIRST}:{L}{ml})")
    style_row(mw, t, 0, 6, center=(1, 3), fmt={3: CNT, 4: MONEY, 5: MONEY, 6: MONEY}, total=True)
    mw.freeze_panes = f"A{FIRST}"; mw.page_setup.orientation = "portrait"
    wb.active = 0
    buf = io.BytesIO(); wb.save(buf)
    return buf.getvalue()

def reports_page():
    import pandas as pd
    st.subheader("📊 LR Reports")
    today = dt.date.today()
    fy0 = today.year if today.month >= 4 else today.year - 1
    mode = st.radio("Kis samay ki report?", ["Is mahina", "Mahina chunein", "Financial year", "Apni dates"], horizontal=True, key="rp_mode")
    if mode == "Is mahina":
        d_from, d_to = today.replace(day=1), today
    elif mode == "Mahina chunein":
        opts = []
        y, m = today.year, today.month
        for _ in range(24):
            opts.append(dt.date(y, m, 1)); m -= 1
            if m == 0:
                y, m = y - 1, 12
        m1 = st.selectbox("Mahina", opts, format_func=lambda x: x.strftime("%B %Y"), key="rp_month")
        nxt = dt.date(m1.year + (m1.month == 12), m1.month % 12 + 1, 1)
        d_from, d_to = m1, min(nxt - dt.timedelta(days=1), today) if m1 <= today else nxt - dt.timedelta(days=1)
    elif mode == "Financial year":
        fy = st.selectbox("Financial year", [fy0 - k for k in range(5)], format_func=lambda y: f"{y}-{str(y + 1)[2:]} (Apr {y} - Mar {y + 1})", key="rp_fy")
        d_from, d_to = dt.date(fy, 4, 1), min(dt.date(fy + 1, 3, 31), today)
    else:
        c1, c2 = st.columns(2)
        d_from = c1.date_input("Kab se", value=today.replace(day=1), format="DD-MM-YYYY", key="rp_from")
        d_to = c2.date_input("Kab tak", value=today, format="DD-MM-YYYY", key="rp_to")
        if d_to < d_from:
            st.error("'Kab tak' ki date 'Kab se' ke baad honi chahiye."); return
    try:
        rows = report_data(d_from, d_to)
    except Exception as e:
        st.error(f"LR nahi mil paye: {e}"); return
    fr = sum(lr_total(r) for r in rows); adv = sum(num(r.get("advance")) for r in rows)
    st.caption(f"{d_from.strftime('%d-%m-%Y')} se {d_to.strftime('%d-%m-%Y')}")
    k1, k2, k3, k4 = st.columns(4)
    k1.metric("Kul LR", len(rows)); k2.metric("Freight", f"₹ {inr(fr)}"); k3.metric("Advance", f"₹ {inr(adv)}"); k4.metric("Balance", f"₹ {inr(fr - adv)}")
    if not rows:
        st.info("Is samay mein koi LR nahi bani.")
    t1, t2, t3 = st.tabs(["📅 Day-wise", "🗓️ Month-wise", "📄 LR list"])
    with t1:
        by = {}
        for r in rows:
            g = by.setdefault(_lr_date(r), [0, 0.0, 0.0]); g[0] += 1; g[1] += lr_total(r); g[2] += num(r.get("advance"))
        st.dataframe(pd.DataFrame([{"Date": dd.strftime("%d-%m-%Y"), "Day": dd.strftime("%A"), "No. of LR": v[0],
                                    "Freight": inr(v[1]), "Advance": inr(v[2]), "Balance": inr(v[1] - v[2])}
                                   for dd, v in sorted(by.items())]), hide_index=True, use_container_width=True)
        st.caption("Screen par sirf LR wale din. Excel mein poore samay ka har din aata hai.")
    with t2:
        bm = {}
        for r in rows:
            k = _lr_date(r).replace(day=1); g = bm.setdefault(k, [0, 0.0, 0.0]); g[0] += 1; g[1] += lr_total(r); g[2] += num(r.get("advance"))
        st.dataframe(pd.DataFrame([{"Month": k.strftime("%B %Y"), "No. of LR": v[0], "Freight": inr(v[1]), "Advance": inr(v[2]),
                                    "Balance": inr(v[1] - v[2])} for k, v in sorted(bm.items())]), hide_index=True, use_container_width=True)
    with t3:
        pick_table(pd.DataFrame([{"Date": _lr_date(r).strftime("%d-%m-%Y"), "LR No": r["lr_no"], "Consignor": r.get("consignor", ""),
                                    "Consignee": r.get("consignee", ""), "From": r.get("frm", ""), "To": r.get("to", ""),
                                    "Truck": r.get("truck", ""), "Freight": inr(lr_total(r))} for r in rows]),
                   [A_lr(r) for r in rows], "rp_lrs")
    st.download_button("📥 Excel Report download karein (Day-wise + Month-wise + LR Details)", report_xlsx(rows, d_from, d_to),
                       file_name=f"LR_Report_{d_from.strftime('%d-%m-%Y')}_to_{d_to.strftime('%d-%m-%Y')}.xlsx",
                       mime="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet", type="primary", use_container_width=True)
    rk_lr_pdf(rows, d_from, d_to)

# ---------- HISAB: kharcha (diesel, salary...), payment, trip-wise profit ----------
import uuid
FIN_PRE = "__FIN__"   # har entry apni alag row mein: do log ek saath bharein to bhi kisi ki entry nahi mitti
EXP_CATS = ["Diesel", "Toll Tax / FASTag", "Driver Salary", "Driver Kharcha", "Repairing & Maintenance", "Tyre Expenses", "Insurance", "EMI", "Motor Parts", "Detention",
            "Staff Salary", "Loading / Unloading", "RTO / Permit / Tax", "Truck Bhada (market gaadi)", "Office Kharcha", "Other Expenses"]
CAT_OLD = {"Toll": "Toll Tax / FASTag", "Khuraki / Bhatta": "Driver Kharcha", "Repair / Service": "Repairing & Maintenance", "Tyre": "Tyre Expenses", "Insurance / Permit / Tax": "Insurance",
           "Truck EMI": "EMI", "RTO / Police": "RTO / Permit / Tax", "Doosra": "Other Expenses"}   # purane naam
ADV = "Driver ke advance se"
SALARY = ("Driver Salary", "Staff Salary")
PAY_MODES = ["Cash", "UPI", "Bank", "Cheque"]

def fin_all():
    """Saari kharcha / payment entries, nayi date pehle."""
    sb = _sb()
    if sb:
        raw = [x["data"] for x in _sb_rows("select=lr_no,data&lr_no=like." + FIN_PRE + "*&order=lr_no.asc") if str(x["lr_no"]).startswith(FIN_PRE)]
    else:
        with db() as c:
            raw = [r[0] for r in c.execute("select v from settings where substr(k,1,?)=?", (len(FIN_PRE), FIN_PRE))]
    es = [json.loads(x) for x in raw if x]
    for e in es:
        if e.get("cat") in CAT_OLD:
            e["cat"] = CAT_OLD[e["cat"]]
    return sorted(es, key=lambda e: (str(e.get("date")), str(e.get("at"))), reverse=True)

def fin_save(e):
    e = dict(e)
    e.setdefault("id", uuid.uuid4().hex[:16]); e.setdefault("at", dt.datetime.now().isoformat(timespec="seconds"))
    kv_set(FIN_PRE + e["id"], json.dumps(e, ensure_ascii=False))
    return e

def fin_delete(eid):
    key = FIN_PRE + str(eid)
    sb = _sb()
    if sb:
        import requests
        _chk(requests.delete(sb[0] + "/rest/v1/" + TABLE + f"?lr_no=eq.{key}", headers=sb[1], timeout=20))
        return
    with db() as c:
        c.execute("delete from settings where k=?", (key,))

def _edate(e):
    try:
        return dt.date.fromisoformat(str(e.get("date")))
    except ValueError:
        return None

def lr_money(rows):
    """{LR: {'income': bhada bina GST, 'due': party se lena (GST judta ho to GST ke saath), 'bill': invoice no}}"""
    out = {_norm_no(r["lr_no"]): {"income": lr_total(r), "due": lr_total(r), "bill": "", "party": r.get("consignee") or r.get("consignor") or ""} for r in rows}
    for r in rows:
        b = r.get("bill")
        if not b:
            continue
        _r, _i, taxable, _t, grand = tax_calc(b)
        ls = bill_lines(r, b)
        for x in ls:
            k = _norm_no(x.get("lr_no")) or _norm_no(r["lr_no"])
            amt = num(x.get("amount")) + num(x.get("oth"))
            if k in out and amt:
                out[k] = {"income": round(amt, 2), "due": round(amt * (grand / taxable if taxable else 1), 2), "bill": str(b.get("inv_no") or ""), "party": b.get("buyer") or out[k]["party"]}
    return out

def fin_book(rows, fins, skip=None):
    """LR + entries ka poora hisab. Trip = ek truck ki ek din ki saari LR. skip = is entry id ko mat gino (edit ke waqt)."""
    fins = [e for e in fins if e.get("id") != skip]
    money = lr_money(rows)
    got = {_norm_no(r["lr_no"]): num(r.get("advance")) for r in rows}   # LR ka advance = payment aa chuka
    paid = {_norm_no(r["lr_no"]) for r in rows if r.get("ftype") == "Paid"}   # Paid LR = poora paisa mil chuka
    for k in paid:
        got[k] = max(got[k], money[k]["due"])
    for e in fins:
        if e.get("kind") != "pay":
            continue
        ks = [k for k in (_norm_no(x) for x in e.get("lrs") or []) if k in money and k not in paid]
        if not ks:
            continue
        # bill ka payment LR par: pehle jiska jitna baaki, us hisaab se
        w = [max(money[k]["due"] - got[k], 0) for k in ks]
        if sum(w) <= 0:
            w = [money[k]["due"] or 1 for k in ks]
        left = num(e.get("amount"))
        for i, k in enumerate(ks):
            a = left if i == len(ks) - 1 else round(num(e.get("amount")) * w[i] / sum(w), 2)
            got[k] = round(got[k] + a, 2); left = round(left - a, 2)
    trips, of = {}, {}
    for r in rows:
        d = _lr_date(r)
        if not d:
            continue
        key = (truck_key(r.get("truck")), d)
        t = trips.setdefault(key, {"truck": key[0], "name": str(r.get("truck") or "").strip().upper(), "date": d, "lrs": [], "exp": [], "reg": [], "xi": 0.0, "xg": 0.0})
        t["lrs"].append(r); of[_norm_no(r["lr_no"])] = key
    rid = {}
    for e in fins:   # Trip Register mein haath se likhi trip
        d = _edate(e)
        if e.get("kind") != "trip" or not d:
            continue
        k = of.get(_norm_no(e.get("trip_lr"))) if e.get("trip_lr") else None
        if k:   # LR se judi: bhada LR ka hi, register ka Fare tabhi jab LR mein bhada na ho
            t = trips[k]
            fare = 0 if any(money[_norm_no(r["lr_no"])]["income"] for r in t["lrs"]) else num(e.get("fare"))
        else:
            k = ("trip", e.get("id")); fare = num(e.get("fare"))
            t = trips[k] = {"truck": truck_key(e.get("truck")), "name": str(e.get("truck") or "").strip().upper(), "date": d, "lrs": [], "exp": [], "reg": [], "xi": 0.0, "xg": 0.0}
        rid[e.get("id")] = k
        t["reg"].append(e); t["exp"] += trip_parts(e)
        t["xi"] += fare + (num(e.get("detention")) if e.get("det_by") != "us" else 0)
        t["xg"] += num(e.get("advance")) if e.get("adv_by") != "driver" else 0
    for e in fins:
        if e.get("kind") == "pay" and e.get("trip") in rid:
            trips[rid[e["trip"]]]["xg"] += num(e.get("amount"))
    loose = []
    for e in fins:
        if e.get("kind") != "exp":
            continue
        k = of.get(_norm_no(e.get("trip_lr"))) if e.get("trip_lr") else None
        (trips[k]["exp"] if k else loose).append(e)
    for t in trips.values():
        t["lrs"].sort(key=lambda r: str(r["lr_no"]))
        ks = [_norm_no(r["lr_no"]) for r in t["lrs"]]
        t["route"] = ", ".join(dict.fromkeys(f"{str(r.get('frm') or '?').strip()} → {str(r.get('to') or '?').strip()}" for r in t["lrs"])
                                         if t["lrs"] else dict.fromkeys(" → ".join(x for x in (str(e.get("frm") or ""), str(e.get("to") or "")) if x) for e in t["reg"]))
        t["income"] = round(sum(money[k]["income"] for k in ks) + t["xi"], 2); t["due"] = round(sum(money[k]["due"] for k in ks) + t["xi"], 2)
        t["got"] = round(sum(got[k] for k in ks) + t["xg"], 2); t["cost"] = round(sum(num(e["amount"]) for e in t["exp"]), 2)
        t["baki"] = round(t["due"] - t["got"], 2); t["profit"] = round(t["income"] - t["cost"], 2)
    return {"trips": sorted(trips.values(), key=lambda t: (t["date"], t["truck"])), "loose": loose, "money": money, "got": got, "rid": {i: trips[k] for i, k in rid.items()}}

def fin_slice(book, a=None, z=None, truck=None):
    """Samay (aur truck) ka hisab. Trip ka kharcha trip ki date mein gina jaata hai, baaki kharcha apni date mein."""
    ok = lambda d: d is not None and (a is None or a <= d) and (z is None or d <= z)
    trips = [t for t in book["trips"] if ok(t["date"]) and (truck is None or t["truck"] == truck)]
    loose = [e for e in book["loose"] if ok(_edate(e)) and (truck is None or truck_key(e.get("truck")) == truck)]
    s = {k: round(sum(t[k] for t in trips), 2) for k in ("income", "due", "got", "baki", "cost")}
    s["loose"] = round(sum(num(e["amount"]) for e in loose), 2)
    s["exp"] = round(s["cost"] + s["loose"], 2); s["profit"] = round(s["income"] - s["exp"], 2)
    return {"trips": trips, "loose": loose, "sum": s}

def fin_exps(sl):
    """Slice ka saara kharcha: [(entry, trip ya None)]"""
    out = [(e, t) for t in sl["trips"] for e in t["exp"]] + [(e, None) for e in sl["loose"]]
    return sorted(out, key=lambda x: (str(x[0].get("date")), str(x[0].get("at"))))

def exp_note(e):
    p = [e.get("person"), ("Driver: " + str(e["driver"])) if e.get("driver") and e.get("driver") != e.get("person") else "", f"{num(e.get('litre')):g} L @ {num(e.get('lrate')):g}" if num(e.get("litre")) else "", ("Salary " + e["month"]) if e.get("month") else "", e.get("note")]
    return " | ".join(str(x) for x in p if x)

def cat_totals(sl):
    out = {}
    for e, _t in fin_exps(sl):
        out[e.get("cat") or "Other Expenses"] = out.get(e.get("cat") or "Other Expenses", 0) + num(e["amount"])
    return sorted(out.items(), key=lambda x: -x[1])

def trip_table(sl):
    return pd.DataFrame([{"Date": t["date"].strftime("%d-%m-%Y"), "Truck": t["name"] or "(truck nahi likha)", "Kahan se kahan": t["route"], "LR": ", ".join(str(r["lr_no"]) for r in t["lrs"]),
                          "Bhada": inr(t["income"]), "Payment aaya": inr(t["got"]), "Baaki": inr(t["baki"]), "Kharcha": inr(t["cost"]), "Profit": inr(t["profit"])} for t in sl["trips"]])

def exp_table(sl):
    return pd.DataFrame([{"Date": fmt_d(e.get("date")), "Kharcha": e.get("cat", ""), "Truck": str(e.get("truck") or "") or "-", "Trip": f"{t['date'].strftime('%d-%m-%y')} {t['route']}" if t else "-",
                          "Detail": exp_note(e), "Mode": e.get("mode", ""), "Amount": inr(num(e["amount"]))} for e, t in fin_exps(sl)])

def _sum_metrics(s):
    m = st.columns(5)
    for c_, (lab, v) in zip(m, (("Bhada", s["income"]), ("Payment aaya", s["got"]), ("Baaki", s["baki"]), ("Kharcha", s["exp"]), ("Profit" if s["profit"] >= 0 else "Nuksaan", s["profit"]))):
        c_.metric(lab, f"₹ {inr(v)}")
    st.caption("Profit = Bhada (GST ke bina) − Kharcha. Baaki mein GST juda hai, jahan bill mein GST lagta hai. LR ka Advance, aur 'Paid' LR ki poori rakam, 'Payment aaya' mein apne aap gini jaati hai.")

def fin_xlsx(sl, title, entries=None, extra=()):
    """Trip Hisab, Kharcha, (aur diya ho to) Payment sheet - total formulas se."""
    from openpyxl import Workbook
    from openpyxl.styles import Font, Alignment, PatternFill, Border, Side
    from openpyxl.utils import get_column_letter as GL
    s_ = Side(style="thin", color="9E9E9E"); box = Border(left=s_, right=s_, top=s_, bottom=s_)
    wb = Workbook(); wb.remove(wb.active)
    def sheet(name, heads, wd, rows, money, fx=None):
        ws = wb.create_sheet(name); nc = len(heads)
        for i, w in enumerate(wd, 1):
            ws.column_dimensions[GL(i)].width = w
        for r, t in ((1, cfg("COMPANY_NAME").upper()), (2, f"{name} - {title}")):
            ws.merge_cells(start_row=r, start_column=1, end_row=r, end_column=nc)
            x = ws.cell(r, 1, t); x.data_type = "s"; x.font = Font(name="Arial", bold=True, size=15 if r == 1 else 11); x.alignment = Alignment(horizontal="center")
        for i, h in enumerate(heads, 1):
            x = ws.cell(4, i, h); x.font = Font(name="Arial", bold=True, color="FFFFFF"); x.fill = PatternFill("solid", fgColor="343A40"); x.border = box
            x.alignment = Alignment(horizontal="center", vertical="center", wrap_text=True)
        n = 5
        for row in rows:
            for i, v in enumerate(row, 1):
                f = (fx or {}).get(i)
                x = ws.cell(n, i, f.format(r=n) if f else v); x.border = box; x.font = Font(name="Arial", size=10); x.alignment = Alignment(vertical="center", wrap_text=i not in money)
                if not f and isinstance(v, str):
                    x.data_type = "s"
                if isinstance(v, dt.date): x.number_format = "dd-mm-yyyy"
                if i in money: x.number_format = "#,##0.00"
            n += 1
        for i in range(1, nc + 1):
            x = ws.cell(n, i, "Total" if i == 1 else (f"=SUM({GL(i)}5:{GL(i)}{n - 1})" if rows else 0) if i in money else None)
            x.font = Font(name="Arial", bold=True); x.border = box; x.fill = PatternFill("solid", fgColor="E9ECEF")
            if i in money: x.number_format = "#,##0.00"
        ws.freeze_panes = "A5"; ws.page_setup.orientation = "landscape"; ws.page_setup.paperSize = ws.PAPERSIZE_A4
        ws.page_setup.fitToWidth = 1; ws.page_setup.fitToHeight = 0; ws.sheet_properties.pageSetUpPr.fitToPage = True; ws.print_title_rows = "4:4"
        return ws, n
    ws, n = sheet("Trip Hisab", ["Date", "Truck", "Kahan se kahan", "LR No.", "Bhada (Rs)", "Bill rakam GST sahit (Rs)", "Payment aaya (Rs)", "Baaki (Rs)", "Trip kharcha (Rs)", "Trip profit (Rs)"],
                  [12, 15, 34, 16, 14, 16, 16, 14, 16, 15],
                  [[t["date"], t["name"], t["route"], ", ".join(str(r["lr_no"]) for r in t["lrs"]), t["income"], t["due"], t["got"], None, t["cost"], None] for t in sl["trips"]],
                  {5, 6, 7, 8, 9, 10}, {8: "=F{r}-G{r}", 10: "=E{r}-I{r}"})
    ex = fin_exps(sl)
    ws2, n2 = sheet("Kharcha", ["Date", "Kharcha", "Truck", "Trip", "Detail", "Mode", "Trip ka / Aam", "Amount (Rs)"], [12, 24, 15, 32, 34, 10, 14, 15],
                    [[_edate(e), e.get("cat", ""), e.get("truck", ""), f"{t['date'].strftime('%d-%m-%Y')} {t['route']}" if t else "", exp_note(e), e.get("mode", ""), "Trip" if t else "Aam", num(e["amount"])] for e, t in ex], {8})
    for i, (lab, f) in enumerate((("Kul Bhada", f"=E{n}"), ("Kul Kharcha (trip + aam)", f"=Kharcha!H{n2}"), ("NET PROFIT", f"=E{n + 2}-E{n + 3}")), 2):
        a, b = ws.cell(n + i, 4, lab), ws.cell(n + i, 5, f)
        for x in (a, b):
            x.font = Font(name="Arial", bold=True, size=11); x.border = box
        b.number_format = "#,##0.00"; a.alignment = Alignment(wrap_text=True)
    if entries is not None:
        sheet("Cash Book", ["Date", "Type", "Detail", "Mode", "Aaya (Rs)", "Gaya (Rs)"], [12, 26, 48, 10, 15, 15], entries, {5, 6})
    for i, (nm, hs, wd, rs, mny) in enumerate(extra):   # Dashboard, Monthly... sabse aage
        sheet(nm, hs, wd, rs, mny); wb.move_sheet(nm, i - len(wb.sheetnames) + 1)
    buf = io.BytesIO(); wb.save(buf)
    return buf.getvalue()

def cash_rows(rows, fins, a, z):
    """Asli date se paisa aaya / gaya: LR advance + payment + kharcha."""
    out = [[_lr_date(r), "LR Advance", f"LR {r['lr_no']} | {r.get('consignee') or r.get('consignor') or ''}", "", num(r.get("advance")), 0, {"e": (edit_lr_cb, (r,)), "d": None}] for r in rows if num(r.get("advance")) and _lr_date(r)]
    md = lr_money(rows); isp = {_norm_no(r["lr_no"]) for r in rows if r.get("ftype") == "Paid"}; done = {}
    for e in fins:   # Paid LR ka payment alag se bhi likha ho to do baar na gine
        ks = [_norm_no(x) for x in e.get("lrs") or [] if _norm_no(x) in isp]
        if e.get("kind") == "pay" and ks and len(ks) == len(e["lrs"]):
            left = num(e.get("amount"))
            for k in ks:
                x = min(left, md[k]["due"]); done[k] = done.get(k, 0) + x; left -= x
    for r in rows:
        k = _norm_no(r["lr_no"])
        x = round(md[k]["due"] - num(r.get("advance")) - done.get(k, 0), 2) if k in isp else 0
        if x > 0 and _lr_date(r):
            out.append([_lr_date(r), "Paid LR", f"LR {r['lr_no']} | {r.get('consignee') or r.get('consignor') or ''}", "", x, 0, {"e": (edit_lr_cb, (r,)), "d": None}])
    for e in fins:
        d = _edate(e)
        if not d:
            continue
        if e.get("kind") == "trip":
            to_ = " | ".join(str(x) for x in (e.get("truck"), e.get("to"), e.get("party")) if x)
            if num(e.get("advance")) and e.get("adv_by") != "driver":
                out.append([d, "Trip Advance", to_, "", num(e["advance"]), 0, A_exp({"id": e["id"], "_part": "advance"})])
            elif num(e.get("advance")):
                out.append([d, "Driver Advance", f"{e.get('driver', '')} | {to_}", "", 0, num(e["advance"]), A_exp({"id": e["id"], "_part": "advance"})])
            out += [[d, x["cat"], to_, "", 0, num(x["amount"]), A_exp(x)] for x in trip_parts(e) if x["mode"] != ADV]
        elif e.get("kind") == "loan" or e.get("mode") == ADV:
            continue   # advance dete waqt paisa ja chuka
        elif e.get("kind") == "dadv":
            back = e.get("dir") == "back"
            out.append([d, "Driver ne wapas kiya" if back else "Driver Advance", " | ".join(x for x in (e.get("driver"), e.get("truck"), e.get("note")) if x), e.get("mode", ""), num(e["amount"]) if back else 0, 0 if back else num(e["amount"]), A_exp(e)])
        elif e.get("kind") == "pay":
            what = "Register trip" if e.get("trip") else f"Bill {e['bill']}" if e.get("bill") else "LR " + ", ".join(e.get("lrs") or []) if e.get("lrs") else "On account"
            out.append([d, "Payment aaya", " | ".join(x for x in (what, e.get("party"), e.get("note")) if x), e.get("mode", ""), num(e["amount"]), 0, A_exp(e)])
        else:
            out.append([d, e.get("cat", ""), " | ".join(x for x in (e.get("truck"), exp_note(e)) if x), e.get("mode", ""), 0, num(e["amount"]), A_exp(e)])
    return sorted([x for x in out if a <= x[0] <= z], key=lambda x: x[0])

def period_pick(p, first=0):
    """Samay chunein -> (kab se, kab tak) ya None"""
    today = dt.date.today(); fy0 = today.year if today.month >= 4 else today.year - 1
    mode = st.radio("Kis samay ka hisab?", ["Is mahina", "Mahina chunein", "Financial year", "Apni dates"], index=first, horizontal=True, key=p + "mode")
    if mode == "Is mahina":
        a = today.replace(day=1); return a, (a + dt.timedelta(days=32)).replace(day=1) - dt.timedelta(days=1)
    if mode == "Mahina chunein":
        opts, m = [], today.replace(day=1)
        for _ in range(24):
            opts.append(m); m = (m - dt.timedelta(days=1)).replace(day=1)
        a = st.selectbox("Mahina", opts, format_func=lambda x: x.strftime("%B %Y"), key=p + "month")
        return a, (a + dt.timedelta(days=32)).replace(day=1) - dt.timedelta(days=1)
    if mode == "Financial year":
        y = st.selectbox("Financial year", [fy0 - k for k in range(5)], format_func=lambda y: f"{y}-{str(y + 1)[2:]}", key=p + "fy")
        return dt.date(y, 4, 1), dt.date(y + 1, 3, 31)
    c1, c2 = st.columns(2)
    a = c1.date_input("Kab se", value=today.replace(day=1), format="DD-MM-YYYY", key=p + "from")
    z = c2.date_input("Kab tak", value=today, format="DD-MM-YYYY", key=p + "to")
    if z < a:
        st.error("'Kab tak' ki date 'Kab se' ke baad honi chahiye."); return None
    return a, z

def _fin_load():
    try:
        return lr_all(), fin_all()
    except Exception as e:
        st.error(f"Hisab nahi mil paya: {e}")
        return None

def entry_page():
    """Kharcha / payment bharna, badalna, hatana."""
    ss = st.session_state
    st.subheader("💸 Kharcha aur Payment")
    if ss.get("fin_msg"):
        st.success(ss.pop("fin_msg"))
    got_ = _fin_load()
    if not got_:
        return
    rows, allf = got_
    fins = [e for e in allf if e.get("kind") in ("exp", "pay", "dadv")]   # Trip Register ki entries apne page par badalti hain
    ed = next((e for e in fins if e["id"] == ss.get("fin_edit")), None) or {}
    g = f"fx{ss.get('fin_gen', 0)}_"   # save / edit ke baad naye khaali khane
    kinds = ["Kharcha", "Payment aaya", "Driver Advance"]; KD = {"exp": kinds[0], "pay": kinds[1], "dadv": kinds[2]}
    if ed:
        st.info(f"✏️ Entry badal rahe hain: {fmt_d(ed.get('date'))}, ₹ {inr(num(ed['amount']))}")
        kind = KD[ed["kind"]]
    else:
        kind = st.radio("Kya likhna hai?", kinds, horizontal=True, key="fin_kind")
    book = fin_book(rows, allf, skip=ed.get("id"))
    idx = lambda opts, v, d=0: opts.index(v) if v in opts else d
    c1, c2 = st.columns(2)
    day = c1.date_input("Date", value=_edate(ed) or dt.date.today(), format="DD-MM-YYYY", key=g + "date")
    modes = PAY_MODES + ([ADV] if kind == kinds[0] else [])
    mode = c2.selectbox("Kaise", modes, index=idx(modes, ed.get("mode")), key=g + "mode" + kind[:3])
    new, err = {"date": str(day), "mode": mode}, ""
    if kind == "Kharcha":
        cats = EXP_CATS + [c for c in dict.fromkeys(e.get("cat") for e in fins if e.get("kind") == "exp") if c and c not in EXP_CATS]
        cat = st.selectbox("Kharcha kis cheez ka", cats, index=idx(cats, ed.get("cat")), key=g + "cat")
        if cat == "Other Expenses":
            cat = st.text_input("Kharche ka naam (na likhein to Other Expenses)", value="", key=g + "cat2", placeholder="jaise Parking").strip() or "Other Expenses"
        fleet = fleet_safe(); tn = all_trucks(rows, allf, fleet)
        NONE, NEW = "", "+"
        opts = [NONE] + sorted(tn) + [NEW]
        tk = st.selectbox("Truck", opts, index=idx(opts, truck_key(ed.get("truck"))), key=g + "truck",
                          format_func=lambda k: "Kisi truck ka nahi (office / staff)" if k == NONE else "➕ Naya truck number likhein" if k == NEW else tn[k])
        truck = st.text_input("Naya truck number", key=g + "truck2", placeholder="jaise SK02D0566").strip().upper() if tk == NEW else tn.get(tk, "")
        if tk == NEW:
            if not truck_key(truck):
                err = "Truck number likhein."
            tk = truck_key(truck)
        trip_lr = ""
        if tk:
            trs = sorted([t for t in book["trips"] if t["truck"] == tk and t["lrs"]], key=lambda t: t["date"], reverse=True)
            keys = [""] + [str(t["lrs"][0]["lr_no"]) for t in trs]
            lab = {str(t["lrs"][0]["lr_no"]): f"{t['date'].strftime('%d-%m-%Y')}  {t['route']}  (LR {', '.join(str(r['lr_no']) for r in t['lrs'])})" for t in trs}
            cur = next((str(t["lrs"][0]["lr_no"]) for t in trs if ed.get("trip_lr") and _norm_no(ed["trip_lr"]) in [_norm_no(r["lr_no"]) for r in t["lrs"]]), "")
            dflt = idx(keys, cur) if ed else (1 if len(keys) > 1 and cat not in SALARY + ("EMI", "Insurance", "RTO / Permit / Tax", "Tyre Expenses", "Repairing & Maintenance") else 0)
            trip_lr = st.selectbox("Kis trip ka kharcha", keys, index=dflt, key=g + f"trip_{tk}_{cat}", format_func=lambda k: lab.get(k, "Kisi ek trip ka nahi (truck ka aam kharcha)"))
        new.update({"kind": "exp", "cat": cat, "truck": truck, "trip_lr": trip_lr})
        if cat == "EMI" and tk:
            lns = {l["id"]: l for l in loans_of(allf, tk)}
            if lns:
                new["loan"] = st.selectbox("Kaunsa loan", list(lns), index=idx(list(lns), ed.get("loan")), key=g + f"loan_{tk}", format_func=lambda i: f"{lns[i].get('bank') or 'Loan'}  |  EMI ₹ {inr(num(lns[i].get('emi')))}" if i in lns else str(i))
            else:
                st.caption("Is gaadi ka loan '📈 Dashboard / Hisab > EMI / Loan' mein jod dein, to baaki loan bhi dikhega.")
        if mode == ADV and cat != "Driver Salary":
            new["driver"] = _pick_or_new(st, "Kis driver ke advance se", sorted(set(driver_names(allf)) | {f["driver"] for f in fleet.values() if f.get("driver")}), ed.get("driver") or ("" if ed else fleet.get(tk, {}).get("driver", "")), g + "drv" + ("" if ed else tk), "driver ka naam")
            if not new["driver"]:
                err = err or "Driver ka naam chunein."
        calc = 0.0
        if cat == "Diesel":
            d1, d2 = st.columns(2)
            li = d1.number_input("Litre (na ho to 0)", min_value=0.0, value=num(ed.get("litre")), step=1.0, key=g + "litre")
            ra = d2.number_input("Rate per litre", min_value=0.0, value=num(ed.get("lrate")), step=0.5, key=g + "lrate")
            new.update({"litre": li, "lrate": ra}); calc = round(li * ra, 2)
        if cat in SALARY:
            s1, s2 = st.columns(2)
            ppl = sorted({str(e.get("person")) for e in fins if e.get("cat") in SALARY and e.get("person")})
            sel = s1.selectbox("Kiski salary", ppl + ["➕ Naya naam"], index=idx(ppl, ed.get("person"), len(ppl) if not ppl else 0), key=g + "person")
            who = s1.text_input("Naam likhein", key=g + "person2").strip() if sel == "➕ Naya naam" else sel
            ms, m_ = [], day.replace(day=1)
            for _ in range(12):
                ms.append(m_.strftime("%b %Y")); m_ = (m_ - dt.timedelta(days=1)).replace(day=1)
            if ed.get("month") and ed["month"] not in ms:
                ms.append(ed["month"])
            new.update({"person": who, "month": s2.selectbox("Kis mahine ki", ms, index=idx(ms, ed.get("month")), key=g + f"smonth_{day:%Y%m}")})
            if mode == ADV and cat == "Driver Salary":
                new["driver"] = who; st.caption("Ye salary driver ke advance se kategi.")
            if not who:
                err = err or "Salary kiski hai, naam likhein."
            else:
                paid = sum(num(e["amount"]) for e in fins if e.get("kind") == "exp" and e.get("id") != ed.get("id") and e.get("person") == who and e.get("month") == new["month"])
                if paid:
                    s2.caption(f"{who} ko {new['month']} ke ₹ {inr(paid)} pehle diye ja chuke hain.")
        amt = st.number_input("Amount Rs." + (" (0 chhodein to Litre x Rate lagega)" if cat == "Diesel" else ""), min_value=0.0, value=num(ed.get("amount")), step=100.0, key=g + "amt")
        if not amt and calc:
            amt = calc; st.caption(f"Amount = {new['litre']:g} x {new['lrate']:g} = ₹ {inr(calc)}")
        elif calc and abs(amt - calc) > 1:
            st.warning(f"Litre x Rate = ₹ {inr(calc)} banta hai, aapne ₹ {inr(amt)} likha hai. Save ₹ {inr(amt)} hoga.")
        ph = "jaise pump ka naam, slip number"
    elif kind == kinds[2]:
        di_ = st.radio("Kya hua", ["give", "back"], index=1 if ed.get("dir") == "back" else 0, horizontal=True, key=g + "dir", format_func=lambda k: {"give": "Driver ko advance diya", "back": "Driver ne paisa wapas kiya"}[k])
        c1, c2 = st.columns(2)
        dv = _pick_or_new(c1, "Driver", sorted(set(driver_names(allf)) | {f["driver"] for f in fleet_safe().values() if f.get("driver")}), ed.get("driver", ""), g + "drv", "driver ka naam")
        tv = all_trucks(rows, allf)
        tr = _pick_or_new(c2, "Truck (zaroori nahi)", tv.values(), tv.get(truck_key(ed.get("truck")), ""), g + "dtruck")
        dbk = driver_book([e for e in allf if e.get("id") != ed.get("id")]).get(_pkey(dv))
        if dv and dbk:
            st.caption(f"{dv} ke paas abhi baaki: ₹ {inr(dbk['baki'])}")
        if not dv:
            err = "Driver ka naam likhein."
        amt = st.number_input("Amount Rs.", min_value=0.0, value=num(ed.get("amount")), step=100.0, key=g + "amt")
        new.update({"kind": "dadv", "dir": di_, "driver": dv, "truck": tr.upper()})
        st.caption("Advance apne aap mein kharcha nahi hai. Driver jab hisab de, to kharcha 'Kaise' = 'Driver ke advance se' chunkar likhein.")
        ph = ""
    else:
        md, got = book["money"], book["got"]
        baki = lambda ks: round(sum(md[_norm_no(k)]["due"] - got[_norm_no(k)] for k in ks if _norm_no(k) in md), 2)
        by = {_norm_no(r["lr_no"]): r for r in rows}
        bills = {str(r["bill"].get("inv_no")): [str(x) for x in (r["bill"].get("lrs") or [r["lr_no"]])] for r in rows if r.get("bill") and r["bill"].get("inv_no")}
        party_of = {str(r["bill"].get("inv_no")): str(r["bill"].get("buyer") or "") for r in rows if r.get("bill")}
        hows = ["Bill ka", "LR ka", "Bina bill / LR (on account)", "Trip Register ka"]
        h0 = 0 if ed.get("bill") else 3 if ed.get("trip") else 1 if ed.get("lrs") else 2 if ed else (0 if bills else 1)
        how = st.radio("Payment kiska aaya", hows, index=h0, horizontal=True, key=g + "how")
        lrs, bill, party, full, trip = [], "", "", 0.0, ""
        if how == hows[0]:
            bo = sorted((b for b in bills if baki(bills[b]) > 0 or b == ed.get("bill")), reverse=True)
            if not bo:
                st.info("Kisi bill ka payment baaki nahi hai."); err = "Bill chunein."
            else:
                bill = st.selectbox("Bill", bo, index=idx(bo, ed.get("bill")), key=g + "bill", format_func=lambda b: f"{b}  |  {party_of.get(b, '')}  |  Baaki ₹ {inr(baki(bills[b]))}")
                lrs, party, full = bills[bill], party_of.get(bill, ""), baki(bills[bill])
        elif how == hows[1]:
            lo = [str(r["lr_no"]) for r in rows if baki([r["lr_no"]]) > 0 or str(r["lr_no"]) in (ed.get("lrs") or [])]
            if not lo:
                st.info("Kisi LR ka payment baaki nahi hai (ya LR mein freight nahi bhara)."); err = "LR chunein."
            else:
                one = st.selectbox("LR", lo, index=idx(lo, (ed.get("lrs") or [""])[0]), key=g + "lr",
                                   format_func=lambda k: f"{k}  |  {fmt_d(by[_norm_no(k)].get('date'))}  |  {by[_norm_no(k)].get('consignee') or ''}  |  Baaki ₹ {inr(baki([k]))}")
                lrs, party, full = [one], str(by[_norm_no(one)].get("consignee") or ""), baki([one])
        elif how == hows[3]:
            tr_ = {i: t for i, t in book["rid"].items() if not t["lrs"] and (t["baki"] > 0 or i == ed.get("trip"))}
            if not tr_:
                st.info("Trip Register mein kisi trip ka payment baaki nahi hai (ya Total Fare nahi bhara)."); err = "Trip chunein."
            else:
                to_ = sorted(tr_, key=lambda i: tr_[i]["date"], reverse=True)
                trip = st.selectbox("Trip", to_, index=idx(to_, ed.get("trip")), key=g + "rtrip",
                                    format_func=lambda i: f"{tr_[i]['date'].strftime('%d-%m-%Y')}  |  {tr_[i]['name']}  |  {tr_[i]['route']}  |  {tr_[i]['reg'][0].get('party', '')}  |  Baaki ₹ {inr(tr_[i]['baki'])}" if i in tr_ else str(i))
                party, full = str(tr_[trip]["reg"][0].get("party") or ""), tr_[trip]["baki"]
        else:
            party = st.text_input("Kis party se", value=ed.get("party", ""), key=g + "party").strip()
            err = err or ("" if party else "Party ka naam likhein.")
            st.caption("Ye paisa Cash Book mein dikhega, kisi truck ya trip ke payment mein nahi judega.")
        amt = st.number_input("Kitna aaya Rs.", min_value=0.0, value=num(ed.get("amount")) if ed else max(full, 0.0), step=100.0, key=g + f"amt_{bill}_{'-'.join(lrs) if not bill else ''}{trip}")
        if (lrs or trip) and amt > full + 0.5:
            st.warning(f"Baaki sirf ₹ {inr(full)} hai, aap ₹ {inr(amt)} likh rahe hain. Jaanch lein.")
        new.update({"kind": "pay", "lrs": lrs, "bill": bill, "party": party, "trip": trip})
        ph = "jaise cheque number, UTR"
    new["note"] = st.text_input("Note", value=ed.get("note", ""), key=g + "note", placeholder=ph).strip()
    new["amount"] = round(amt, 2)
    b1, b2 = st.columns(2)
    if b1.button("💾 Entry badlein" if ed else "💾 Save karein", type="primary", use_container_width=True, key="fin_save_btn"):
        if amt <= 0:
            err = err or "Amount bharein."
        if err:
            st.error(err)
        else:
            try:
                if ed:
                    new.update({"id": ed["id"], "at": ed.get("at", "")})
                fin_save(new); truck_names.clear()
                ss["fin_msg"] = f"{new.get('cat') or KD[new['kind']]}: ₹ {inr(amt)} save ho gaya."
                ss["fin_edit"] = None; ss["fin_gen"] = ss.get("fin_gen", 0) + 1
                st.rerun()
            except Exception as e:
                st.error(f"Save nahi hua: {e}")
    if ed and b2.button("✖️ Badalna chhodein", use_container_width=True, key="fin_cancel"):
        ss["fin_edit"] = None; ss["fin_gen"] = ss.get("fin_gen", 0) + 1; st.rerun()

    st.divider()
    st.markdown("**Purani entries**")
    if not fins:
        st.caption("Abhi koi entry nahi hai."); return
    f1, f2 = st.columns(2)
    months = sorted({str(e.get("date"))[:7] for e in fins}, reverse=True)
    mo = f1.selectbox("Mahina", ["Sab"] + months, index=1, key="fin_lm", format_func=lambda m: m if m == "Sab" else dt.date.fromisoformat(m + "-01").strftime("%B %Y"))
    ty = f2.selectbox("Kya", ["Sab"] + kinds, key="fin_lt")
    show = [e for e in fins if (mo == "Sab" or str(e.get("date")).startswith(mo)) and (ty == "Sab" or KD[e["kind"]] == ty)]
    def line(e):
        if e["kind"] == "dadv":
            return "Driver ne wapas kiya" if e.get("dir") == "back" else "Driver Advance"
        what = e.get("cat", "") if e["kind"] == "exp" else "Payment " + (f"Bill {e['bill']}" if e.get("bill") else "LR " + ", ".join(e.get("lrs") or []) if e.get("lrs") else e.get("party", ""))
        return what
    pick_table(pd.DataFrame([{"Date": fmt_d(e.get("date")), "Kya": line(e), "Truck / Party": e.get("truck") or e.get("party") or "-", "Detail": exp_note(e), "Mode": e.get("mode", ""),
                                "Aaya": inr(num(e["amount"])) if e["kind"] == "pay" or e.get("dir") == "back" else "", "Gaya": inr(num(e["amount"])) if e["kind"] == "exp" or e.get("dir") == "give" else ""} for e in show]), [A_exp(e) for e in show], "fin_tbl")
    st.caption(CLICK)
# ---------- TRIP REGISTER: haath wale register jaisi report (Date, Advance, From, To, Diesel, Expenses, Detention, Motor Parts, Total Fare) ----------
PARTS_CATS = ("Motor Parts", "Repairing & Maintenance", "Tyre Expenses")

def trip_parts(e):
    """Register ki ek trip ka kharcha, alag-alag entries ki tarah."""
    out = [("Diesel", num(e.get("diesel"))), ("Trip Kharcha", num(e.get("expense"))), ("Motor Parts", num(e.get("parts")))]
    if e.get("det_by") == "us":
        out.append(("Detention", num(e.get("detention"))))
    fld = {"Diesel": "diesel", "Trip Kharcha": "expense", "Motor Parts": "parts", "Detention": "detention"}
    return [{"id": e.get("id"), "_part": fld[c], "kind": "exp", "cat": c, "amount": a, "date": e.get("date"), "at": e.get("at"), "truck": e.get("truck", ""), "note": e.get("note", ""),
             "driver": e.get("driver", ""), "mode": ADV if e.get("adv_by") == "driver" and c in (e.get("adv_for") or []) else ""} for c, a in out if a]

def trip_reg_rows(sl):
    out = []
    for t in sl["trips"]:
        regs = t["reg"]; uniq = lambda xs: ", ".join(dict.fromkeys(str(x).strip() for x in xs if str(x or "").strip()))
        s = lambda *cats: round(sum(num(e["amount"]) for e in t["exp"] if e.get("cat") in cats), 2)
        diesel, parts, det_us = s("Diesel"), s(*PARTS_CATS), s("Detention")
        det_in = round(sum(num(e.get("detention")) for e in regs if e.get("det_by") != "us"), 2)
        to = [f"{e.get('to', '')} {e.get('weight', '')}".strip() for e in regs] or [f"{r.get('to', '')} {wtxt(r)}".strip() for r in t["lrs"]]
        out.append({"date": t["date"], "adv": round(sum(num(e.get("advance")) for e in regs) + sum(num(r.get("advance")) for r in t["lrs"]), 2), "truck": t["name"],
                    "frm": uniq([e.get("frm") for e in regs] + [r.get("frm") for r in t["lrs"]]), "to": uniq(to), "diesel": diesel,
                    "exp": round(t["cost"] - diesel - parts - det_us, 2), "det": round(det_in + det_us, 2), "parts": parts, "fare": round(t["income"] - det_in, 2),
                    "party": uniq([e.get("party") for e in regs]) or uniq(r.get("consignee") or r.get("consignor") for r in t["lrs"]), "note": uniq([("Driver " + e["driver"]) if e.get("driver") else "" for e in regs] + [e.get("note") for e in regs]),
                    "profit": t["profit"], "lr": uniq(r["lr_no"] for r in t["lrs"]), "t": t})
    return out

REG_COLS = (("adv", "ADVANCE"), ("diesel", "DIESEL"), ("exp", "EXPENSES"), ("det", "DETENTION"), ("parts", "MOTOR PARTS"), ("fare", "TOTAL FARE"))

def reg_num(x):
    """17000 -> 17,000 (paise hon to hi .00)"""
    s = inr(x)
    return s[:-3] if s.endswith(".00") else s

def _swastik(c, x, y, r):
    c.saveState(); c.setLineWidth(r * .3); c.setLineCap(2)
    for a, b, p, q in ((-1, 0, 1, 0), (0, -1, 0, 1), (0, 1, 1, 1), (1, 0, 1, -1), (0, -1, -1, -1), (-1, 0, -1, 1)):
        c.line(x + a * r, y + b * r, x + p * r, y + q * r)
    for a, b in ((.5, .5), (.5, -.5), (-.5, .5), (-.5, -.5)):
        c.circle(x + a * r, y + b * r, r * .11, stroke=0, fill=1)
    c.restoreState()

def trip_reg_pdf(rows, truck, period):
    """Register ke page jaisa A4 landscape. truck khaali = saare truck (FROM mein truck number)."""
    from xml.sax.saxutils import escape
    from reportlab.platypus import SimpleDocTemplate, Table, TableStyle, Paragraph
    from reportlab.lib.styles import ParagraphStyle
    from reportlab.lib import colors
    P = lambda s, sz=10, b=False, al=1: Paragraph(escape(str(s or "")).replace("\n", "<br/>"), ParagraphStyle("x", fontName="Helvetica-Bold" if b else "Helvetica", fontSize=sz, leading=sz * 1.2, alignment=al))
    W_ = [62, 62, 104, 158, 64, 66, 72, 66, 132]
    data = [[P(h, 9, True) for h in ("DATE", "ADVANCE", "FROM", "TO", "DIESEL", "EXPENSES", "DETENTION", "MOTOR PARTS", "TOTAL FARE")]]
    m = lambda v: P(reg_num(v)) if v else ""
    st_ = [("GRID", (0, 0), (-1, -1), .9, colors.black), ("VALIGN", (0, 0), (-1, -1), "MIDDLE"), ("LEFTPADDING", (0, 0), (-1, -1), 3), ("RIGHTPADDING", (0, 0), (-1, -1), 3),
           ("TOPPADDING", (0, 1), (-1, -2), 9), ("BOTTOMPADDING", (0, 1), (-1, -2), 11)]
    for i, r in enumerate(rows, 1):
        frm = (r["frm"] or r["truck"]) if truck else "\n".join(x for x in (r["truck"], r["frm"]) if x)
        fare = "\n".join(x for x in (reg_num(r["fare"]) if r["fare"] else "", r["party"]) if x)
        det, prt = m(r["det"]), m(r["parts"])
        if r["note"] and not r["det"] and not r["parts"]:   # register ki tarah: note dono khaali khanon mein
            det = P(r["note"], 8.5); st_.append(("SPAN", (6, i), (7, i)))
        elif r["note"]:
            fare = "\n".join(x for x in (fare, r["note"]) if x)
        data.append([P(r["date"].strftime("%d/%m/%y")), m(r["adv"]), P(frm), P(r["to"]), m(r["diesel"]), m(r["exp"]), det, prt, P(fare, 9)])
    data += [[""] * 9 for _ in range(max(0, 11 - len(rows)))]
    tot = lambda k: P(reg_num(sum(r[k] for r in rows)), 10, True)
    data.append([P("TOTAL", 10, True), tot("adv"), P(f"{len(rows)} trip", 10, True), "", tot("diesel"), tot("exp"), tot("det"), tot("parts"), tot("fare")])
    st_.append(("BACKGROUND", (0, len(data) - 1), (-1, -1), colors.HexColor("#ECECEC")))
    buf = io.BytesIO(); title = cfg("REG_TITLE", "JAI BABA KI").upper()
    def page(c, d_):
        c.saveState(); c.setLineWidth(.9); c.rect(28, 509, 786, 64)
        c.setFont("Helvetica-Bold", 20); w = c.stringWidth(title, "Helvetica-Bold", 20); c.drawCentredString(421, 547, title); c.line(421 - w / 2, 543, 421 + w / 2, 543)
        _swastik(c, 421 - w / 2 - 24, 554, 8); _swastik(c, 421 + w / 2 + 24, 554, 8)
        c.setFont("Helvetica", 17); c.drawCentredString(421, 519, truck or "ALL TRUCKS")
        c.setFont("Helvetica", 8); c.drawRightString(808, 515, period); c.drawString(34, 515, cfg("COMPANY_NAME").upper()); c.drawRightString(814, 14, f"Page {d_.page}")
        c.restoreState()
    t = Table(data, colWidths=W_, rowHeights=[30] + [None if i < len(rows) else 34 for i in range(len(data) - 2)] + [28], repeatRows=1, style=TableStyle(st_))
    SimpleDocTemplate(buf, pagesize=landscape(A4), leftMargin=22, rightMargin=22, topMargin=80, bottomMargin=20, title=f"Trip Register {truck or 'All'}").build([t], onFirstPage=page, onLaterPages=page)
    return buf.getvalue()

def trip_reg_xlsx(rows, truck, period):
    from openpyxl import Workbook
    from openpyxl.styles import Font, Alignment, PatternFill, Border, Side
    s = Side(style="thin", color="000000"); box = Border(left=s, right=s, top=s, bottom=s)
    wb = Workbook(); ws = wb.active; ws.title = "Trip Register"
    heads = ["DATE", "ADVANCE", "TRUCK NO.", "FROM", "TO", "DIESEL", "EXPENSES", "DETENTION", "MOTOR PARTS", "TOTAL FARE", "PARTY", "NOTE"]
    for i, w in enumerate([12, 12, 15, 16, 26, 12, 12, 13, 13, 14, 24, 28]):
        ws.column_dimensions[chr(65 + i)].width = w
    for r, (v, z) in enumerate(((f"卐  {cfg('REG_TITLE', 'JAI BABA KI').upper()}  卐", 18), (truck or "ALL TRUCKS", 14), (f"{cfg('COMPANY_NAME').upper()}   |   {period}", 9)), 1):
        ws.merge_cells(start_row=r, start_column=1, end_row=r, end_column=12)
        x = ws.cell(r, 1, v); x.data_type = "s"; x.font = Font(name="Arial", size=z, bold=r == 1); x.alignment = Alignment(horizontal="center", vertical="center"); ws.row_dimensions[r].height = z * 1.6
    def put(n, vals, bold=False, fill=None):
        for k, v in enumerate(vals, 1):
            x = ws.cell(n, k, v); x.border = box; x.font = Font(name="Arial", size=10, bold=bold); x.alignment = Alignment(horizontal="center", vertical="center", wrap_text=True)
            if isinstance(v, str) and not (bold and v.startswith("=SUM(")): x.data_type = "s"
            if k == 1: x.number_format = "dd/mm/yy"
            if k in (2, 6, 7, 8, 9, 10): x.number_format = "#,##0.00"
            if fill: x.fill = PatternFill("solid", fgColor=fill)
    put(4, heads, True, "E0E0E0"); n = 5
    for r in rows:
        put(n, [r["date"], r["adv"] or None, r["truck"], r["frm"], r["to"], r["diesel"] or None, r["exp"] or None, r["det"] or None, r["parts"] or None, r["fare"] or None, r["party"], r["note"]]); n += 1
    put(n, ["TOTAL"] + [f"=SUM({c}5:{c}{max(n - 1, 5)})" if c in "BFGHIJ" else None for c in "BCDEFGHIJKL"], True, "E0E0E0")
    ws.freeze_panes = "A5"; ws.page_setup.orientation = "landscape"; ws.page_setup.paperSize = ws.PAPERSIZE_A4
    ws.page_setup.fitToWidth = 1; ws.page_setup.fitToHeight = 0; ws.sheet_properties.pageSetUpPr.fitToPage = True; ws.print_title_rows = "4:4"
    buf = io.BytesIO(); wb.save(buf)
    return buf.getvalue()

def _pick_or_new(box, label, opts, cur, key, ph=""):
    """Dropdown + naya likhne ka khana."""
    NEW = "➕ Naya likhein"; opts = sorted(dict.fromkeys(str(o).strip() for o in opts if str(o or "").strip()))
    if cur and cur not in opts:
        opts.append(cur)
    o = [""] + opts + [NEW]
    v = box.selectbox(label, o, index=o.index(cur) if cur in o else 0, key=key, format_func=lambda x: x or "— chunein —")
    return box.text_input(label + " (naya)", key=key + "_n", placeholder=ph).strip() if v == NEW else v

def _trip_form(rows, fins, ed, pre):
    ss = st.session_state
    g = f"tr{ss.get('treg_gen', 0)}_"; cur = ed or pre
    trips_ = [e for e in fins if e.get("kind") == "trip"]
    c1, c2 = st.columns(2)
    day = c1.date_input("Date", value=_edate(cur) or dt.date.today(), format="DD-MM-YYYY", key=g + "date")
    fleet = fleet_safe(); tn = all_trucks(rows, fins, fleet)
    truck = _pick_or_new(c2, "Truck No.", tn.values(), tn.get(truck_key(cur.get("truck")), ""), g + "truck", "jaise SK08D0896").upper()
    # usi truck ki LR ho to jod do, taaki bhada do baar na gina jaaye
    lrt = [t for t in fin_book(rows, [])["trips"] if truck_key(truck) and t["truck"] == truck_key(truck)]
    lab = {str(t["lrs"][0]["lr_no"]): f"{t['date'].strftime('%d-%m-%Y')}  {t['route']}  (LR {', '.join(str(r['lr_no']) for r in t['lrs'])})" for t in lrt}
    keys = [""] + sorted(lab, key=lambda k: lab[k])
    find = lambda no: next((str(t["lrs"][0]["lr_no"]) for t in lrt if _norm_no(no) in [_norm_no(r["lr_no"]) for r in t["lrs"]]), "")
    link = find(cur["trip_lr"]) if cur.get("trip_lr") else "" if ed else next((str(t["lrs"][0]["lr_no"]) for t in lrt if t["date"] == day), "")
    lk = st.selectbox("Is trip ki LR", keys, index=keys.index(link), key=g + f"lk_{truck_key(truck)}_{day}", format_func=lambda k: lab.get(k, "Is trip ki LR software mein nahi hai")) if lrt else ""
    lt = next((t for t in lrt if str(t["lrs"][0]["lr_no"]) == lk), None) if lk else None
    r0 = lt["lrs"][0] if lt else {}
    try:
        places = place_names()
    except Exception:
        places = []
    c1, c2, c3 = st.columns([2, 2, 1])
    s_ = g + (f"{lk}_" if lk else "")
    frm = _pick_or_new(c1, "From", places + [e.get("frm") for e in trips_], cur.get("frm") or str(r0.get("frm") or ""), s_ + "frm", "jaise Siliguri")
    to = _pick_or_new(c2, "To", places + [e.get("to") for e in trips_], cur.get("to") or str(r0.get("to") or ""), s_ + "to", "jaise Gangtok")
    wt = c3.text_input("Weight", value=cur.get("weight") or (wtxt(r0) if r0 else ""), key=s_ + "wt", placeholder="16T").strip()
    n = lambda box, lb, k: box.number_input(lb, min_value=0.0, value=num(cur.get(k)), step=100.0, key=g + k)
    c1, c2 = st.columns(2)
    adv = n(c1, "Advance Rs.", "advance")
    ab = c2.radio("Advance kaisa", ["party", "driver"], index=1 if cur.get("adv_by") == "driver" else 0, horizontal=True, key=g + "ab",
                  format_func=lambda k: {"party": "Party se mila", "driver": "Driver ko diya"}[k])
    drv, afor = "", []
    if ab == "driver":
        c1, c2 = st.columns(2)
        drv = _pick_or_new(c1, "Driver", sorted(set(driver_names(fins)) | {f["driver"] for f in fleet.values() if f.get("driver")}), cur.get("driver") or ("" if ed else fleet.get(truck_key(truck), {}).get("driver", "")), g + "drv" + ("" if ed else truck_key(truck)), "driver ka naam")
        afor = c2.multiselect("Is advance se kya kharcha hua", ["Diesel", "Trip Kharcha", "Motor Parts"], default=cur.get("adv_for") if ed else ["Trip Kharcha"], key=g + "afor", format_func=lambda x: {"Trip Kharcha": "Expenses"}.get(x, x))
    c1, c2, c3 = st.columns(3)
    di, ex, pa = n(c1, "Diesel Rs.", "diesel"), n(c2, "Expenses Rs.", "expense"), n(c3, "Motor Parts Rs.", "parts")
    c1, c2 = st.columns(2)
    de = n(c1, "Detention Rs.", "detention")
    db_ = c2.radio("Detention kaisa", ["party", "us"], index=1 if cur.get("det_by") == "us" else 0, horizontal=True, key=g + "db",
                   format_func=lambda k: {"party": "Party se milega", "us": "Humne diya"}[k])
    c1, c2 = st.columns(2)
    lr_inc = lt["income"] if lt else 0
    fare = n(c1, "Total Fare Rs.", "fare")
    if lr_inc:
        c1.caption(f"Bhada LR se ₹ {inr(lr_inc)} aa raha hai, yahan likha Fare nahi gina jaayega.")
    if lt and sum(num(r.get("advance")) for r in lt["lrs"]):
        st.caption(f"LR mein pehle se Advance ₹ {inr(sum(num(r.get('advance')) for r in lt['lrs']))} hai. Wahi rakam upar dobara na likhein.")
    try:
        pn = party_names()
    except Exception:
        pn = []
    party = _pick_or_new(c2, "Party", list(pn) + [e.get("party") for e in trips_], cur.get("party") or str(r0.get("consignee") or ""), s_ + "party", "jaise Kapil Bhaijee")
    note = st.text_input("Note", value=cur.get("note", ""), key=g + "note", placeholder="jaise driver ka naam").strip()
    b1, b2 = st.columns(2)
    if b1.button("💾 Trip badlein" if ed else "💾 Trip save karein", type="primary", use_container_width=True, key="treg_save"):
        if not truck_key(truck):
            st.error("Truck number chunein.")
        elif not to and not lk:
            st.error("Kahan gaya (To) likhein.")
        elif ab == "driver" and adv and not drv:
            st.error("Advance kis driver ko diya, naam likhein.")
        else:
            e = {"kind": "trip", "date": str(day), "truck": truck, "trip_lr": lk, "frm": frm, "to": to, "weight": wt, "advance": adv, "adv_by": ab, "diesel": di, "expense": ex,
                 "parts": pa, "detention": de, "det_by": db_, "fare": fare, "party": party, "note": note, "driver": drv, "adv_for": afor}
            if ed:
                e.update({"id": ed["id"], "at": ed.get("at", "")})
            try:
                fin_save(e); ss["treg_msg"] = f"Trip save ho gayi: {truck}, {to or lk}, {day.strftime('%d-%m-%Y')}"
                ss["treg_edit"] = ss["treg_pre"] = None; ss["treg_gen"] = ss.get("treg_gen", 0) + 1; st.rerun()
            except Exception as x:
                st.error(f"Save nahi hua: {x}")
    if (ed or pre) and b2.button("✖️ Chhodein", use_container_width=True, key="treg_cancel"):
        ss["treg_edit"] = ss["treg_pre"] = None; ss["treg_gen"] = ss.get("treg_gen", 0) + 1; st.rerun()

def trip_reg_page():
    ss = st.session_state
    st.subheader("📋 Trip Register")
    st.caption("Haath wale register jaisi report. LR se bani trip apne aap aati hai, jiski LR nahi hai wo yahan likhein.")
    if ss.get("treg_msg"):
        st.success(ss.pop("treg_msg"))
    got_ = _fin_load()
    if not got_:
        return
    rows, fins = got_
    ed = next((e for e in fins if e["id"] == ss.get("treg_edit")), None) or {}
    pre = {} if ed else (ss.get("treg_pre") or {})
    with st.expander("✏️ Trip badlein" if ed else "➕ Nayi trip likhein", expanded=bool(ed or pre) or not any(e.get("kind") == "trip" for e in fins)):
        _trip_form(rows, fins, ed, pre)
    p = period_pick("tg_")
    if not p:
        return
    a, z = p; book = fin_book(rows, fins)
    tn = {}
    for t in book["trips"]:
        if t["truck"]:
            tn.setdefault(t["truck"], t["name"])
    tk = st.selectbox("Truck", [""] + sorted(tn), key="tg_truck", format_func=lambda k: tn.get(k, "Saare truck"))
    sl = fin_slice(book, a, z, tk or None); rg = trip_reg_rows(sl)
    period = f"{a.strftime('%d-%m-%Y')} to {z.strftime('%d-%m-%Y')}"
    if not rg:
        st.info("Is samay mein koi trip nahi hai."); return
    df = pd.DataFrame([{"Date": r["date"].strftime("%d/%m/%y"), "Advance": reg_num(r["adv"]) if r["adv"] else "", "Truck": r["truck"], "From": r["frm"], "To": r["to"], "Diesel": reg_num(r["diesel"]) if r["diesel"] else "",
                        "Expenses": reg_num(r["exp"]) if r["exp"] else "", "Detention": reg_num(r["det"]) if r["det"] else "", "Motor Parts": reg_num(r["parts"]) if r["parts"] else "",
                        "Total Fare": reg_num(r["fare"]) if r["fare"] else "", "Party": r["party"], "Note": r["note"], "LR": r["lr"], "Profit": reg_num(r["profit"]) if r["fare"] else ""} for r in rg])
    acts = [A_trip(r["t"]) for r in rg]
    d_, cc_, sig_ = act_cols(df, acts, f"tg_tbl{ss.get('treg_gen', 0)}")
    ev = st.dataframe(d_, hide_index=True, use_container_width=True, on_select="rerun", selection_mode="single-row", column_config=cc_, key=sig_)
    st.markdown("**Total:** " + "  |  ".join(f"{h.title()} ₹ {reg_num(sum(r[k] for r in rg))}" for k, h in REG_COLS))
    if any(not r["fare"] for r in rg):
        st.caption("Jis trip mein Total Fare nahi likha, uska profit yahan khaali hai, aur Dashboard mein sirf kharcha ginne se nuksaan dikhega. Fare pata chalne par trip badal kar bhar dein.")
    sel = [i for i in (ev.selection.rows if ev is not None else []) if i < len(rg)]
    st.caption(CLICK + " LR se bani trip delete karne par uski LR bhi hatti hai.")
    if sel:
        r = rg[sel[0]]
        if not r["t"]["reg"]:
            st.info(f"Ye trip LR {r['lr']} se bani hai. Diesel, kharcha ya detention jodna ho to ye button dabayein.")
            if st.button("➕ Is trip ka kharcha likhein", key="treg_add", use_container_width=True):
                ss["treg_pre"] = {"date": str(r["date"]), "truck": r["truck"], "trip_lr": str(r["t"]["lrs"][0]["lr_no"])}; ss["treg_edit"] = None
                ss["treg_gen"] = ss.get("treg_gen", 0) + 1; st.rerun()
        if not HAS_BTN:
            _row_btns(acts[sel[0]], "treg")
    pdf = trip_reg_pdf(rg, tn.get(tk, ""), period); fn = f"Trip_Register_{tk or 'All'}_{a:%d-%m-%Y}_to_{z:%d-%m-%Y}"
    c1, c2 = st.columns(2)
    c1.download_button("📄 Register PDF", pdf, file_name=fn + ".pdf", mime="application/pdf", type="primary", use_container_width=True)
    c2.download_button("📥 Register Excel", trip_reg_xlsx(rg, tn.get(tk, ""), period), file_name=fn + ".xlsx", mime="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet", use_container_width=True)
    print_button(pdf, "🖨️ Register Print", "ptg")

# ---------- MERI GAADIYAN: apni saari gaadiyan aur unke driver ----------
FLEET_KEY = "__FLEET__"

def fleet_get():
    """{truck key: {name, driver}}. Network error upar jaata hai - warna save par purani list mit jaati."""
    raw = kv_get(FLEET_KEY)
    return json.loads(raw) if raw else {}

def fleet_safe():
    try:
        return fleet_get()
    except Exception:
        return {}

def all_trucks(rows, fins, fleet=None):
    """{key: number} - LR, hisab aur Meri Gaadiyan, teeno ke truck."""
    out = {k: f.get("name") or k for k, f in (fleet_safe() if fleet is None else fleet).items()}
    for x in [r.get("truck") for r in rows] + [e.get("truck") for e in fins]:
        if truck_key(x):
            out.setdefault(truck_key(x), str(x).strip().upper())
    return out

def _fl_edit_cb(k):
    st.session_state["fl_pick"] = k

def fleet_page():
    ss = st.session_state
    st.subheader("🚚 Meri Gaadiyan")
    st.caption("Yahan jodi gaadi Dashboard aur har Truck dropdown mein dikhegi, chahe uski LR na bani ho. EMI: '📈 Dashboard / Hisab > EMI / Loan'.")
    if ss.get("fl_msg"):
        st.success(ss.pop("fl_msg"))
    got_ = _fin_load()
    if not got_:
        return
    rows, fins = got_
    try:
        fleet = fleet_get()
    except Exception as e:
        st.error(f"Gaadiyan nahi mil payi: {e}"); return
    def save(f, msg):
        try:
            kv_set(FLEET_KEY, json.dumps(f, ensure_ascii=False))
        except Exception as e:
            st.error(f"Save nahi hua: {e}"); return
        truck_names.clear(); ss["fl_msg"] = msg; ss["fl_gen"] = ss.get("fl_gen", 0) + 1; st.rerun()
    g = f"fl{ss.get('fl_gen', 0)}_"
    with st.expander("➕ Gaadiyan jodein (sab ek saath bhi)", expanded=not fleet):
        extra = [n for k, n in sorted(all_trucks(rows, fins, {}).items()) if k not in fleet]
        frm = st.multiselect("LR / hisab mein aayi gaadiyan", extra, key=g + "from", placeholder="Apni gaadiyan chunein") if extra else []
        txt = st.text_area("Ya gaadi number likhein, har line mein ek", key=g + "txt", placeholder="SK08D0896\nSK08D0824")
        if st.button("Jodein", type="primary", key="fl_add"):
            f = dict(fleet)
            for x in list(frm) + re.split(r"[\n,;]+", txt):
                if truck_key(x) and truck_key(x) not in f:
                    f[truck_key(x)] = {"name": x.strip().upper(), "driver": ""}
            if len(f) == len(fleet):
                st.error("Koi nayi gaadi nahi mili. Number likhein ya chunein.")
            else:
                save(f, f"{len(f) - len(fleet)} gaadi jud gayi. Kul {len(f)}.")
    if not fleet:
        return
    st.markdown(f"**Kul {len(fleet)} gaadi**")
    pick_table(pd.DataFrame([{"Gaadi": f.get("name"), "Driver": f.get("driver", ""), "LR": sum(1 for r in rows if truck_key(r.get("truck")) == k)} for k, f in sorted(fleet.items())]), [{"e": (_fl_edit_cb, (k,)), "d": ("fleet", k)} for k in sorted(fleet)], "fl_tbl")
    st.caption(CLICK)
    k = st.selectbox("Gaadi chunein (driver badalne ke liye)", sorted(fleet), key="fl_pick", format_func=lambda k: fleet.get(k, {}).get("name", k))
    if k not in fleet:
        return
    f = fleet[k]
    drv = _pick_or_new(st, "Driver", driver_names(fins), f.get("driver", ""), g + k + "drv", "driver ka naam")
    if st.button("💾 Driver save karein", type="primary", use_container_width=True, key="fl_save"):
        save({**fleet, k: {**f, "driver": drv}}, f"{f.get('name', k)} save ho gayi.")

def _bars(ta):
    """Gaadi-wise net profit: fayda neela, nuksaan laal. Neeche table bhi hai."""
    import altair as alt
    df = pd.DataFrame([{"Gaadi": g["n"], "Net Profit": g["profit"], "Income": g["income"], "Expenses": g["exp"], "Hisab": "Loss" if g["profit"] < 0 else "Profit"} for g in ta])
    st.altair_chart(alt.Chart(df).mark_bar(cornerRadiusEnd=4, height=16).encode(
        x=alt.X("Net Profit:Q", title="Net Profit (Rs)", axis=alt.Axis(format="~s")), y=alt.Y("Gaadi:N", sort="-x", title=None, axis=alt.Axis(labelLimit=160)),
        color=alt.Color("Hisab:N", scale=alt.Scale(domain=["Profit", "Loss"], range=["#2a78d6", "#d03b3b"]), legend=alt.Legend(title=None, orient="top")),
        tooltip=["Gaadi"] + [alt.Tooltip(c + ":Q", format=",.2f") for c in ("Income", "Expenses", "Net Profit")]).properties(height=max(90, 28 * len(df) + 60)), use_container_width=True)

# ---------- HISAB REPORT: Dashboard, Monthly P&L, Party Payment, Driver Advance, EMI / Loan ----------
def _add_months(d, k):
    m = d.month - 1 + k; y = d.year + m // 12; m = m % 12 + 1
    last = (dt.date(y + (m == 12), m % 12 + 1, 1) - dt.timedelta(days=1)).day
    return dt.date(y, m, min(d.day, last))

def truck_agg(sl, fleet=None):
    """[{name, trips, income, got, baki, exp, profit}] - sabse zyada kamai pehle; office ka kharcha aakhir mein."""
    tr = {}
    new = lambda n: {"n": n, "trips": 0, "income": 0.0, "got": 0.0, "baki": 0.0, "exp": 0.0}
    for t in sl["trips"]:
        g = tr.setdefault(t["truck"], new(t["name"] or "(truck nahi likha)"))
        g["trips"] += 1; g["income"] += t["income"]; g["got"] += t["got"]; g["baki"] += t["baki"]; g["exp"] += t["cost"]
    for e in sl["loose"]:
        k = truck_key(e.get("truck")) or "~"
        g = tr.setdefault(k, new(str(e.get("truck") or "").upper() or "Office / staff (bina truck)")); g["exp"] += num(e["amount"])
    for k, f in (fleet or {}).items():   # Meri Gaadiyan: kaam na hua ho to bhi dikhe
        tr.setdefault(k, new(f.get("name") or k))
    for k, g in tr.items():
        g["k"] = k; g["profit"] = round(g["income"] - g["exp"], 2)
    return sorted(tr.values(), key=lambda g: (g["k"] == "~", -g["profit"]))

def month_rows(book, a, z):
    out, m = [], a.replace(day=1)
    while m <= z:
        e = _add_months(m, 1) - dt.timedelta(days=1)
        s = fin_slice(book, max(a, m), min(z, e))
        if m <= dt.date.today() or s["sum"]["income"] or s["sum"]["exp"]:
            out.append({"m": m, "trips": len(s["trips"]), "income": s["sum"]["income"], "exp": s["sum"]["exp"], "profit": s["sum"]["profit"]})
        m = _add_months(m, 1)
    return out

def party_book(rows, fins, book):
    """{party: {name, due, got, items:[{date, ref, due, got}]}} - shuru se aaj tak."""
    P, md, got = {}, book["money"], book["got"]
    def add(name, date, ref, due, g):
        if not due and not g:
            return
        name = re.sub(r"\s+", " ", str(name or "")).strip() or "(naam nahi likha)"
        p = P.setdefault(_pkey(name), {"name": name, "due": 0.0, "got": 0.0, "items": {}})
        it = p["items"].setdefault(ref, {"date": date, "ref": ref, "due": 0.0, "got": 0.0})
        it["due"] = round(it["due"] + due, 2); it["got"] = round(it["got"] + g, 2)
        p["due"] = round(p["due"] + due, 2); p["got"] = round(p["got"] + g, 2)
    for r in sorted(rows, key=lambda r: str(r.get("date"))):
        k = _norm_no(r["lr_no"]); m = md[k]
        add(m["party"], _lr_date(r), f"Bill {m['bill']}" if m["bill"] else f"LR {r['lr_no']}", m["due"], got[k])
    for t in book["trips"]:
        if t["lrs"]:
            k = _norm_no(t["lrs"][0]["lr_no"])
            add(md[k]["party"], t["date"], f"Trip Register: LR {t['lrs'][0]['lr_no']}", t["xi"], t["xg"])
        else:
            add(t["reg"][0].get("party"), t["date"], f"Trip {t['date']:%d-%m-%y} {t['name']} {t['route']}", t["xi"], t["xg"])
    for e in fins:   # on account, ya jiski LR / trip ab nahi hai
        if e.get("kind") == "pay" and not any(_norm_no(x) in md for x in e.get("lrs") or []) and e.get("trip") not in book["rid"]:
            add(e.get("party"), _edate(e), "On account", 0.0, num(e["amount"]))
    for p in P.values():
        p["baki"] = round(p["due"] - p["got"], 2); p["items"] = sorted(p["items"].values(), key=lambda i: str(i["date"]))
    return P

def driver_names(fins):
    s = {}
    for e in fins:
        for n in (e.get("driver"), e.get("person") if e.get("cat") == "Driver Salary" else ""):
            if str(n or "").strip():
                s.setdefault(_pkey(n), str(n).strip())
    return sorted(s.values())

def driver_book(fins):
    """{driver: {name, given, spent, salary, back, baki, items}} - baaki = advance - kharcha - salary - wapas"""
    D = {}
    def add(name, date, what, **k):   # e = bahar wale loop ki entry
        name = str(name or "").strip() or "(naam nahi likha)"
        d = D.setdefault(_pkey(name), {"name": name, "given": 0.0, "spent": 0.0, "salary": 0.0, "back": 0.0, "items": []})
        for f, v in k.items():
            d[f] = round(d[f] + v, 2)
        d["items"].append({"src": x if e.get("kind") == "trip" and x else e, "date": date, "what": what, "given": 0.0, "spent": 0.0, "salary": 0.0, "back": 0.0, **k})
    for e in sorted(fins, key=lambda e: (str(e.get("date")), str(e.get("at")))):
        d = _edate(e); x = None
        if e.get("kind") == "dadv":
            back = e.get("dir") == "back"
            add(e.get("driver"), d, " | ".join(x for x in ("Wapas kiya" if back else "Advance diya", e.get("truck"), e.get("mode"), e.get("note")) if x), **{"back" if back else "given": num(e["amount"])})
        elif e.get("kind") == "exp" and e.get("mode") == ADV:
            sal = e.get("cat") == "Driver Salary"
            add(e.get("driver"), d, " | ".join(x for x in (e.get("cat"), ("mahina " + e["month"]) if e.get("month") else "", e.get("truck"), e.get("note")) if x), **{"salary" if sal else "spent": num(e["amount"])})
        elif e.get("kind") == "trip" and e.get("adv_by") == "driver":
            w = f"Trip {e.get('truck', '')} {e.get('to', '')}"
            if num(e.get("advance")):
                x = {"id": e["id"], "_part": "advance"}; add(e.get("driver"), d, w + " | Advance", given=num(e["advance"]))
            for x in trip_parts(e):
                if x["mode"] == ADV:
                    add(e.get("driver"), d, w + " | " + x["cat"], spent=num(x["amount"]))
    for d in D.values():
        d["baki"] = round(d["given"] - d["spent"] - d["salary"] - d["back"], 2); b = 0.0
        for i in d["items"]:
            b = round(b + i["given"] - i["spent"] - i["salary"] - i["back"], 2); i["bal"] = b
    return D

def loans_of(fins, tk):
    return [e for e in fins if e.get("kind") == "loan" and truck_key(e.get("truck")) == tk]

def loan_rows(fins, today=None):
    today = today or dt.date.today(); out = []
    for l in sorted((e for e in fins if e.get("kind") == "loan"), key=lambda e: (truck_key(e.get("truck")), str(e.get("date")))):
        emi, n, first = num(l.get("emi")), int(num(l.get("n"))), _edate(l)
        only = len(loans_of(fins, truck_key(l.get("truck")))) == 1
        pays = [e for e in fins if e.get("kind") == "exp" and e.get("cat") == "EMI" and (e.get("loan") == l["id"] or (not e.get("loan") and only and truck_key(e.get("truck")) == truck_key(l.get("truck"))))]
        paid = round(int(num(l.get("paid0"))) * emi + sum(num(e["amount"]) for e in pays), 2)
        cnt = min(n, int(paid / emi + 1e-6)) if emi else 0
        due_n = sum(1 for k in range(n) if _add_months(first, k) <= today)
        out.append({"l": l, "truck": str(l.get("truck") or ""), "bank": l.get("bank", ""), "emi": emi, "n": n, "cnt": cnt, "total": round(emi * n, 2), "paid": paid, "left": round(max(emi * n - paid, 0), 2),
                    "left_n": n - cnt, "next": _add_months(first, cnt) if cnt < n else None, "over": round(max(due_n * emi - paid, 0), 2), "end": _add_months(first, n - 1) if n else None, "pays": pays})
    return out

def rep_pdf(title, period, blocks, metrics=()):
    """Seedhi report PDF. blocks = [(heading, heads, widths, rows, total row ya None)]; rakam pehle se text mein."""
    from xml.sax.saxutils import escape
    from reportlab.platypus import SimpleDocTemplate, Table, TableStyle, Paragraph, Spacer
    from reportlab.lib.styles import ParagraphStyle
    from reportlab.lib import colors
    P = lambda s, sz=8.5, b=False, al=0, col=colors.black: Paragraph(escape(str("" if s is None else s)).replace("→", "-").replace("₹", "Rs").replace("\u200b", ""), ParagraphStyle("x", fontName="Helvetica-Bold" if b else "Helvetica", fontSize=sz, leading=sz * 1.25, alignment=al, textColor=col))
    dark, light = colors.HexColor("#343A40"), colors.HexColor("#E9ECEF")
    el = [Paragraph(escape(cfg("COMPANY_NAME").upper()), ParagraphStyle("c", fontName=SLAB, fontSize=20, leading=25, alignment=1)), P(f"GSTIN: {cfg('GSTIN')}   |   Mob: {cfg('MOBILES')}", 8.5, al=1), Spacer(1, 6),
          Table([[P(title.upper(), 13, True), P(period, 10, True, 2)]], colWidths=[500, 286], style=[("BOX", (0, 0), (-1, -1), .8, colors.black), ("BACKGROUND", (0, 0), (-1, -1), light), ("VALIGN", (0, 0), (-1, -1), "MIDDLE"), ("BOTTOMPADDING", (0, 0), (-1, -1), 6)]), Spacer(1, 8)]
    if metrics:
        w = 786 / len(metrics)
        el += [Table([[P(k, 9, al=1) for k, _ in metrics], [P(v, 13, True, 1) for _, v in metrics]], colWidths=[w] * len(metrics), style=[("GRID", (0, 0), (-1, -1), .5, colors.grey), ("LINEBELOW", (0, 0), (-1, 0), .5, colors.white), ("BOTTOMPADDING", (0, 1), (-1, 1), 7)]), Spacer(1, 10)]
    isn = lambda s: bool(re.fullmatch(r"-?[\d,]+(\.\d+)?", str(s)))
    for head, hs, ws, rows, tot in blocks:
        k = 786 / sum(ws)
        if head:
            el += [P(head, 11, True), Spacer(1, 4)]
        data = [[P(h, 8.5, True, 1, colors.white) for h in hs]] + [[P(v, al=2 if isn(v) else 0) for v in r] for r in rows] + ([[P(v, 9, True, 2 if isn(v) else 0) for v in tot]] if tot else [])
        st_ = [("GRID", (0, 0), (-1, -1), .4, colors.grey), ("BACKGROUND", (0, 0), (-1, 0), dark), ("VALIGN", (0, 0), (-1, -1), "MIDDLE"), ("LEFTPADDING", (0, 0), (-1, -1), 4), ("RIGHTPADDING", (0, 0), (-1, -1), 4)]
        if tot:
            st_.append(("BACKGROUND", (0, -1), (-1, -1), light))
        el += [Table(data, colWidths=[w * k for w in ws], repeatRows=1, style=TableStyle(st_)), Spacer(1, 12)]
    buf = io.BytesIO()
    def foot(c_, d_):
        c_.setFont("Helvetica", 7); c_.drawRightString(814, 14, f"Page {d_.page}")
    SimpleDocTemplate(buf, pagesize=landscape(A4), leftMargin=28, rightMargin=28, topMargin=22, bottomMargin=26, title=title).build(el, onFirstPage=foot, onLaterPages=foot)
    return buf.getvalue()

def hisab_blocks(rows, fins, a, z):
    """Har report ka data ek jagah: screen, PDF aur Excel teeno isi se."""
    book = fin_book(rows, fins); sl = fin_slice(book, a, z); s = sl["sum"]; S2 = lambda xs, k: round(sum(x[k] for x in xs), 2)
    ta, mo = truck_agg(sl, fleet_safe()), month_rows(book, a, z)
    pb = sorted(party_book(rows, fins, book).values(), key=lambda p: -p["baki"]); db_ = sorted(driver_book(fins).values(), key=lambda d: -d["baki"]); ln = loan_rows(fins)
    d_ = lambda d: d.strftime("%d-%m-%Y") if d else "-"
    B = {}
    B["truck"] = (["Truck", "Trips", "Income", "Payment aaya", "Baaki", "Expenses", "Net Profit", "Status"], [26, 8, 15, 15, 15, 15, 15, 10],
                  [[g["n"], g["trips"], g["income"], g["got"], g["baki"], g["exp"], g["profit"], "Kharcha" if g["k"] == "~" else "Profit" if g["profit"] > 0 else "Loss" if g["profit"] < 0 else "-"] for g in ta],
                  ["TOTAL", S2(ta, "trips"), S2(ta, "income"), S2(ta, "got"), S2(ta, "baki"), S2(ta, "exp"), S2(ta, "profit"), ""], {3, 4, 5, 6, 7})
    B["month"] = (["Mahina", "Trips", "Total Income", "Total Expenses", "Net Profit", "Status"], [24, 10, 20, 20, 20, 12],
                  [[m["m"].strftime("%B %Y"), m["trips"], m["income"], m["exp"], m["profit"], "Profit" if m["profit"] > 0 else "Loss" if m["profit"] < 0 else "-"] for m in mo],
                  ["TOTAL", S2(mo, "trips"), S2(mo, "income"), S2(mo, "exp"), S2(mo, "profit"), ""], {3, 4, 5})
    B["party"] = (["Party", "Kul lena tha", "Mil chuka", "Baaki"], [44, 18, 18, 18], [[p["name"], p["due"], p["got"], p["baki"]] for p in pb], ["TOTAL", S2(pb, "due"), S2(pb, "got"), S2(pb, "baki")], {2, 3, 4})
    B["driver"] = (["Driver", "Advance diya", "Kharcha kiya", "Salary mein kata", "Wapas kiya", "Baaki"], [34, 16, 16, 16, 16, 16], [[x["name"], x["given"], x["spent"], x["salary"], x["back"], x["baki"]] for x in db_],
                   ["TOTAL"] + [S2(db_, k) for k in ("given", "spent", "salary", "back", "baki")], {2, 3, 4, 5, 6})
    B["emi"] = (["Truck", "Bank / Finance", "EMI", "Kul EMI", "Bhari", "Baaki EMI", "Bhara Rs.", "Baaki loan Rs.", "Agli EMI", "Overdue Rs."], [18, 24, 13, 9, 9, 10, 15, 16, 13, 14],
                [[l["truck"], l["bank"], l["emi"], l["n"], l["cnt"], l["left_n"], l["paid"], l["left"], d_(l["next"]) if l["next"] else "Poora", l["over"]] for l in ln],
                ["TOTAL", "", S2(ln, "emi"), "", "", "", S2(ln, "paid"), S2(ln, "left"), "", S2(ln, "over")], {3, 7, 8, 10})
    return {"book": book, "sl": sl, "s": s, "ta": ta, "mo": mo, "pb": pb, "db": db_, "ln": ln, "B": B}

def _fmt_rows(b):
    hs, ws, rows, tot, mny = b
    f = lambda r: [inr(v) if i in mny and v != "" else v for i, v in enumerate(r, 1)]
    return hs, ws, [f(r) for r in rows], f(tot)

def _show(b, total=True):
    hs, _w, rows, tot = _fmt_rows(b)
    st.dataframe(pd.DataFrame([[str(v) for v in r] for r in rows + ([tot] if total and rows else [])], columns=hs), hide_index=True, use_container_width=True)

def _rep_dl(title, period, blocks, key, metrics=()):
    pdf = rep_pdf(title, period, blocks, metrics)
    st.download_button(f"📄 {title} PDF", pdf, file_name=re.sub(r"[^0-9A-Za-z]+", "_", f"{title}_{period}").strip("_") + ".pdf", mime="application/pdf", use_container_width=True, key="dl_" + key)
    print_button(pdf, f"🖨️ {title} Print", "p" + key)

def _emi_section(rows, fins, H):
    ss = st.session_state; g = f"em{ss.get('emi_gen', 0)}_"
    ed = next((e for e in fins if e["id"] == ss.get("emi_edit")), None) or {}
    ln = H["ln"]
    if ln:
        hs_, _w, rs_, tot_ = _fmt_rows(H["B"]["emi"])
        pick_table(pd.DataFrame([[str(v) for v in r] for r in rs_ + [tot_]], columns=hs_), [{"e": (_fin_edit_cb, (l["l"]["id"], "loan")), "d": ("fin", l["l"]["id"])} for l in ln] + [None], "emi_tbl")
        st.caption(CLICK)
        for l in ln:
            if l["over"]:
                st.warning(f"{l['truck']} ({l['bank']}): ₹ {inr(l['over'])} ki EMI ki date nikal chuki hai.")
        st.caption("Baaki loan = baaki EMI ki kul rakam (byaj sahit).")
        with st.expander("💳 EMI bhari? Yahan likhein"):
            by = {l["l"]["id"]: l for l in ln if l["left"] > 0}
            if not by:
                st.caption("Saare loan poore ho chuke hain.")
            else:
                i = st.selectbox("Kaunsi gaadi ka loan", list(by), key=g + "pl", format_func=lambda i: f"{by[i]['truck']}  |  {by[i]['bank']}  |  EMI ₹ {inr(by[i]['emi'])}" if i in by else str(i))
                c1, c2, c3 = st.columns(3)
                d = c1.date_input("Kab bhari", value=dt.date.today(), format="DD-MM-YYYY", key=g + "pd")
                am = c2.number_input("Rakam Rs.", min_value=0.0, value=min(by[i]["emi"], by[i]["left"]), step=100.0, key=g + f"pa_{i}")
                mo = c3.selectbox("Kaise", PAY_MODES, index=2, key=g + "pm")
                if st.button("💾 EMI save karein", type="primary", key="emi_pay", use_container_width=True):
                    if am <= 0:
                        st.error("Rakam bharein.")
                    else:
                        fin_save({"kind": "exp", "cat": "EMI", "date": str(d), "amount": round(am, 2), "mode": mo, "truck": by[i]["truck"], "trip_lr": "", "loan": i, "note": by[i]["bank"]})
                        ss["emi_msg"] = f"{by[i]['truck']} ki EMI ₹ {inr(am)} save ho gayi. Ye truck ke kharche mein bhi jud gayi."; ss["emi_gen"] = ss.get("emi_gen", 0) + 1; st.rerun()
    else:
        st.info("Abhi kisi gaadi ka loan nahi likha. Neeche jodein.")
    with st.expander("✏️ Loan badlein" if ed else "➕ Gaadi ka loan jodein", expanded=bool(ed) or not ln):
        tn = all_trucks(rows, fins)
        c1, c2 = st.columns(2)
        tr = _pick_or_new(c1, "Truck No.", tn.values(), tn.get(truck_key(ed.get("truck")), ""), g + "truck", "jaise SK08D0896").upper()
        bank = c2.text_input("Bank / Finance company", value=ed.get("bank", ""), key=g + "bank").strip()
        c1, c2 = st.columns(2)
        emi = c1.number_input("Har mahine ki EMI Rs.", min_value=0.0, value=num(ed.get("emi")), step=500.0, key=g + "emi")
        n = c2.number_input("Kul kitni EMI (mahine)", min_value=0, value=int(num(ed.get("n"))), step=1, key=g + "n")
        c1, c2 = st.columns(2)
        first = c1.date_input("Pehli EMI ki date", value=_edate(ed) or dt.date.today(), format="DD-MM-YYYY", min_value=dt.date(2010, 1, 1), key=g + "first")
        p0 = c2.number_input("Is software se pehle kitni EMI bhar chuke", min_value=0, value=int(num(ed.get("paid0"))), step=1, key=g + "p0")
        if emi and n:
            st.caption(f"Kul dena: {n} x ₹ {inr(emi)} = ₹ {inr(emi * n)}. Bhar chuke: ₹ {inr(emi * p0)}. Baaki: ₹ {inr(max(emi * (n - p0), 0))}")
        b1, b2 = st.columns(2)
        if b1.button("💾 Loan badlein" if ed else "💾 Loan save karein", type="primary", key="emi_save", use_container_width=True):
            if not truck_key(tr) or not emi or not n:
                st.error("Truck, EMI aur kul EMI teeno bharein.")
            elif p0 > n:
                st.error("Bhari hui EMI kul EMI se zyada nahi ho sakti.")
            else:
                e = {"kind": "loan", "truck": tr, "bank": bank, "emi": emi, "n": n, "date": str(first), "paid0": p0}
                if ed:
                    e.update({"id": ed["id"], "at": ed.get("at", "")})
                fin_save(e); ss["emi_msg"] = f"{tr} ka loan save ho gaya."; ss["emi_edit"] = None; ss["emi_gen"] = ss.get("emi_gen", 0) + 1; st.rerun()
        if ed and b2.button("✖️ Chhodein", key="emi_cancel", use_container_width=True):
            ss["emi_edit"] = None; ss["emi_gen"] = ss.get("emi_gen", 0) + 1; st.rerun()
    pays = [(l, e) for l in ln for e in l["pays"]]
    if pays:
        st.markdown("**Bhari hui EMI**")
        pick_table(pd.DataFrame([{"Date": fmt_d(e["date"]), "Truck": l["truck"], "Bank": l["bank"], "EMI bhari": inr(num(e["amount"])), "Mode": e.get("mode", "")} for l, e in pays]), [A_exp(e) for _l, e in pays], "emi_pays")

def hisab_page():
    ss = st.session_state
    st.subheader("📈 Dashboard / Hisab")
    if ss.get("emi_msg"):
        st.success(ss.pop("emi_msg"))
    SEC = ["📈 Dashboard", "🗓️ Monthly Profit & Loss", "🚚 Trip-wise", "🤝 Party Payment", "👷 Driver Advance", "🏦 EMI / Loan", "💸 Kharcha", "📒 Cash Book"]
    sec = st.radio("Report", SEC, horizontal=True, key="hs_sec", label_visibility="collapsed")
    alltime = sec in SEC[3:6]; today = dt.date.today()
    if alltime:
        p = (dt.date(2000, 1, 1), dt.date(2099, 12, 31)); period = f"{today:%d-%m-%Y} tak"
    else:
        p = period_pick("hm_" if sec == SEC[1] else "pf_", 2 if sec == SEC[1] else 0)
        if not p:
            return
        period = f"{p[0]:%d-%m-%Y} to {p[1]:%d-%m-%Y}"
    got_ = _fin_load()
    if not got_:
        return
    rows, fins = got_; a, z = p
    try:
        H = hisab_blocks(rows, fins, a, z) if not alltime else hisab_blocks(rows, fins, today.replace(day=1), today)
    except Exception as e:
        st.error(f"Hisab nahi ban paya: {e}"); return
    s, B, sl = H["s"], H["B"], H["sl"]
    st.caption(period)
    if sec == SEC[0]:
        loss = [g for g in H["ta"] if g["profit"] < 0 and g["k"] != "~"]; lt = -sum(g["profit"] for g in loss)
        M = [("Total Income", f"₹ {inr(s['income'])}"), ("Total Expenses", f"₹ {inr(s['exp'])}"), ("Net Profit", f"₹ {inr(s['profit'])}"), (f"Loss ({len(loss)} gaadi)", f"₹ {inr(lt)}")]
        for c_, (k, v) in zip(st.columns(4), M):
            c_.metric(k, v)
        st.caption("Net Profit = Total Freight Income (GST ke bina) − Total Expenses. Loss = sirf un gaadiyon ka ghaata jo minus mein hain; ye Net Profit mein pehle se ghata hua hai.")
        pb_, dr_, ov = sum(x["baki"] for x in H["pb"]), sum(x["baki"] for x in H["db"]), sum(l["over"] for l in H["ln"])
        for c_, (k, v) in zip(st.columns(4), (("Party se baaki (aaj tak)", pb_), ("Driver ke paas advance", dr_), ("Baaki loan", sum(l["left"] for l in H["ln"])), ("EMI overdue", ov))):
            c_.metric(k, f"₹ {inr(v)}")
        st.markdown("**Kis gaadi ne kitna kamaya**")
        real = [g for g in H["ta"] if g["k"] != "~" and (g["trips"] or g["exp"])]
        if real:
            hi, lo = max(real, key=lambda g: g["profit"]), min(real, key=lambda g: g["profit"])
            if hi["profit"] > 0:
                st.write(f"Sabse zyada kamai: **{hi['n']}** (₹ {inr(hi['profit'])})")
            if lo["profit"] < 0:
                st.write(f"Sabse zyada nuksaan: **{lo['n']}** (₹ {inr(-lo['profit'])})")
            _bars(real)
        _show(B["truck"])
        _rep_dl("Dashboard", period, [("Truck-wise", *_fmt_rows(B["truck"]))], "dash", M)
    elif sec == SEC[1]:
        for c_, (k, v) in zip(st.columns(3), (("Total Income", s["income"]), ("Total Expenses", s["exp"]), ("Net Profit", s["profit"]))):
            c_.metric(k, f"₹ {inr(v)}")
        _show(B["month"])
        _rep_dl("Monthly Profit Loss", period, [("", *_fmt_rows(B["month"]))], "mon")
    elif sec == SEC[2]:
        _sum_metrics(s)
        pick_table(trip_table(sl), [A_trip(t) for t in sl["trips"]], "hs_trips")
        st.caption(CLICK + " LR se bani trip delete karne par uski LR bhi hatti hai.")
        if s["loose"]:
            st.caption(f"Iske alawa ₹ {inr(s['loose'])} ka kharcha kisi ek trip ka nahi hai (salary, EMI waghera).")
        tb = [[t["date"].strftime("%d-%m-%Y"), t["name"], t["route"], ", ".join(str(r["lr_no"]) for r in t["lrs"])] + [inr(t[k]) for k in ("income", "got", "baki", "cost", "profit")] for t in sl["trips"]]
        _rep_dl("Trip wise Report", period, [("", ["Date", "Truck", "Kahan se kahan", "LR", "Income", "Payment aaya", "Baaki", "Kharcha", "Profit"], [11, 13, 28, 12, 13, 13, 13, 13, 13], tb,
                                              ["TOTAL", "", f"{len(tb)} trip", ""] + [inr(s[k]) for k in ("income", "got", "baki", "cost")] + [inr(s["income"] - s["cost"])])], "trip")
    elif sec == SEC[3]:
        for c_, (k, v) in zip(st.columns(3), (("Kul lena tha", "due"), ("Mil chuka", "got"), ("Baaki", "baki"))):
            c_.metric(k, f"₹ {inr(sum(x[v] for x in H['pb']))}")
        _show(B["party"])
        st.caption("Party = bill ka Buyer; bill na bana ho to LR ka Consignee. GST wale bill ki rakam GST sahit. 'Paid' LR poori mili hui gini jaati hai. Minus baaki = party ne zyada diya hai (ya LR / trip mein bhada nahi bhara).")
        who = {_pkey(x["name"]): x for x in H["pb"]}
        k = st.selectbox("Ek party ka poora hisab", list(who), index=None, key="hs_party", placeholder="Party chunein", format_func=lambda k: f"{who[k]['name']}  |  Baaki ₹ {inr(who[k]['baki'])}" if k in who else str(k))
        if k in who:
            x = who[k]; it = [[i["date"].strftime("%d-%m-%Y") if i["date"] else "", i["ref"], inr(i["due"]), inr(i["got"]), inr(i["due"] - i["got"]), str((today - i["date"]).days) + " din" if i["date"] and i["due"] - i["got"] > .5 else ""] for i in x["items"]]
            pe_ = [e for e in reversed(fins) if e.get("kind") == "pay" and _pkey(e.get("party")) == k and _edate(e)]
            pay = [[_edate(e).strftime("%d-%m-%Y"), f"Bill {e['bill']}" if e.get("bill") else "LR " + ", ".join(e["lrs"]) if e.get("lrs") else "Trip Register" if e.get("trip") else "On account", e.get("mode", ""), e.get("note", ""), inr(num(e["amount"]))]
                   for e in pe_]
            h1, h2 = ["Date", "Bill / LR / Trip", "Lena tha", "Mila", "Baaki", "Kitne din se"], ["Date", "Kiska", "Mode", "Note", "Mila"]
            st.dataframe(pd.DataFrame(it, columns=h1), hide_index=True, use_container_width=True)
            if pay:
                st.markdown("**Payment kab-kab aaya**"); pick_table(pd.DataFrame(pay, columns=h2), [A_exp(e) for e in pe_], "hs_pays"); st.caption(CLICK)
            _rep_dl(f"Party Hisab {x['name']}", period, [("Bill / LR", h1, [12, 40, 15, 15, 15, 13], it, ["TOTAL", "", inr(x["due"]), inr(x["got"]), inr(x["baki"]), ""])] + ([("Payment", h2, [12, 30, 12, 30, 16], pay, None)] if pay else []), "pone")
        else:
            _rep_dl("Party Payment Report", period, [("", *_fmt_rows(B["party"]))], "party")
    elif sec == SEC[4]:
        for c_, (k, v) in zip(st.columns(4), (("Advance diya", "given"), ("Kharcha + salary", ""), ("Wapas", "back"), ("Baaki", "baki"))):
            c_.metric(k, f"₹ {inr(sum(x[v] if v else x['spent'] + x['salary'] for x in H['db']))}")
        _show(B["driver"])
        st.caption("Baaki = Advance − Kharcha − Salary − Wapas. Minus baaki = driver ko dena hai. Advance '💸 Kharcha / Payment' page par likhein. Driver advance se kharcha kare to kharche mein 'Kaise' = 'Driver ke advance se' chunein.")
        who = {_pkey(x["name"]): x for x in H["db"]}
        k = st.selectbox("Ek driver ka poora hisab", list(who), index=None, key="hs_driver", placeholder="Driver chunein", format_func=lambda k: f"{who[k]['name']}  |  Baaki ₹ {inr(who[k]['baki'])}" if k in who else str(k))
        if k in who:
            x = who[k]; h = ["Date", "Detail", "Advance", "Kharcha", "Salary", "Wapas", "Baaki"]
            it = [[i["date"].strftime("%d-%m-%Y") if i["date"] else "", i["what"]] + [inr(i[f]) if i[f] else "" for f in ("given", "spent", "salary", "back")] + [inr(i["bal"])] for i in x["items"]]
            pick_table(pd.DataFrame(it, columns=h), [A_exp(i["src"]) for i in x["items"]], "hs_led"); st.caption(CLICK)
            _rep_dl(f"Driver Hisab {x['name']}", period, [("", h, [12, 42, 14, 14, 14, 14, 14], it, ["TOTAL", ""] + [inr(x[f]) for f in ("given", "spent", "salary", "back", "baki")])], "done")
        else:
            _rep_dl("Driver Advance Report", period, [("", *_fmt_rows(B["driver"]))], "drv")
    elif sec == SEC[5]:
        _emi_section(rows, fins, H)
        if H["ln"]:
            _rep_dl("EMI Report", period, [("", *_fmt_rows(B["emi"]))], "emi")
    elif sec == SEC[6]:
        ct = cat_totals(sl)
        st.dataframe(pd.DataFrame([{"Kharcha": k, "Amount": inr(v)} for k, v in ct + ([("TOTAL", s["exp"])] if ct else [])]), hide_index=True, use_container_width=True)
        pick_table(exp_table(sl), [A_exp(e) for e, _t in fin_exps(sl)], "hs_exps")
        st.caption(CLICK)
        sal = {}
        for e, _t in fin_exps(sl):
            if e.get("cat") in SALARY:
                k = (e.get("person", ""), e["cat"], e.get("month", "")); sal[k] = sal.get(k, 0) + num(e["amount"])
        if sal:
            st.markdown(f"**Salary: ₹ {inr(sum(sal.values()))}**")
            st.dataframe(pd.DataFrame([{"Naam": k[0], "Kaam": k[1], "Mahina": k[2], "Diya": inr(v)} for k, v in sorted(sal.items())]), hide_index=True, use_container_width=True)
    else:
        cash = cash_rows(rows, fins, a, z); i_, o_ = sum(x[4] for x in cash), sum(x[5] for x in cash)
        pick_table(pd.DataFrame([{"Date": x[0].strftime("%d-%m-%Y"), "Type": x[1], "Detail": x[2], "Mode": x[3], "Aaya": inr(x[4]) if x[4] else "", "Gaya": inr(x[5]) if x[5] else ""} for x in cash]), [x[6] for x in cash], "hs_cash"); st.caption(CLICK)
        st.caption(f"Aaya ₹ {inr(i_)}  |  Gaya ₹ {inr(o_)}  |  Bacha ₹ {inr(i_ - o_)}. Yahan paisa usi din dikhta hai jis din aaya ya gaya. Driver ka advance dete waqt 'Gaya' mein aata hai, isliye us advance se hua kharcha yahan dobara nahi likha jaata.")
    st.divider()
    st.download_button("📥 Poora Hisab Excel (saari reports ek file mein)", hisab_xlsx(rows, fins, a, z, H, period), file_name=f"Hisab_{'aaj_tak' if alltime else f'{a:%d-%m-%Y}_to_{z:%d-%m-%Y}'}.xlsx",
                       mime="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet", type="primary", use_container_width=True, key="hs_xl")

def hisab_xlsx(rows, fins, a, z, H=None, period=""):
    if a.year == 2000:
        ds = [d for d in [_lr_date(r) for r in rows] + [_edate(e) for e in fins if e.get("kind") != "loan"] if d]
        a, z = (min(ds), max(ds)) if ds else (dt.date.today(), dt.date.today()); H = None
    H = H or hisab_blocks(rows, fins, a, z); B = H["B"]
    extra = [(nm, B[k][0], [max(11, w * 1.05) for w in B[k][1]], B[k][2], B[k][4]) for nm, k in (("Dashboard", "truck"), ("Monthly P&L", "month"), ("Party Payment", "party"), ("Driver Advance", "driver"), ("EMI Loan", "emi"))]
    return fin_xlsx(H["sl"], period or f"{a:%d-%m-%Y} to {z:%d-%m-%Y}", [x[:6] for x in cash_rows(rows, fins, a, z)], extra)

# ---------- TRUCK REPORT: truck number daalo -> usme loaded saari LR ka maal ----------
def truck_key(t):
    """'SK02D/0566', 'sk 02 d 0566', 'SK-02-D-0566' sab ek hi truck."""
    return re.sub(r"[^A-Z0-9]", "", str(t or "").upper())

def wt_kg(d):
    """Actual weight KG mein (Fixed / khaali = 0)."""
    m = re.search(r"\d[\d,]*(?:\.\d+)?", str(d.get("weight") or ""))
    if not m:
        return 0.0
    n = float(m.group(0).replace(",", ""))
    return n * 1000 if re.search(r"\bMT\b", wtxt(d).upper()) else n

def pk_num(x):
    m = re.search(r"\d[\d,]*(?:\.\d+)?", str(x or ""))
    return float(m.group(0).replace(",", "")) if m else 0.0

def truck_summary(rows):
    """Maal-wise jod: {(maal, packing): packages}"""
    out = {}
    for r in rows:
        for it in r.get("items") or []:
            k = (str(it.get("descr") or "-").strip().upper(), str(it.get("packing") or "").strip().upper())
            out[k] = out.get(k, 0) + pk_num(it.get("packages"))
    return out

def _truck_totals(rows):
    return (sum(pk_num(it.get("packages")) for r in rows for it in (r.get("items") or [])), sum(wt_kg(r) for r in rows),
            sum(lr_total(r) for r in rows), sum(num(r.get("advance")) for r in rows))

FT_NAME = {"TBB": "To be billed", "To Pay": "To pay", "Paid": "Paid"}

def truck_pdf(rows, truck, period, money=True, sl=None):
    from xml.sax.saxutils import escape
    from reportlab.platypus import SimpleDocTemplate, Table, TableStyle, Paragraph, Spacer
    from reportlab.lib.styles import ParagraphStyle
    from reportlab.lib import colors
    P = lambda s, sz=8, b=False, al=0: Paragraph(escape(str(s or "")).replace("\n", "<br/>"),
        ParagraphStyle("x", fontName="Helvetica-Bold" if b else "Helvetica", fontSize=sz, leading=sz * 1.25, alignment=al))
    WH = lambda s: Paragraph(s, ParagraphStyle("h", fontName="Helvetica-Bold", fontSize=8, leading=10, alignment=1, textColor=colors.white))
    pk, kg, fr, adv = _truck_totals(rows)
    el = [Paragraph(escape(cfg("COMPANY_NAME").upper()), ParagraphStyle("c", fontName=SLAB, fontSize=20, leading=25, alignment=1)),
          P(cfg("COMPANY_ADDRESS"), 8.5, al=1), P(f"GSTIN: {cfg('GSTIN')}   |   Mob: {cfg('MOBILES')}", 8.5, al=1), Spacer(1, 6),
          Table([[P(f"TRUCK LOADING REPORT  -  {truck}", 13, True), P(period, 10, True, 2)]], colWidths=[500, 286],
                style=[("BOX", (0, 0), (-1, -1), .8, colors.black), ("BACKGROUND", (0, 0), (-1, -1), colors.HexColor("#E9ECEF")), ("VALIGN", (0, 0), (-1, -1), "MIDDLE"), ("BOTTOMPADDING", (0, 0), (-1, -1), 6)]),
          Spacer(1, 6)]
    heads = ["SN", "LR No.", "Date", "Consignor", "Consignee", "From - To", "Pkgs", "Packing", "Material", "Weight"] + (["Freight Type", "Total Rs."] if money else [])
    w = [22, 48, 50, 104, 114, 84, 42, 50, 104, 52, 52, 64] if money else [24, 56, 56, 124, 134, 100, 50, 60, 124, 58]
    data, spans, rr = [[WH(h) for h in heads]], [], 1
    for n, r in enumerate(rows, 1):
        its = r.get("items") or [{}]
        for j, it in enumerate(its):
            first = j == 0
            data.append([P(n if first else "", al=1), P(r["lr_no"] if first else "", b=True), P(_lr_date(r).strftime("%d-%m-%y") if first and _lr_date(r) else ""),
                         P(r.get("consignor") if first else ""), P(r.get("consignee") if first else ""),
                         P(f"{r.get('frm', '')} - {r.get('to', '')}" if first else ""), P(it.get("packages"), al=2), P(it.get("packing")), P(it.get("descr")),
                         P(wtxt(r) if first else "", al=2)] + ([P(FT_NAME.get(r.get("ftype"), "") if first else ""), P(inr(lr_total(r)) if first else "", al=2)] if money else []))
        spans.append(("LINEABOVE", (0, rr), (-1, rr), .6, colors.black)); rr += len(its)
    data.append([P("TOTAL", 9, True), "", P(f"{len(rows)} LR", 9, True), "", "", "", P(f"{pk:g}", 9, True, 2), "", "", P(f"{kg:g} KG" if kg else "", 8, True, 2)]
                + (["", P(inr(fr), 8.5, True, 2)] if money else []))
    t = Table(data, colWidths=w, repeatRows=1)
    t.setStyle(TableStyle([("BACKGROUND", (0, 0), (-1, 0), colors.HexColor("#343A40")), ("BOX", (0, 0), (-1, -1), .8, colors.black),
                           ("INNERGRID", (0, 0), (-1, 0), .4, colors.white), ("LINEBEFORE", (1, 1), (-1, -2), .3, colors.grey),
                           ("VALIGN", (0, 0), (-1, -1), "MIDDLE"), ("LEFTPADDING", (0, 0), (-1, -1), 3), ("RIGHTPADDING", (0, 0), (-1, -1), 3), ("SPAN", (0, -1), (1, -1)),
                           ("LINEABOVE", (0, -1), (-1, -1), .8, colors.black), ("BACKGROUND", (0, -1), (-1, -1), colors.HexColor("#E9ECEF"))] + spans))
    el += [t, Spacer(1, 8)] if rows else []
    if rows:
        sm = [[P("Material-wise total", 9, True), P("Packing", 9, True), P("Packages", 9, True, 2)]] + [[P(k[0]), P(k[1]), P(f"{v:g}", b=True, al=2)] for k, v in sorted(truck_summary(rows).items())]
        el.append(Table(sm, colWidths=[260, 90, 80], hAlign="LEFT", repeatRows=1, style=[("GRID", (0, 0), (-1, -1), .4, colors.grey), ("BACKGROUND", (0, 0), (-1, 0), colors.HexColor("#E9ECEF"))]))
    if money and sl is None:
        el += [Spacer(1, 6), P(f"Total Freight: Rs {inr(fr)}     Advance: Rs {inr(adv)}     Balance: Rs {inr(fr - adv)}", 10, True)]
    if money and sl is not None:
        s = sl["sum"]
        tst = lambda last: TableStyle([("GRID", (0, 0), (-1, -1), .4, colors.grey), ("BACKGROUND", (0, 0), (-1, 0), colors.HexColor("#343A40")), ("VALIGN", (0, 0), (-1, -1), "MIDDLE"),
                                       ("LEFTPADDING", (0, 0), (-1, -1), 3), ("RIGHTPADDING", (0, 0), (-1, -1), 3), ("BACKGROUND", (0, last), (-1, last), colors.HexColor("#E9ECEF"))])
        tp = [[WH(h) for h in ("Date", "From - To", "LR No.", "Freight Rs.", "Received Rs.", "Balance Rs.", "Expense Rs.", "Profit Rs.")]]
        for t_ in sl["trips"]:
            tp.append([P(t_["date"].strftime("%d-%m-%Y")), P(t_["route"].replace("→", "-")), P(", ".join(str(r["lr_no"]) for r in t_["lrs"]))] + [P(inr(t_[k]), al=2) for k in ("income", "got", "baki", "cost", "profit")])
        if sl["loose"]:
            tp.append([P("Other"), P("Truck expenses not linked to a trip"), "", "", "", "", P(inr(s["loose"]), al=2), P(inr(-s["loose"]), al=2)])
        tp.append([P("TOTAL", 9, True), P(f"{len(sl['trips'])} trip", 9, True), ""] + [P(inr(s[k]), 8.5, True, 2) for k in ("income", "got", "baki", "exp", "profit")])
        el += [Spacer(1, 12), P("TRIP ACCOUNT", 11, True), Spacer(1, 4), Table(tp, colWidths=[62, 208, 116, 80, 80, 80, 80, 80], repeatRows=1, style=tst(len(tp) - 1))]
        if s["exp"]:
            ep = [[WH(h) for h in ("Date", "Expense", "Trip", "Details", "Mode", "Amount Rs.")]]
            for e_, t_ in fin_exps(sl):
                ep.append([P(fmt_d(e_.get("date"))), P(e_.get("cat")), P(f"{t_['date'].strftime('%d-%m-%Y')} {t_['route']}".replace("→", "-") if t_ else "-"), P(exp_note(e_)), P(e_.get("mode")), P(inr(num(e_["amount"])), al=2)])
            ep.append([P("TOTAL", 9, True), "", "", "", "", P(inr(s["exp"]), 8.5, True, 2)])
            el += [Spacer(1, 10), P("EXPENSES", 11, True), Spacer(1, 4), Table(ep, colWidths=[62, 140, 200, 230, 60, 94], repeatRows=1, style=tst(len(ep) - 1))]
        gst = " Balance includes GST where the bill has it." if abs(s["due"] - s["income"]) > .5 else ""
        el += [Spacer(1, 5), P("Received includes the advance written on the LR. Profit = Freight (without GST) - Expense." + gst, 8)]
    el += [Spacer(1, 30), Table([[P("Driver's Signature", 9), P(f"For {cfg('COMPANY_NAME').upper()}", 9, True, 2)]], colWidths=[393, 393])]
    buf = io.BytesIO()
    def foot(c_, doc_):
        c_.setFont("Helvetica", 7); c_.drawRightString(814, 14, f"Page {doc_.page}")
    SimpleDocTemplate(buf, pagesize=landscape(A4), leftMargin=28, rightMargin=28, topMargin=22, bottomMargin=26, title=f"Truck {truck}").build(el, onFirstPage=foot, onLaterPages=foot)
    return buf.getvalue()

def truck_xlsx(rows, truck, period, money=True):
    from openpyxl import Workbook
    from openpyxl.styles import Font, Alignment, PatternFill, Border, Side
    from openpyxl.utils import get_column_letter as GL
    wb = Workbook(); ws = wb.active; ws.title = "Truck Report"
    s = Side(style="thin", color="9E9E9E"); box = Border(left=s, right=s, top=s, bottom=s)
    heads = ["SN", "LR No.", "Date", "Consignor", "Consignee", "From", "To", "Packages", "Packing", "Material", "Weight (KG)"] + (["Freight Type", "Total Freight (Rs)", "Advance (Rs)", "Balance (Rs)"] if money else [])
    wd = [6, 11, 12, 28, 28, 14, 14, 11, 12, 26, 13, 14, 16, 14, 14]; nc = len(heads)
    for i in range(nc):
        ws.column_dimensions[GL(i + 1)].width = wd[i]
    for r, (t, z) in enumerate(((cfg("COMPANY_NAME").upper(), 16), (cfg("COMPANY_ADDRESS"), 9.5), (f"GSTIN: {cfg('GSTIN')}   |   Mob: {cfg('MOBILES')}", 9.5), (f"TRUCK LOADING REPORT - {truck}   ({period})", 12.5)), 1):
        ws.merge_cells(start_row=r, start_column=1, end_row=r, end_column=nc)
        x = ws.cell(r, 1, t); x.font = Font(name="Arial", size=z, bold=r in (1, 4)); x.alignment = Alignment(horizontal="center", vertical="center")
        ws.row_dimensions[r].height = 24 if r in (1, 4) else 15
    for i, h in enumerate(heads, 1):
        x = ws.cell(6, i, h); x.font = Font(name="Arial", bold=True, color="FFFFFF"); x.fill = PatternFill("solid", fgColor="343A40"); x.border = box
        x.alignment = Alignment(horizontal="center", vertical="center", wrap_text=True)
    ws.row_dimensions[6].height = 30
    i = 7
    for n, r in enumerate(rows, 1):
        for j, it in enumerate(r.get("items") or [{}]):
            f = j == 0; p = str(it.get("packages") or "")
            v = [n if f else None, r["lr_no"] if f else None, _lr_date(r) if f else None, r.get("consignor") if f else None, r.get("consignee") if f else None,
                 r.get("frm") if f else None, r.get("to") if f else None, pk_num(p) if pk_num(p) else (p or None), it.get("packing"), it.get("descr"), (wt_kg(r) or wtxt(r) or None) if f else None]
            if money:
                v += [FT_NAME.get(r.get("ftype"), ""), lr_total(r), num(r.get("advance")), f"=M{i}-N{i}"] if f else [None] * 4
            for k, z in enumerate(v, 1):
                x = ws.cell(i, k, z); x.border = box; x.font = Font(name="Arial", size=10); x.alignment = Alignment(vertical="center", wrap_text=k in (4, 5, 10))
                if isinstance(z, str) and z.startswith("=") and not (money and k == 15):
                    x.data_type = "s"
                if k == 3: x.number_format = "dd-mm-yyyy"
                if k >= 13: x.number_format = "#,##0.00"
            i += 1
    ws.cell(i, 1, "Total"); ws.cell(i, 2, f"{len(rows)} LR")
    for k in [8, 11] + ([13, 14, 15] if money else []):
        ws.cell(i, k, f"=SUM({GL(k)}7:{GL(k)}{i - 1})")
        if k >= 13: ws.cell(i, k).number_format = "#,##0.00"
    for k in range(1, nc + 1):
        x = ws.cell(i, k); x.font = Font(name="Arial", bold=True); x.border = box; x.fill = PatternFill("solid", fgColor="E9ECEF")
    ws.freeze_panes = "A7"; ws.page_setup.orientation = "landscape"; ws.page_setup.paperSize = ws.PAPERSIZE_A4
    ws.page_setup.fitToWidth = 1; ws.page_setup.fitToHeight = 0; ws.sheet_properties.pageSetUpPr.fitToPage = True; ws.print_title_rows = "6:6"
    buf = io.BytesIO(); wb.save(buf)
    return buf.getvalue()

def truck_page():
    st.subheader("🚛 Truck Report")
    st.caption("Truck number chunein: kab, kahan se kahan gaya, kya maal tha, kitna payment aaya, kitna kharcha aur kitna profit hua.")
    got_ = _fin_load()
    if not got_:
        return
    everyr, fins = got_
    names, cnt = {}, {}
    for x in [r.get("truck") for r in everyr]:
        if truck_key(x):
            names.setdefault(truck_key(x), str(x).strip().upper()); cnt[truck_key(x)] = cnt.get(truck_key(x), 0) + 1
    for e in fins:   # jis truck ka sirf kharcha likha hai
        if truck_key(e.get("truck")):
            names.setdefault(truck_key(e["truck"]), str(e["truck"]).strip().upper())
    if not names:
        st.info("Abhi kisi LR mein truck number nahi hai. LR save karte waqt Truck No. bharein."); return
    tk = st.selectbox("Truck Number (type karke dhoondhein)", sorted(names), key="tr_pick", format_func=lambda k: f"{names[k]}  ({cnt.get(k, 0)} LR)")
    rows = sorted([r for r in everyr if truck_key(r.get("truck")) == tk], key=lambda r: (_lr_date(r) or dt.date.min, str(r["lr_no"])))
    book = fin_book(everyr, fins)
    trips = {}
    for t in book["trips"]:
        if t["truck"] == tk:
            trips.setdefault(t["date"], []).append(t)
    days = sorted(trips, reverse=True)
    alld = sorted(set(days) | {_edate(e) for e in book["loose"] if truck_key(e.get("truck")) == tk and _edate(e)})
    how = st.radio("Kis samay ka?", ["Ek din (trip)", "Apni dates", "Sab"], horizontal=True, key="tr_mode")
    a = z = None
    if how == "Ek din (trip)" and days:
        d1 = st.selectbox("Kaunsi trip", days, key=f"tr_day_{tk}", format_func=lambda x: f"{x.strftime('%d-%m-%Y')}  {', '.join(t['route'] for t in trips[x])}  ({sum(len(t['lrs']) for t in trips[x])} LR)")
        a = z = d1; period = "Date: " + d1.strftime("%d-%m-%Y")
    elif how == "Apni dates" and alld:
        c1, c2 = st.columns(2)
        a = c1.date_input("Kab se", value=alld[0], format="DD-MM-YYYY", key=f"tr_from_{tk}")
        z = c2.date_input("Kab tak", value=max(alld[-1], dt.date.today()), format="DD-MM-YYYY", key=f"tr_to_{tk}")
        period = f"{a.strftime('%d-%m-%Y')} to {z.strftime('%d-%m-%Y')}"
    else:
        period = "All dates"
    if a:
        rows = [r for r in rows if _lr_date(r) and a <= _lr_date(r) <= z]
    sl = fin_slice(book, a, z, tk)
    if not rows and not sl["loose"] and not sl["trips"]:
        st.info("Is samay mein is truck ki koi LR ya kharcha nahi hai."); return
    st.markdown("**Trip aur profit**")
    _sum_metrics(sl["sum"])
    if sl["trips"]:
        pick_table(trip_table(sl).drop(columns=["Truck"]), [A_trip(t) for t in sl["trips"]], "tr_trips"); st.caption(CLICK + " LR se bani trip delete karne par uski LR bhi hatti hai.")
    if fin_exps(sl):
        st.markdown("**Kharcha kahan hua**")
        pick_table(exp_table(sl).drop(columns=["Truck"]), [A_exp(e) for e, _t in fin_exps(sl)], "tr_exps")
        if sl["loose"]:
            st.caption(f"Ismein ₹ {inr(sl['sum']['loose'])} truck ka aam kharcha hai, jo kisi ek trip ka nahi hai.")
    else:
        st.caption("Is samay ka koi kharcha nahi likha. '💸 Kharcha / Payment' page se diesel, salary waghera bharein.")
    if rows:
        pk, kg, fr, adv = _truck_totals(rows)
        st.markdown("**Kaunsa maal kitna**")
        m = st.columns(3)
        m[0].metric("Kul LR", len(rows)); m[1].metric("Packages", f"{pk:g}"); m[2].metric("Weight", f"{kg:g} KG" if kg else "-")
        st.dataframe(pd.DataFrame([{"Material": k[0], "Packing": k[1], "Packages": v} for k, v in sorted(truck_summary(rows).items())]), hide_index=True, use_container_width=True)
        st.markdown("**LR-wise maal**")
        pick_table(pd.DataFrame([{"LR No": r["lr_no"], "Date": fmt_d(r["date"]), "Consignor": r.get("consignor", ""), "Consignee": r.get("consignee", ""), "From": r.get("frm", ""), "To": r.get("to", ""),
                                    "Packages": str(it.get("packages") or ""), "Packing": it.get("packing", ""), "Material": it.get("descr", ""), "Weight": wtxt(r) if j == 0 else "",
                                    "Freight": inr(lr_total(r)) if j == 0 else ""} for r in rows for j, it in enumerate(r.get("items") or [{}])]),
                   [A_lr(r) if j == 0 else None for r in rows for j, _it in enumerate(r.get("items") or [{}])], "tr_lrs")
    money = st.checkbox("PDF / Excel mein paise (bhada, kharcha, profit) bhi dikhayein", value=True, key="tr_money", help="Driver ko dena ho to ise hata dein.")
    pdf = truck_pdf(rows, names[tk], period, money, sl)
    fn = f"Truck_{tk}_" + re.sub(r"[^0-9A-Za-z]+", "-", period.replace("Date: ", ""))
    xl = "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"
    c = st.columns(3 if money else 2)
    c[0].download_button("📄 Truck Report PDF", pdf, file_name=fn + ".pdf", mime="application/pdf", type="primary", use_container_width=True)
    c[1].download_button("📥 Maal ki Excel", truck_xlsx(rows, names[tk], period, money), file_name=fn + ".xlsx", mime=xl, use_container_width=True)
    if money:
        c[2].download_button("📥 Hisab ki Excel", fin_xlsx(sl, f"{names[tk]} ({period})"), file_name=fn + "_Hisab.xlsx", mime=xl, use_container_width=True)
    print_button(pdf, "🖨️ Truck Report Print", "ptr")

# ---------- Password (login ID nahi, sirf password) ----------
import secrets as _secrets

def _pw_hash(pw, salt=None):
    salt = salt or _secrets.token_hex(16)
    h = hashlib.pbkdf2_hmac("sha256", pw.encode("utf-8"), bytes.fromhex(salt), 200_000).hex()
    return f"{salt}${h}"

def _pw_ok(pw, stored):
    try:
        salt, h = stored.split("$", 1)
        return hmac.compare_digest(_pw_hash(pw, salt).split("$", 1)[1], h)
    except Exception:
        return False

def pw_get():
    """Saved password ka hash ('' = abhi password nahi bana). Online ho to Supabase, warna lr.db."""
    sb = _sb()
    if sb:
        import requests
        r = requests.get(sb[0] + "/rest/v1/" + TABLE + f"?select=data&lr_no=eq.{PW_ROW}", headers=sb[1], timeout=20)
        _chk(r)
        rows = r.json()
        return rows[0]["data"] if rows else ""
    with db() as c:
        r = c.execute("select v from settings where k='APP_PASSWORD_HASH'").fetchone()
    return r[0] if r and r[0] else ""

def pw_set(pw):
    hv = _pw_hash(pw)
    sb = _sb()
    if sb:
        import requests
        h = dict(sb[1]); h["Prefer"] = "resolution=merge-duplicates"
        r = requests.post(sb[0] + "/rest/v1/" + TABLE + "?on_conflict=lr_no", headers=h, timeout=20,
                          json={"lr_no": PW_ROW, "data": hv, "updated": dt.datetime.utcnow().isoformat(timespec="seconds") + "Z"})
        _chk(r)
        return
    with db() as c:
        c.execute("insert or replace into settings values('APP_PASSWORD_HASH', ?)", (hv,))

def pw_check(pw, stored):
    """Saved password, ya secrets ka MASTER_PASSWORD (password bhool jaane par)."""
    master = str(S.get("MASTER_PASSWORD", "")).strip()
    return bool(pw) and ((stored and _pw_ok(pw, stored)) or (master and hmac.compare_digest(pw, master)))

def login_gate():
    ss = st.session_state
    if ss.get("auth"):
        return
    try:
        stored = pw_get()
    except Exception as e:
        st.error(f"Password check nahi ho paya: {e}")
        st.stop()
    st.title("🚚 " + (cfg("COMPANY_NAME") or "SN Voice LR"))
    if not stored:
        st.subheader("🔐 Naya password banayein")
        st.caption("Pehli baar: app ke liye password rakhein. Aage se app kholne par sirf yahi password daalna hoga.")
        with st.form("pw_new"):
            p1 = st.text_input("Naya password", type="password")
            p2 = st.text_input("Password dobara", type="password")
            if st.form_submit_button("✅ Password set karein", type="primary", use_container_width=True):
                if len(p1) < 4:
                    st.error("Password kam se kam 4 akshar ka rakhein.")
                elif p1 != p2:
                    st.error("Dono password ek jaise nahi hain.")
                else:
                    try:
                        pw_set(p1); ss["auth"] = True; st.rerun()
                    except Exception as e:
                        st.error(f"Password save nahi hua: {e}")
    else:
        st.subheader("🔐 Password daalein")
        with st.form("pw_login"):
            p = st.text_input("Password", type="password")
            if st.form_submit_button("🔓 Kholein", type="primary", use_container_width=True):
                if pw_check(p, stored):
                    ss["auth"] = True; st.rerun()
                else:
                    st.error("Password galat hai.")
    st.stop()

# ---------- Bill QR viewer: QR scan karne par bill khulta hai ----------
if "bill" in st.query_params:
    try:
        _d, _b = bill_from_token(str(st.query_params["bill"]))
        st.title("🧾 " + (cfg("COMPANY_NAME") or "Invoice"))
        st.subheader(f"Invoice No: {_b['inv_no']}  |  LR: {_d['lr_no']}")
        _pdf = make_bill_pdf(_d, _b)
        _png = pdf_to_png(_pdf)
        if _png:
            st.image(_png, use_container_width=True)
        st.download_button("📄 Bill PDF download karein", _pdf, file_name=bill_pdf_name(_d, _b), mime="application/pdf",
                           use_container_width=True, type="primary")
    except Exception:
        st.error("Ye bill link sahi nahi hai ya badal diya gaya hai. Nayi QR scan karein.")
    st.stop()

# ---------- SOFTWARE_ACCESS (Secrets): "on" / "off" - poora software chalu ya band ----------
def access_on():
    """Secrets mein SOFTWARE_ACCESS na ho to chalu. off / false / no / 0 / band = band."""
    v = next((v for k, v in S.items() if str(k).strip().upper() == "SOFTWARE_ACCESS"), "on")
    return str(v).strip().lower() not in ("off", "false", "no", "0", "band", "stop", "disabled")

if not access_on():
    st.session_state["auth"] = False      # jo pehle se login hain wo bhi bahar
    st.title("🚚 " + (cfg("COMPANY_NAME") or "Voice LR"))
    st.error("🔒 Software ka access abhi band hai.")
    st.info(str(S.get("ACCESS_MESSAGE") or "Dobara chalu karwane ke liye SSG Softech Solution se sampark karein: 9993199719"))
    st.caption("Aapka saara data surakshit hai.")
    st.stop()

login_gate()

# ---------- UI ----------
init()   # yahan, taaki saare helper functions pehle ban chuke hon (warna agla LR number galat aata tha)
st.title("🎤 बोलकर या फॉर्म भरकर LR बनाएं")
with st.expander("📲 Mobile par icon banayein – baar baar WhatsApp mein link na dhoondhein"):
    st.markdown(
        "Ek baar ye kar lein, phir mobile ki screen par software ka **icon** ban jayega. Us par tap karte hi software seedha khulega.\n\n"
        "**Android (Chrome):**\n"
        "1. Ye software **Chrome** mein kholein (WhatsApp ke andar khula ho to upar ⋮ dabakar **Open in Chrome** chunein).\n"
        "2. Chrome mein upar daayein **⋮ (teen dot)** dabayein.\n"
        "3. **Add to Home screen** (ya *Home screen par jodein*) dabayein, naam rakhein, phir **Add**.\n\n"
        "**iPhone (Safari):**\n"
        "1. Ye software **Safari** mein kholein.\n"
        "2. Neeche **Share ⬆️** button dabayein.\n"
        "3. **Add to Home Screen** chunkar **Add** dabayein.\n\n"
        "💡 Computer par: Chrome mein upar address bar ke paas ⭐ dabakar bookmark kar lein, ya ⋮ → *Cast, save and share* → **Install page as app**."
    )
st.caption(cfg("COMPANY_NAME"))
# ---------- 💾 Backup / Restore (saara data ek file mein; password kabhi file mein nahi jaata) ----------
def _bk_skip(k):
    k = str(k or "")
    return k == globals().get("PW_ROW", "__APP_PASSWORD__") or "PASSWORD" in k.upper()

def _bk_sb_fetch(sb):
    import requests
    out, off = [], 0
    while True:
        r = requests.get(sb[0] + "/rest/v1/" + TABLE + f"?select=lr_no,data,updated&order=lr_no.asc&limit=1000&offset={off}", headers=sb[1], timeout=60)
        _chk(r)
        part = r.json()
        out += part; off += len(part)
        if len(part) < 1000:
            return out

def backup_make():
    """Saare LR, bill, party aur settings ek JSON dict mein."""
    out = {"app": "VoiceLR", "made": dt.datetime.now().isoformat(timespec="seconds"), "version": 1,
           "rows": [], "settings": {}, "parties": []}
    sb = _sb()
    if sb:
        for x in _bk_sb_fetch(sb):
            if not _bk_skip(x.get("lr_no")):
                out["rows"].append({"lr_no": x["lr_no"], "data": x.get("data") or "", "updated": x.get("updated") or ""})
    else:
        for d in lr_all(True):
            out["rows"].append({"lr_no": d["lr_no"], "data": json.dumps(lr_pack(d), ensure_ascii=False), "updated": d.get("_updated", "")})
    with db() as c:   # Company Details aur baaki settings
        try:
            for k, v in c.execute("select k, v from settings"):
                if not _bk_skip(k):
                    out["settings"][k] = v
        except Exception:
            pass
        try:
            out["parties"] = [r[0] for r in c.execute("select name from parties")]
        except Exception:
            pass
    return out

def backup_excel(bk):
    """Padhne layak Excel: LR sheet + Bills sheet (sirf dekhne/rakhne ke liye; restore JSON se hota hai)."""
    import io
    lrs, bills = [], []
    for x in bk["rows"]:
        if str(x["lr_no"]).startswith("__"):
            continue
        try:
            d = json.loads(x["data"])
        except Exception:
            continue
        try:
            pk, pg, ds = items_summary(d.get("items") or [])
        except Exception:
            pk, pg, ds = d.get("packages", ""), d.get("packing", ""), d.get("descr", "")
        lrs.append({"LR No": d.get("lr_no", ""), "Date": d.get("date", ""), "Consignor": d.get("consignor", ""),
                    "Consignee": d.get("consignee", ""), "From": d.get("frm", ""), "To": d.get("to", ""),
                    "Truck": d.get("truck", ""), "Packages": pk, "Packing": pg, "Description": ds,
                    "Weight": d.get("weight", ""), "Freight": d.get("freight", ""), "Advance": d.get("advance", ""),
                    "Pay Type": d.get("ftype", ""), "PO No": d.get("po_no", ""), "Bill No": (d.get("bill") or {}).get("inv_no", "")})
        b = d.get("bill")
        if b:
            bills.append({"Bill No": b.get("inv_no", ""), "Bill Date": b.get("inv_date", ""), "Party": b.get("buyer", ""),
                          "LR No": d.get("lr_no", ""), "Amount": b.get("amount", "") or d.get("freight", ""),
                          "Tax": b.get("tax", ""), "Remarks": b.get("remarks", "")})
    buf = io.BytesIO()
    with pd.ExcelWriter(buf, engine="openpyxl") as w:
        pd.DataFrame(lrs or [{"LR No": ""}]).to_excel(w, sheet_name="LR", index=False)
        pd.DataFrame(bills or [{"Bill No": ""}]).to_excel(w, sheet_name="Bills", index=False)
    data = buf.getvalue()
    try:   # hisab ki saari sheets bhi isi file mein
        from openpyxl import load_workbook
        from copy import copy as _copy
        es = [json.loads(x["data"]) for x in bk["rows"] if str(x["lr_no"]).startswith(FIN_PRE)] + ([json.loads(v) for k, v in bk["settings"].items() if str(k).startswith(FIN_PRE)] if not _sb() else [])
        if es:
            w1, w2 = load_workbook(io.BytesIO(data)), load_workbook(io.BytesIO(hisab_xlsx(lr_all(True), fin_all(), dt.date(2000, 1, 1), dt.date(2099, 12, 31))))
            for ws in w2.worksheets:
                n = w1.create_sheet(ws.title)
                for row in ws.iter_rows():
                    for c in row:
                        if c.value is not None:
                            x = n.cell(c.row, c.column, c.value); x.number_format = c.number_format; x.data_type = c.data_type; x.font = _copy(c.font)
                for k_, d_ in ws.column_dimensions.items():
                    n.column_dimensions[k_].width = d_.width
            buf = io.BytesIO(); w1.save(buf); data = buf.getvalue()
    except Exception as e:
        st.warning(f"Excel mein hisab ki sheets nahi jud paayin ({e}). JSON backup mein hisab poora hai.")
    return data, len(lrs), len(bills)

def backup_restore(bk):
    """Backup file ka data wapas daalta hai. Jo LR software mein abhi hain aur file mein nahi, wo nahi mitte."""
    rows = [x for x in bk.get("rows", []) if x.get("lr_no") and not _bk_skip(x.get("lr_no"))]
    n = 0
    sb = _sb()
    if sb:
        import requests
        h = dict(sb[1]); h["Prefer"] = "resolution=merge-duplicates"
        for i in range(0, len(rows), 500):
            part = [{"lr_no": x["lr_no"], "data": x["data"], "updated": x.get("updated") or "2000-01-01T00:00:00Z"} for x in rows[i:i + 500]]
            r = requests.post(sb[0] + "/rest/v1/" + TABLE + "?on_conflict=lr_no", headers=h, timeout=60, json=part)
            _chk(r)
        n = len([x for x in rows if not str(x["lr_no"]).startswith("__")])
    else:
        for x in rows:
            if str(x["lr_no"]).startswith("__"):
                kv_set(x["lr_no"], x["data"])
                continue
            try:
                d = json.loads(x["data"])
            except Exception:
                continue
            d.setdefault("lr_no", x["lr_no"])
            try:
                d["packages"], d["packing"], d["descr"] = items_summary(d.get("items") or [])
            except Exception:
                pass
            for k in ("consignor", "consignee"):
                d.setdefault(k, "")
            lr_save(d); n += 1
    with db() as c:
        for k, v in (bk.get("settings") or {}).items():
            if not _bk_skip(k):
                c.execute("insert or replace into settings values(?,?)", (k, v))
        for p in bk.get("parties") or []:
            try:
                c.execute("insert or ignore into parties values(?)", (p,))
            except Exception:
                pass
    try:
        _lr_cache().clear()
    except Exception:
        pass
    st.cache_data.clear()
    return n

def backup_page():
    st.subheader("💾 Data Backup / Restore")
    if "is_super" in globals() and not is_super():
        st.warning("Backup / Restore sirf Super Admin kar sakta hai.")
        return
    try:
        where = storage_mode()
    except Exception:
        where = "Supabase (online)" if _sb() else "Is computer ki file"
    st.caption(f"Data abhi yahan hai: **{where}**. Hafte mein kam se kam ek baar backup download karke mobile / computer / Google Drive mein rakh lein.")
    st.markdown("#### 1️⃣ Backup download karein")
    if st.button("📦 Backup taiyaar karein", type="primary", key="bk_make"):
        try:
            with st.spinner("Saara data ikattha ho raha hai..."):
                bk = backup_make()
                st.session_state["_bk"] = (json.dumps(bk, ensure_ascii=False).encode("utf-8"), backup_excel(bk), bk["made"])
        except Exception as e:
            st.error(f"Backup nahi ban paya: {e}")
    if st.session_state.get("_bk"):
        js, (xl, n_lr, n_bill), made = st.session_state["_bk"]
        stamp = made[:16].replace(":", "-").replace("T", "_")
        st.success(f"Backup taiyaar ({made[:16].replace('T', ' ')}): **{n_lr} LR**, **{n_bill} Bill**, aur kharcha / payment / advance / EMI ki saari entries.")
        a, b_ = st.columns(2)
        a.download_button("⬇️ Poora Backup (.json) – restore ke liye", js, f"VoiceLR_Backup_{stamp}.json", "application/json",
                          use_container_width=True, key="bk_dl_json")
        b_.download_button("⬇️ Excel (LR + Bill + Hisab) – dekhne ke liye", xl, f"VoiceLR_Data_{stamp}.xlsx",
                           "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet", use_container_width=True, key="bk_dl_xl")
        st.caption("🔒 Password backup file mein nahi jaata. Sign aur stamp ki photo alag se rakhein. JSON file sambhal kar rakhein, isme aapka poora data hai.")
    st.divider()
    st.markdown("#### 2️⃣ Backup se data wapas laayein (Restore)")
    st.caption("Pehle liya hua **.json** backup chunein. File ke LR / Bill software mein wapas aa jayenge. Jo LR abhi software mein hain aur file mein nahi, wo nahi mitenge. Same LR number ho to file wala data lag jayega.")
    up = st.file_uploader("Backup file (.json)", type=["json"], key="bk_up")
    if up is not None:
        try:
            bk = json.loads(up.getvalue().decode("utf-8"))
            assert isinstance(bk, dict) and isinstance(bk.get("rows"), list)
        except Exception:
            st.error("Ye sahi backup file nahi hai. Isi software ka '📦 Backup' wala .json file chunein.")
            return
        n = len([x for x in bk["rows"] if not str(x.get("lr_no", "")).startswith("__")])
        nb = 0
        for x in bk["rows"]:
            try:
                nb += 1 if json.loads(x.get("data") or "{}").get("bill") else 0
            except Exception:
                pass
        st.info(f"File: {str(bk.get('made', ''))[:16].replace('T', ' ')} ka backup – **{n} LR**, **{nb} Bill**.")
        ok = st.checkbox("Haan, main is backup ka data software mein wapas daalna chahta hoon", key="bk_ok")
        if st.button("♻️ Restore karein", type="primary", disabled=not ok, key="bk_restore"):
            try:
                with st.spinner("Data wapas daala ja raha hai..."):
                    cnt = backup_restore(bk)
                st.success(f"✅ {cnt} LR wapas aa gaye. 'Saved LR' / 'Saved Bills' mein dekh lein.")
            except Exception as e:
                st.error(f"Restore nahi ho paya: {e}")

# ===================== REPORTS: PDF + EXCEL =====================
# Har report wahi data dikhati hai jo software mein pehle se hai. table = {"title", "heads": [(naam, chaudai, kism)], "rows", "total"}
# kism: t = likha hua, d = date, c = beech mein, n = ginti, r = rakam. total = True ho to n / r ka jod neeche.
_FULL = {"use_container_width": True}
_XL = "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"

def _rk_txt(v, k):
    if v is None or v == "":
        return ""
    if isinstance(v, dt.date):
        return v.strftime("%d-%m-%Y")
    if k == "r" and isinstance(v, (int, float)):
        return inr(v)
    if k == "n" and isinstance(v, (int, float)):
        return f"{v:,.3f}".rstrip("0").rstrip(".") if v % 1 else f"{int(v)}"
    return re.sub(r"\s*\n\s*", ", ", str(v)).replace("→", "-").replace("₹", "Rs ").replace("–", "-").replace("\u200b", "").strip()

def _rk_total(t):
    out = []
    for i, (_h, _w, k) in enumerate(t["heads"]):
        vs = [r[i] for r in t["rows"] if isinstance(r[i], (int, float))]
        out.append(round(sum(vs), 2) if k in "nr" and vs and _h not in t.get("nosum", ()) else "")
    if out and out[0] == "":
        out[0] = "TOTAL"
    return out

def _rk_head():
    g = lambda k: str(cfg(k) or "").strip()
    return g("COMPANY_NAME"), re.sub(r"\s*\n\s*", ", ", g("COMPANY_ADDRESS")), " | ".join(x for x in (f"GSTIN: {g('GSTIN')}" if g("GSTIN") else "", f"Mob: {g('MOBILES')}" if g("MOBILES") else "") if x)

def _rk_uni(items):
    """Hindi / Gujarati likhawat: har alag shabd-samuh ek chhote page par, font ek hi baar. items = [(html, chaudai, unchai)]"""
    try:
        import pymupdf as mu
    except ImportError:
        import fitz as mu
    buf = io.BytesIO(); wr = mu.DocumentWriter(buf)
    for h, w, ht in items:
        rc = mu.Rect(0, 0, w, ht + 2); dev = wr.begin_page(rc); t = mu.Story(h, user_css="body{margin:0;padding:0}", em=8); t.place(mu.Rect(0, 2, w, ht + 2)); t.draw(dev); wr.end_page()
    wr.close(); d = mu.open("pdf", buf.getvalue())
    return mu, d

@st.cache_data(ttl=900, max_entries=30, show_spinner=False)
def _rk_pdf(head, title, sub, tables, metrics):
    from html import escape
    from reportlab.pdfbase.pdfmetrics import stringWidth
    from reportlab.pdfgen import canvas
    wide = max(sum(h[1] for h in t["heads"]) for t in tables) > 560
    W, H = (842, 595) if wide else (595, 842)
    M, SZ, LH = 24, 7.8, 10.2
    buf = io.BytesIO(); C = canvas.Canvas(buf, pagesize=(W, H)); C.setTitle(title); S_ = {"y": 0.0, "n": 0}; late, wm, lm = [], {}, {}
    DARK, SOFT, ZEB, LINE = (.17, .24, .36), (.88, .91, .95), (.97, .975, .985), (.72, .75, .8)
    def lat(s):
        if s not in lm:
            lm[s] = all(ord(ch) < 256 for ch in s)
        return lm[s]
    def tw(s, sz, b):
        k = (s, sz, b)
        if k not in wm:
            wm[k] = stringWidth(s, "Helvetica-Bold" if b else "Helvetica", sz) if lat(s) else len(s) * sz * .56
        return wm[k]
    def wrap(s, w, sz, b):
        if not s or tw(s, sz, b) <= w:
            return [s]
        out, cur = [], ""
        for word in s.split(" "):
            if tw((cur + " " + word).strip(), sz, b) <= w:
                cur = (cur + " " + word).strip(); continue
            if cur:
                out.append(cur)
            while tw(word, sz, b) > w and len(word) > 1:      # lamba shabd tod do
                k = len(word) - 1
                while k > 1 and tw(word[:k], sz, b) > w:
                    k -= 1
                out.append(word[:k]); word = word[k:]
            cur = word
        return out + ([cur] if cur else [])
    def put(x, y, w, lines, sz, b=False, al="l", col=(0, 0, 0)):
        """y = pehli line ka upar"""
        if all(map(lat, lines)):
            C.setFillColorRGB(*col); C.setFont("Helvetica-Bold" if b else "Helvetica", sz)
            for i, s in enumerate(lines):
                k = tw(s, sz, b); C.drawString(x if al == "l" else x + (w - k) / 2 if al == "c" else x + w - k, H - (y + sz + i * sz * 1.3), s)
        else:
            late.append((S_["n"] - 1, x, y - 1, (f'<p style="margin:0;font-family:sans-serif;font-size:{sz}px;line-height:1.15;{"font-weight:bold;" if b else ""}text-align:{dict(l="left", c="center", r="right")[al]};color:rgb({",".join(str(int(v * 255)) for v in col)})">{escape(" ".join(lines))}</p>', round(w, 1), round(len(lines) * sz * 1.35 + 6, 1))))
    def box(x, y, w, h, fill=None, line=LINE):
        C.setStrokeColorRGB(*line); C.setLineWidth(.5)
        if fill:
            C.setFillColorRGB(*fill)
        C.rect(x, H - y - h, w, h, stroke=1, fill=1 if fill else 0)
    def close():
        if S_["n"]:
            put(M, H - 20, W - 2 * M, [f"Page {S_['n']}"], 7, al="r", col=(.4, .4, .4)); put(M, H - 20, W - 2 * M, [title], 7, col=(.4, .4, .4)); C.showPage()
    def page():
        close(); S_["n"] += 1; S_["y"] = 22
    page()
    put(M, S_["y"], W - 2 * M, [head[0].upper()], 17, True, "c", DARK); S_["y"] += 24
    for s in head[1:]:
        if s:
            ls = wrap(s, W - 2 * M, 8, False); put(M, S_["y"], W - 2 * M, ls, 8, al="c"); S_["y"] += 11 * len(ls)
    S_["y"] += 5; box(M, S_["y"], W - 2 * M, 21, DARK, DARK)
    put(M + 7, S_["y"] + 4, (W - 2 * M) * .6, [title.upper()], 11, True, col=(1, 1, 1)); put(M + (W - 2 * M) * .5, S_["y"] + 5, (W - 2 * M) * .5 - 7, wrap(sub, (W - 2 * M) * .5 - 7, 9, True)[:1], 9, True, "r", (1, 1, 1)); S_["y"] += 27
    if metrics:
        w = (W - 2 * M) / len(metrics)
        for i, (a, v) in enumerate(metrics):
            box(M + i * w, S_["y"], w, 31, SOFT); put(M + i * w, S_["y"] + 4, w, [str(a)], 7.5, al="c"); put(M + i * w, S_["y"] + 14, w, [v if isinstance(v, str) else "Rs " + inr(v)], 11, True, "c", (.72, .1, .1) if not isinstance(v, str) and v < 0 else (0, 0, 0))
        S_["y"] += 38
    for t in tables:
        hs = t["heads"]; k = (W - 2 * M) / sum(h[1] for h in hs); ws = [h[1] * k for h in hs]; sz = SZ if k >= .8 else max(5.8, SZ * k / .8); lh = sz * 1.31      # bahut column = chhote akshar
        need = [tw("00-00-0000", sz, False) + 6.5 if h[2] == "d" else 0 for h in hs]; short = sum(max(0, n - w) for n, w in zip(need, ws)); free = sum(w for n, w, h in zip(need, ws, hs) if h[2] == "t") or 1      # date ek hi line mein
        ws = [max(n, w) if n else w - short * w / free if h[2] == "t" else w for n, w, h in zip(need, ws, hs)]; al = [dict(r="r", n="r", d="c", c="c").get(h[2], "l") for h in hs]
        def header():
            ls = [wrap(h[0], w - 5, sz, True) for h, w in zip(hs, ws)]; hh = max(map(len, ls)) * lh + 6; x = M
            for l_, w in zip(ls, ws):
                box(x, S_["y"], w, hh, DARK); put(x + 2.5, S_["y"] + 2.5, w - 5, l_, sz, True, "c", (1, 1, 1)); x += w
            S_["y"] += hh
        if S_["y"] > H - 95:
            page()
        if t.get("title"):
            put(M, S_["y"], W - 2 * M, [t["title"]], 10, True, col=DARK); S_["y"] += 16
        header()
        body = [(r, False) for r in t["rows"]] + ([(_rk_total(t), True)] if t.get("total") and t["rows"] else [])
        if not t["rows"]:
            put(M, S_["y"] + 5, W - 2 * M, ["Is samay mein koi entry nahi."], 8.5); S_["y"] += 20
        for n, (r, tot) in enumerate(body):
            ls = [wrap(_rk_txt(v, h[2]), w - 5, sz, tot) for v, h, w in zip(r, hs, ws)]; hh = max(max(map(len, ls)), 1) * lh + 4.5
            if S_["y"] + hh > H - 30:
                page(); header()
            x = M
            for i, (l_, w) in enumerate(zip(ls, ws)):
                box(x, S_["y"], w, hh, SOFT if tot else ZEB if n % 2 else None)
                put(x + 2.5, S_["y"] + 1.5, w - 5, l_, sz, tot, al[i], (.72, .1, .1) if hs[i][2] == "r" and isinstance(r[i], (int, float)) and r[i] < 0 else (0, 0, 0)); x += w
            S_["y"] += hh
        S_["y"] += 13
    close(); C.save()
    if not late:
        return buf.getvalue()
    uq = list(dict.fromkeys(x[3] for x in late)); mu, src = _rk_uni(uq); ix = {u: i for i, u in enumerate(uq)}; doc = mu.open("pdf", buf.getvalue())
    for pn, x, y, it in late:
        if ix[it] < src.page_count:
            doc[pn].show_pdf_page(mu.Rect(x, y, x + it[1], y + it[2] + 2), src, ix[it])
    try:
        doc.subset_fonts()
    except Exception:
        pass
    return doc.tobytes(garbage=3, deflate=True)

@st.cache_data(ttl=900, max_entries=30, show_spinner=False)
def _rk_xlsx(head, title, sub, tables, metrics):
    from openpyxl import Workbook
    from openpyxl.styles import Alignment, Border, Font, PatternFill, Side
    from openpyxl.utils import get_column_letter as GL
    s_ = Side(style="thin", color="B5BBC6"); bx = Border(left=s_, right=s_, top=s_, bottom=s_); F = lambda **k: Font(name="Arial", **k)
    wb = Workbook(); wb.remove(wb.active); used = set()
    def text(c, v):
        c.value = v
        if isinstance(v, str):
            c.data_type = "s"      # naam formula na ban jaaye
    for t in tables:
        nm = re.sub(r"[\[\]:*?/\\']", " ", t.get("sheet") or t.get("title") or title)[:28].strip() or "Report"; b, i = nm, 2
        while nm.lower() in used:
            nm = f"{b[:25]} {i}"; i += 1
        used.add(nm.lower()); ws = wb.create_sheet(nm); hs = t["heads"]; nc = max(len(hs), 2)
        top = [(head[0].upper(), 15, True), (head[1], 9, False), (head[2], 9, False), (f"{title.upper()}   ({sub})" if sub else title.upper(), 11.5, True)] + ([(t["title"], 10.5, True)] if t.get("title") and t["title"].upper() != title.upper() else [])
        for r, (v, sz, bold) in enumerate(top, 1):
            ws.merge_cells(start_row=r, start_column=1, end_row=r, end_column=nc); c = ws.cell(r, 1); text(c, v); c.font = F(size=sz, bold=bold); c.alignment = Alignment(horizontal="center", vertical="center", wrap_text=True)
            ws.row_dimensions[r].height = 24 if r == 1 else 17
        r0 = len(top) + 1
        for i, (h, w, _k) in enumerate(hs, 1):
            c = ws.cell(r0, i); text(c, h); c.font = F(size=10, bold=True, color="FFFFFF"); c.fill = PatternFill("solid", fgColor="2B3D5C"); c.border = bx; c.alignment = Alignment(horizontal="center", vertical="center", wrap_text=True)
            ws.column_dimensions[GL(i)].width = max(9, w / 5.2)
        ws.row_dimensions[r0].height = 30
        n = r0
        for row in t["rows"]:
            n += 1
            for i, v in enumerate(row, 1):
                k = hs[i - 1][2]; c = ws.cell(n, i); text(c, None if v == "" else v); c.border = bx; c.font = F(size=10)
                c.alignment = Alignment(vertical="center", wrap_text=k == "t", horizontal="center" if k in "cd" else "right" if k in "nr" else None)
                c.number_format = {"r": "#,##0.00", "n": "#,##0.###", "d": "dd-mm-yyyy"}.get(k, "@")
                if k == "n" and isinstance(v, (int, float)) and not v % 1:
                    c.number_format = "#,##0"
        if t.get("total") and t["rows"]:
            for i, v in enumerate(_rk_total(t), 1):
                c = ws.cell(n + 1, i); c.border = bx; c.font = F(size=10, bold=True); c.fill = PatternFill("solid", fgColor="E1E7F0")
                if isinstance(v, (int, float)):
                    c.value = f"=SUM({GL(i)}{r0 + 1}:{GL(i)}{n})"; c.number_format = "#,##0.00" if hs[i - 1][2] == "r" else "#,##0.###" if v % 1 else "#,##0"
                elif v:
                    text(c, v)
        ws.freeze_panes = f"A{r0 + 1}"; ws.page_setup.paperSize = 9; ws.page_setup.orientation = "landscape" if len(hs) > 7 else "portrait"
        ws.page_setup.fitToWidth, ws.page_setup.fitToHeight = 1, 0; ws.sheet_properties.pageSetUpPr.fitToPage = True; ws.print_title_rows = f"{r0}:{r0}"
        if t["rows"]:
            ws.auto_filter.ref = f"A{r0}:{GL(len(hs))}{n}"
    buf = io.BytesIO(); wb.save(buf)
    return buf.getvalue()

def rk_buttons(title, sub, tables, metrics=(), key="rk", xl=True):
    """PDF + Excel download button."""
    fn = re.sub(r"[\s\\/:*?\"<>|&%#.,()=]+", "_", f"{title}_{sub}").strip("_")[:90]; cs = st.columns(2) if xl else [st]
    a = (_rk_head(), title, sub, tables, tuple(metrics))
    try:
        cs[0].download_button("📄 PDF download karein", _rk_pdf(*a), file_name=fn + ".pdf", mime="application/pdf", type="primary", key=key + "_pdf", **_FULL)
    except Exception as e:
        cs[0].error(f"PDF nahi bani: {e}")
    if xl:
        cs[1].download_button("📥 Excel download karein", _rk_xlsx(*a), file_name=fn + ".xlsx", mime=_XL, key=key + "_xl", **_FULL)

def rk_show(title, sub, tables, metrics=(), key="rk"):
    """Report screen par + PDF / Excel button."""
    if metrics:
        for c, (n, v) in zip(st.columns(len(metrics)), metrics):
            c.metric(n, v if isinstance(v, str) else f"₹ {inr(v)}")
    rk_buttons(title, sub, tables, metrics, key)
    for i, t in enumerate(tables):
        if t.get("title"):
            st.markdown(f"**{t['title']}**")
        if not t["rows"]:
            st.info("Is samay mein koi entry nahi."); continue
        rows = t["rows"] + ([_rk_total(t)] if t.get("total") else [])
        st.dataframe(pd.DataFrame([[_rk_txt(v, h[2]) for v, h in zip(r, t["heads"])] for r in rows], columns=[h[0] for h in t["heads"]]), hide_index=True, key=f"{key}_{i}", **_FULL)

def rk_df_table(df, title="", total=True):
    """DataFrame se report table: number wale khaane = rakam."""
    hs = []
    for c in df.columns:
        num_ = pd.api.types.is_numeric_dtype(df[c]); ln = max([len(str(c))] + [min(len(_rk_txt(v, "r" if num_ else "t")), 34) for v in df[c]])
        hs.append((str(c), max(38, ln * 4.6), ("n" if pd.api.types.is_integer_dtype(df[c]) else "r") if num_ else "t"))
    return {"title": title, "nosum": ("Din",), "heads": hs, "rows": [[None if v is None or v != v else v.item() if hasattr(v, "item") else v for v in r] for r in df.itertuples(index=False)], "total": total and any(h[2] in "nr" for h in hs)}

def _rk_ft(r):
    return re.sub(r"[^a-z]", "", str(r.get("ftype") or "").lower())

def _rk_tot(r):
    return round(float(lr_total(r)), 2)

def _rk_got(r):
    """LR par mila paisa: advance; Paid LR = poora."""
    a = num(r.get("advance"))
    return max(a, _rk_tot(r)) if _rk_ft(r) in ("paid", "prepaid") else a

def _rk_goods(r):
    d = str(r.get("descr") or "").strip()
    return d or ", ".join(dict.fromkeys(str(i.get("descr") or "").strip() for i in r.get("items") or [] if str(i.get("descr") or "").strip()))

def _rk_pk(r):
    return sum(num(i.get("packages")) for i in r.get("items") or []) if r.get("items") else num(r.get("packages"))

def _rk_no(r):
    return [int(x) if x.isdigit() else x.lower() for x in re.split(r"(\d+)", str(r.get("lr_no") or ""))]

def _rk_period(key, first="Is mahina", every=False):
    """(kab se, kab tak) - na bane to None"""
    today = dt.date.today(); fy0 = today.year - (today.month < 4)
    o = ["Is mahina", "Mahina chunein", "Financial year", "Apni dates"] + (["Shuru se aaj tak"] if every else [])
    m = st.radio("Kis samay ki report?", o, index=o.index(first), horizontal=True, key=key + "m")
    if m == "Is mahina":
        return today.replace(day=1), today
    if m == "Mahina chunein":
        ms = [dt.date(today.year + (today.month - 1 - k) // 12, (today.month - 1 - k) % 12 + 1, 1) for k in range(36)]
        a = st.selectbox("Mahina", ms, format_func=lambda x: x.strftime("%B %Y"), key=key + "mm")
        return a, dt.date(a.year + a.month // 12, a.month % 12 + 1, 1) - dt.timedelta(days=1)
    if m == "Financial year":
        y = st.selectbox("Financial year", [fy0 - k for k in range(5)], format_func=lambda y: f"{y}-{str(y + 1)[2:]}", key=key + "fy")
        return dt.date(y, 4, 1), dt.date(y + 1, 3, 31)
    if m == "Apni dates":
        c1, c2 = st.columns(2)
        a = c1.date_input("Kab se", value=today.replace(day=1), format="DD-MM-YYYY", key=key + "a"); z = c2.date_input("Kab tak", value=today, format="DD-MM-YYYY", key=key + "z")
        if z < a:
            st.error("'Kab tak' ki date 'Kab se' ke baad honi chahiye."); return None
        return a, z
    return dt.date(2000, 1, 1), dt.date(2100, 1, 1)

def _rk_sub(p):
    return "Shuru se aaj tak" if p[0].year == 2000 else f"{p[0]:%d-%m-%Y} se {p[1]:%d-%m-%Y}"

def _rk_iso(x):
    try:
        return dt.date.fromisoformat(str(x)[:10])
    except ValueError:
        return None

# ---------- LR list ----------
def _rk_nb(t):
    """Payment alag likha jaata hai, isliye LR list mein baaki nahi dikhate (sahi baaki: Ledger / Party baaki)."""
    if not True:
        return t
    ix = [i for i, h in enumerate(t["heads"]) if h[0] != "Baaki Rs"]
    return {**t, "heads": [("LR par mila Rs" if h[0] == "Mila Rs" else h[0], *h[1:]) for h in t["heads"] if h[0] != "Baaki Rs"], "rows": [[r[i] for i in ix] for r in t["rows"]]}

def rk_lr_table(rows, title="LR list"):
    return _rk_nb({"title": title, "total": True, "heads": [("Date", 54, "d"), ("LR No", 48, "t"), ("Consignor", 116, "t"), ("Consignee", 118, "t"), ("From", 62, "t"), ("To", 62, "t"), ("Truck", 66, "t"), ("Maal", 84, "t"), ("Pkgs", 34, "n"), ("Weight", 46, "t"),
            ("Bhada type", 42, "c"), ("Total Rs", 62, "r"), ("Mila Rs", 58, "r"), ("Baaki Rs", 62, "r")],
            "rows": [[_lr_date(r) or "", str(r["lr_no"]), r.get("consignor", ""), r.get("consignee", ""), r.get("frm", ""), r.get("to", ""), str(r.get("truck") or "").upper(), _rk_goods(r), _rk_pk(r), wtxt(r), str(r.get("ftype") or ""),
                      _rk_tot(r), _rk_got(r), round(_rk_tot(r) - _rk_got(r), 2)] for r in sorted(rows, key=lambda r: (_lr_date(r) or dt.date.max, _rk_no(r)))]})

def rk_lr_day(rows):
    by, bm = {}, {}
    for r in rows:
        d = _lr_date(r)
        if d:
            for g, k in ((by, d), (bm, d.replace(day=1))):
                x = g.setdefault(k, [0, 0.0, 0.0]); x[0] += 1; x[1] += _rk_tot(r); x[2] += _rk_got(r)
    H = lambda n, k: [(n, 90, k), ("LR", 50, "n"), ("Total Rs", 100, "r"), ("Mila Rs", 100, "r"), ("Baaki Rs", 100, "r")]
    f = lambda v: [v[0], round(v[1], 2), round(v[2], 2), round(v[1] - v[2], 2)]
    return [_rk_nb(t) for t in [{"title": "Month-wise", "total": True, "heads": H("Mahina", "t"), "rows": [[k.strftime("%B %Y")] + f(v) for k, v in sorted(bm.items())]},
            {"title": "Day-wise", "total": True, "heads": H("Date", "d"), "rows": [[k] + f(v) for k, v in sorted(by.items())]}]]

def rk_lr_pdf(rows, a, z, key="rklr"):
    """Purani LR report ke saath PDF button."""
    rk_buttons("LR Report", _rk_sub((a, z)), rk_lr_day(rows) + [rk_lr_table(rows)], (), key, xl=False)

def rk_reg_pdf(rows, period, key="rkreg"):
    rk_buttons("LR Register", period, [{"title": "", "heads": [("SN", 26, "n"), ("Date", 54, "d"), ("LR No", 56, "t"), ("Consignor", 150, "t"), ("Consignee", 150, "t"), ("From", 76, "t"), ("To", 76, "t"), ("Truck No", 74, "t")],
                "rows": [[i + 1, _rk_iso(r.get("date")) or str(r.get("date") or ""), str(r.get("lr_no", "")), r.get("consignor", ""), r.get("consignee", ""), r.get("frm", ""), r.get("to", ""), str(r.get("truck") or "").upper()] for i, r in enumerate(rows)]}], (), key, xl=False)

# ---------- Invoice report ----------
def _rk_calc(b):
    """(rakam GST ke bina, GST, GST kaun bharega, bill total)"""
    rate, _i, taxable, tax, grand = tax_calc(b); m = tax_mode(b.get("tax")); return round(taxable, 2), round(tax, 2) if m.startswith("FCM") else 0.0, "" if m == "NONE" or not rate else f"RCM {rate:g}%" if m.startswith("RCM") else f"{rate:g}%", round(grand, 2)

def _rk_blrs(r, b):
    return [str(x) for x in (b.get("lrs") or [y.get("lr_no") for y in b.get("rows") or b.get("lines") or [] if isinstance(y, dict)]) if str(x or "").strip()] or [str(r["lr_no"])]

def rk_invoice():
    st.subheader("🧾 Invoice Report")
    p = _rk_period("rki_")
    if not p:
        return
    rows = [(r, r["bill"], _rk_iso(r["bill"].get("inv_date")) or _lr_date(r)) for r in lr_all(True) if (r.get("bill") or {}).get("inv_no")]
    rows = sorted([x for x in rows if x[2] and p[0] <= x[2] <= p[1]], key=lambda x: (x[2], _rk_no({"lr_no": x[1]["inv_no"]})))
    ps = {}
    for _r, b, _d in rows:
        ps.setdefault(_pkey(b.get("buyer")), str(b.get("buyer") or "").strip())
    who = st.selectbox("Party", [""] + sorted(ps, key=lambda k: ps[k].lower()), key="rki_p", format_func=lambda k: ps.get(k, "Sabhi party"))
    if who:
        rows = [x for x in rows if _pkey(x[1].get("buyer")) == who]
    T, by, bm = [], {}, {}
    for r, b, d in rows:
        amt, gst, how, tot = _rk_calc(b); T.append([str(b["inv_no"]), d, str(b.get("buyer") or ""), str(b.get("buyer_gstin") or ""), ", ".join(_rk_blrs(r, b)), amt, gst, how, tot])
        for g, k in ((by, _pkey(b.get("buyer"))), (bm, d.replace(day=1))):
            x = g.setdefault(k, [0, 0.0, 0.0, 0.0]); x[0] += 1; x[1] += amt; x[2] += gst; x[3] += tot
    f = lambda v: [v[0]] + [round(y, 2) for y in v[1:]]
    H = [("Bill", 45, "n"), ("Rakam Rs", 90, "r"), ("GST Rs", 80, "r"), ("Bill Total Rs", 95, "r")]
    ts = [{"title": "Invoice list", "total": True, "heads": [("Invoice No", 66, "t"), ("Date", 54, "d"), ("Party (Bill to)", 150, "t"), ("GSTIN", 92, "t"), ("LR No", 96, "t"), ("Rakam Rs", 74, "r"), ("GST Rs", 62, "r"), ("GST", 58, "c"), ("Bill Total Rs", 78, "r")], "rows": T},
          {"title": "Party-wise", "total": True, "heads": [("Party", 220, "t")] + H, "rows": [[ps[k]] + f(v) for k, v in sorted(by.items(), key=lambda x: -x[1][3])]},
          {"title": "Month-wise", "total": True, "heads": [("Mahina", 220, "t")] + H, "rows": [[k.strftime("%B %Y")] + f(v) for k, v in sorted(bm.items())]}]
    rk_show("Invoice Report" + (f" - {ps[who]}" if who else ""), _rk_sub(p), ts if T else ts[:1], (("Kul bill", str(len(T))), ("Rakam (bina GST)", round(sum(x[5] for x in T), 2)), ("GST", round(sum(x[6] for x in T), 2)), ("Bill Total", round(sum(x[8] for x in T), 2))), "rki")
    if any(str(x[7]).startswith("RCM") for x in T):
        st.caption("RCM wala GST party khud bharti hai, isliye wo Bill Total mein nahi juda.")

# ---------- Consignor / Consignee ledger aur party-wise baaki ----------
def _rk_payer(r):
    return str(r.get("consignee") or r.get("consignor") or "").strip()

def _rk_book():
    """Har entry: party, date, LR/Bill, vivran, rakam (Dr), mila (Cr). Bill bana ho to bill wali party aur bill ki rakam, warna consignee."""
    rows = lr_all(True); ent, billed = [], {}
    for r in rows:
        b = r.get("bill") or {}
        if not b.get("inv_no"):
            continue
        amt, _g, _h, tot = _rk_calc(b); ls = [x for x in b.get("lines") or b.get("rows") or [] if isinstance(x, dict)]
        w = {_norm_no(x.get("lr_no")): num(x.get("amount")) + num(x.get("oth")) for x in ls}; nos = _rk_blrs(r, b)
        for n in nos:
            k = _norm_no(n); billed[k] = {"party": str(b.get("buyer") or "").strip(), "inv": str(b["inv_no"]), "amt": round(tot * w[k] / sum(w.values()), 2) if sum(w.values()) and k in w else round(tot / len(nos), 2)}
        ent.append({"party": str(b.get("buyer") or "").strip(), "date": _rk_iso(b.get("inv_date")) or _lr_date(r) or dt.date.today(), "o": 0, "no": f"Bill {b['inv_no']}", "txt": "LR " + ", ".join(nos), "dr": tot, "cr": 0.0})
        if num(b.get("amt_recd")):
            ent.append({"party": str(b.get("buyer") or "").strip(), "date": _rk_iso(b.get("inv_date")) or _lr_date(r) or dt.date.today(), "o": 2, "no": f"Bill {b['inv_no']}", "txt": "Bill par mila", "dr": 0.0, "cr": num(b["amt_recd"])})
    for r in rows:
        k = _norm_no(r["lr_no"]); b = billed.get(k); d = _lr_date(r) or dt.date.today(); due = b["amt"] if b else _rk_tot(r); who = b["party"] if b else _rk_payer(r)
        way = f"{r.get('frm', '')} - {r.get('to', '')}".strip(" -"); txt = " | ".join(x for x in (way, str(r.get("truck") or "").upper(), _rk_goods(r)) if x)
        if not b and due:
            ent.append({"party": who, "date": d, "o": 0, "no": f"LR {r['lr_no']}", "txt": txt, "dr": due, "cr": 0.0})
        got = max(num(r.get("advance")), due) if _rk_ft(r) in ("paid", "prepaid") else num(r.get("advance"))
        if got:
            ent.append({"party": who, "date": d, "o": 1, "no": f"LR {r['lr_no']}", "txt": "Bhada mila (Paid)" if _rk_ft(r) in ("paid", "prepaid") else "LR par advance mila", "dr": 0.0, "cr": got})
    book = fin_book(rows, fin_all()); md = book["money"]; paid = {_norm_no(r["lr_no"]) for r in rows if r.get("ftype") == "Paid"}; tp = {}
    for e in fin_all():
        if e.get("kind") != "pay":
            continue
        ks = [_norm_no(x) for x in e.get("lrs") or [] if _norm_no(x) in md]; who = md[ks[0]]["party"] if ks else e.get("party")
        if ks and all(k in paid for k in ks):
            continue
        if e.get("trip") in book["rid"]:
            t = book["rid"][e["trip"]]; tp[id(t)] = tp.get(id(t), 0) + num(e.get("amount")); who = md[_norm_no(t["lrs"][0]["lr_no"])]["party"] if t["lrs"] else t["reg"][0].get("party")
        ent.append({"party": str(who or "").strip(), "date": _rk_iso(e.get("date")) or dt.date.today(), "o": 2, "no": f"Bill {e['bill']}" if e.get("bill") else "LR " + ", ".join(map(str, e["lrs"])) if e.get("lrs") else "Payment",
                    "txt": " | ".join(x for x in ("Payment mila", str(e.get("mode") or ""), str(e.get("note") or "")) if x), "dr": 0.0, "cr": num(e.get("amount"))})
    for t in book["trips"]:      # Trip Register ka apna bhada
        cr = round(t["xg"] - tp.get(id(t), 0), 2)
        if t["xi"] or cr:
            ent.append({"party": str((md[_norm_no(t["lrs"][0]["lr_no"])]["party"] if t["lrs"] else t["reg"][0].get("party")) or "").strip(), "date": t["date"], "o": 0, "no": "Trip Register", "txt": f"{t['name']} | {t['route']}", "dr": t["xi"], "cr": cr})
    return rows, ent, billed

def _rk_names(rows, role):
    out = {}
    for r in rows:
        for n in ([r.get("consignor")] if role != "Consignee" else []) + ([r.get("consignee")] if role != "Consignor" else []) + ([(r.get("bill") or {}).get("buyer")] if role == "Sabhi party" else []):
            if str(n or "").strip():
                out.setdefault(_pkey(n), str(n).strip())
    return out

def rk_ledger():
    st.subheader("📗 Consignor / Consignee Ledger")
    role = st.radio("Kiska ledger?", ["Consignor", "Consignee", "Sabhi party"], horizontal=True, key="rkl_r")
    rows, ent, billed = _rk_book(); names = _rk_names(rows, role)
    if not names:
        st.info("Abhi koi party kisi saved LR mein nahi hai."); return
    if st.session_state.get("rkl_p") not in names:
        st.session_state["rkl_p"] = None
    pk = st.selectbox("Party chunein", sorted(names, key=lambda k: names[k].lower()), index=None, key="rkl_p", format_func=lambda k: names.get(k, ""), placeholder="Naam type karke dhoondhein")
    p = _rk_period("rkl_", "Financial year", True)
    if not pk or not p:
        return
    mine = [e for e in ent if _pkey(e["party"]) == pk]
    if st.checkbox("Jin LR ka bhada doosri party degi wo bhi dikhayein (rakam nahi judegi)", value=True, key="rkl_e"):
        for r in rows:
            b = billed.get(_norm_no(r["lr_no"])); who = b["party"] if b else _rk_payer(r)
            if _pkey(who) != pk and pk in (_pkey(r.get("consignor")), _pkey(r.get("consignee"))):
                mine.append({"date": _lr_date(r) or dt.date.today(), "o": 0, "no": f"LR {r['lr_no']}", "txt": f"{r.get('frm', '')} - {r.get('to', '')} | Bhada {who} dega", "dr": 0.0, "cr": 0.0})
    mine.sort(key=lambda e: (e["date"], e["o"], e["no"]))
    op = bal = round(sum(e["dr"] - e["cr"] for e in mine if e["date"] < p[0]), 2); T = [["", "", "Opening balance", None, None, op]] if p[0].year > 2000 else []
    for e in mine:
        if p[0] <= e["date"] <= p[1]:
            bal = round(bal + e["dr"] - e["cr"], 2); T.append([e["date"], e["no"], e["txt"], e["dr"] or None, e["cr"] or None, bal])
    dr, cr = (round(sum(x[i] or 0 for x in T), 2) for i in (3, 4))
    rk_show(f"Ledger - {names[pk]}", _rk_sub(p), [{"title": "", "sheet": "Ledger", "total": True, "nosum": ("Baaki Rs",), "heads": [("Date", 54, "d"), ("LR / Bill", 74, "t"), ("Vivran", 210, "t"), ("Rakam Rs (Dr)", 74, "r"), ("Mila Rs (Cr)", 74, "r"), ("Baaki Rs", 74, "r")], "rows": T}],
            (("Opening", op), ("Rakam", dr), ("Mila", cr), ("Lena baaki" if bal >= 0 else "Party ka jama", abs(bal))), "rkl")
    st.caption("Baaki mein minus (-) ka matlab party ka paisa jama hai. Bill bana ho to bill wali party ka naam aur bill ki rakam, warna consignee ka. Mila = LR ka advance, Paid LR aur likhe hue payment.")

def rk_due():
    st.subheader("👥 Party-wise baaki")
    _rows, ent, _b = _rk_book(); g = {}
    for e in ent:
        x = g.setdefault(_pkey(e["party"]), [e["party"] or "(naam nahi likha)", 0.0, 0.0]); x[1] += e["dr"]; x[2] += e["cr"]
    only = st.checkbox("Sirf jinse paisa baaki hai", value=True, key="rkd_o")
    T = sorted([[x[0], round(x[1], 2), round(x[2], 2), round(x[1] - x[2], 2)] for x in g.values() if not only or x[1] - x[2] > .5], key=lambda x: -x[3])
    rk_show("Party-wise baaki", f"{dt.date.today():%d-%m-%Y} tak", [{"title": "", "sheet": "Party baaki", "total": True, "heads": [("Party", 240, "t"), ("Kul rakam Rs", 95, "r"), ("Mil chuka Rs", 95, "r"), ("Baaki Rs", 95, "r")], "rows": T}], (("Party", str(len(T))), ("Kul baaki", round(sum(x[3] for x in T), 2))), "rkd")
    st.caption("Bill bana ho to bill wali party ka naam aur bill ki rakam, warna consignee ka. Mila = LR ka advance, Paid LR aur likhe hue payment.")

# ---------- Truck-wise ----------
def _rk_trucks(r):
    """{key: naam}"""
    return {re.sub(r"[^A-Z0-9]", "", str(x).upper()): str(x).strip().upper() for x in [r.get("truck")] if re.sub(r"[^A-Z0-9]", "", str(x).upper())}

def rk_truck():
    st.subheader("🚛 Truck-wise Report")
    p = _rk_period("rkt_")
    if not p:
        return
    rows = [r for r in lr_all() if _lr_date(r) and p[0] <= _lr_date(r) <= p[1]]; g, nm = {}, {}
    for r in rows:
        for k, n in (_rk_trucks(r) or {"": "(truck nahi likha)"}).items():
            nm.setdefault(k, n); g.setdefault(k, []).append(r)
    tk = st.selectbox("Truck", ["*"] + sorted(k for k in g if k), key="rkt_t", format_func=lambda k: "Sabhi truck" if k == "*" else nm.get(k, k))
    if tk != "*" and tk in g:
        L = g[tk]; t = rk_lr_table(L, "")
        rk_show(f"Truck Report - {nm[tk]}", _rk_sub(p), [t], (("LR", str(len(L))), ("Total", round(sum(map(_rk_tot, L)), 2)), ("LR par mila", round(sum(map(_rk_got, L)), 2))), "rkt1"); return
    T = [[nm[k], len(v), _rk_pk_sum(v), ", ".join(dict.fromkeys(str(r.get("to") or "").strip() for r in v if r.get("to"))), max(map(_lr_date, v)), round(sum(map(_rk_tot, v)), 2), round(sum(map(_rk_got, v)), 2), round(sum(_rk_tot(r) - _rk_got(r) for r in v), 2)] for k, v in sorted(g.items(), key=lambda x: (x[0] == "", x[0]))]
    rk_show("Truck-wise Report", _rk_sub(p), [_rk_nb({"title": "", "sheet": "Truck-wise", "total": True, "heads": [("Truck", 84, "t"), ("LR", 34, "n"), ("Pkgs", 44, "n"), ("Kahan gaya", 170, "t"), ("Aakhri LR", 56, "d"), ("Total Rs", 74, "r"), ("Mila Rs", 74, "r"), ("Baaki Rs", 74, "r")], "rows": T})],
            (("Truck", str(len([k for k in g if k]))), ("LR", str(len(rows))), ("Total", round(sum(map(_rk_tot, rows)), 2))), "rkt")

def _rk_pk_sum(v):
    return round(sum(map(_rk_pk, v)), 2)

# ---------- Kharcha, Profit & Loss, Payment (wahi hisab jo Hisab / Profit page par hai) ----------
def _rk_fin():
    rows, fins = lr_all(), fin_all()
    return rows, fins, fin_book(rows, fins)

def _rk_exps(sl):
    return fin_exps(sl)

def rk_pl():
    st.subheader("📈 Profit & Loss")
    p = _rk_period("rkp_", "Financial year")
    if not p:
        return
    _r, _f, book = _rk_fin(); today = dt.date.today(); m = p[0].replace(day=1); T, cat = [], {}
    while m <= p[1]:
        nx = dt.date(m.year + m.month // 12, m.month % 12 + 1, 1); s = fin_slice(book, max(m, p[0]), min(nx - dt.timedelta(days=1), p[1]))["sum"]
        if s["income"] or s["exp"] or m <= today:
            T.append([m.strftime("%B %Y"), s["income"], s["exp"], s["profit"]])
        m = nx
    sl = fin_slice(book, *p); s = sl["sum"]
    for e, _t in _rk_exps(sl):
        cat[e.get("cat") or "Doosra"] = cat.get(e.get("cat") or "Doosra", 0) + num(e.get("amount"))
    tr = {}
    for t in sl["trips"]:
        x = tr.setdefault(t["truck"], [t["name"] or "(truck nahi likha)", 0, 0.0, 0.0]); x[1] += 1; x[2] += t["income"]; x[3] += t["cost"]
    for e in sl["loose"]:
        x = tr.setdefault(truck_key(e.get("truck")) or "~", [str(e.get("truck") or "").upper() or "Office / aam kharcha", 0, 0.0, 0.0]); x[3] += num(e.get("amount"))
    rk_show("Profit and Loss", _rk_sub(p), [{"title": "Month-wise", "total": True, "heads": [("Mahina", 150, "t"), ("Kamai Rs", 100, "r"), ("Kharcha Rs", 100, "r"), ("Profit / Loss Rs", 110, "r")], "rows": T},
            {"title": "Kharcha kis cheez mein", "total": True, "heads": [("Kharcha", 250, "t"), ("Amount Rs", 110, "r")], "rows": [[k, round(v, 2)] for k, v in sorted(cat.items(), key=lambda x: -x[1])]},
            {"title": "Truck-wise profit", "total": True, "heads": [("Truck", 150, "t"), ("Trip", 50, "n"), ("Kamai Rs", 95, "r"), ("Kharcha Rs", 95, "r"), ("Profit / Loss Rs", 105, "r")], "rows": [[x[0], x[1], round(x[2], 2), round(x[3], 2), round(x[2] - x[3], 2)] for _k, x in sorted(tr.items())]}],
            (("Kul Kamai", s["income"]), ("Kul Kharcha", s["exp"]), ("Net Profit" if s["profit"] >= 0 else "Nuksaan", s["profit"])), "rkp")
    st.caption("Kamai = bhada GST ke bina (bill bana ho to bill ki rakam). Trip ka kharcha us trip ki date mein gina jaata hai.")

def rk_exp():
    st.subheader("💸 Kharcha (Expense) Report")
    p = _rk_period("rke_")
    if not p:
        return
    _r, _f, book = _rk_fin(); X = _rk_exps(fin_slice(book, *p)); tks, cats = {}, sorted({e.get("cat") or "Doosra" for e, _ in X})
    for e, _t in X:
        tks.setdefault(truck_key(e.get("truck")), str(e.get("truck") or "").upper() or "Office / aam")
    a, b = st.columns(2)
    tk = a.selectbox("Truck", ["*"] + sorted(tks), key="rke_t", format_func=lambda k: "Sabhi" if k == "*" else tks.get(k, k)); ct = b.selectbox("Kharcha", ["*"] + cats, key="rke_c", format_func=lambda k: "Sabhi" if k == "*" else k)
    X = [(e, t) for e, t in X if tk in ("*", truck_key(e.get("truck"))) and ct in ("*", e.get("cat") or "Doosra")]
    def grp(f):
        g = {}
        for e, _t in X:
            x = g.setdefault(f(e), [0, 0.0]); x[0] += 1; x[1] += num(e.get("amount"))
        return [[k, v[0], round(v[1], 2)] for k, v in sorted(g.items(), key=lambda x: -x[1][1])]
    H = lambda n: [(n, 240, "t"), ("Entry", 60, "n"), ("Amount Rs", 110, "r")]
    rk_show("Expense Report" + ("" if tk == "*" else f" - {tks[tk]}") + ("" if ct == "*" else f" - {ct}"), _rk_sub(p),
            [{"title": "Kharcha kis cheez mein", "total": True, "heads": H("Kharcha"), "rows": grp(lambda e: e.get("cat") or "Doosra")}, {"title": "Truck-wise kharcha", "total": True, "heads": H("Truck"), "rows": grp(lambda e: str(e.get("truck") or "").upper() or "Office / aam")},
             {"title": "Saari entries", "total": True, "heads": [("Date", 54, "d"), ("Kharcha", 104, "t"), ("Truck", 72, "t"), ("Trip", 130, "t"), ("Detail", 150, "t"), ("Kaise", 44, "c"), ("Amount Rs", 72, "r")],
              "rows": [[_rk_iso(e.get("date")) or "", e.get("cat") or "Doosra", str(e.get("truck") or "").upper(), t["route"] if t else "", exp_note(e), e.get("mode") or "", num(e.get("amount"))] for e, t in sorted(X, key=lambda x: str(x[0].get("date")))]}],
            (("Entry", str(len(X))), ("Kul kharcha", round(sum(num(e.get("amount")) for e, _ in X), 2))), "rke")

def rk_pay():
    st.subheader("💰 Payment Report")
    p = _rk_period("rky_")
    if not p:
        return
    rows, fins, _b = _rk_fin(); L = [e for e in fins if e.get("kind") == "pay" and _rk_iso(e.get("date")) and p[0] <= _rk_iso(e["date"]) <= p[1]]; ps = {}
    for e in L:
        ps.setdefault(_pkey(e.get("party")), str(e.get("party") or "").strip() or "(naam nahi likha)")
    who = st.selectbox("Party", ["*"] + sorted(ps), key="rky_p", format_func=lambda k: "Sabhi party" if k == "*" else ps.get(k, k)); L = [e for e in L if who in ("*", _pkey(e.get("party")))]; g = {}
    for e in L:
        x = g.setdefault(_pkey(e.get("party")), [0, 0.0]); x[0] += 1; x[1] += num(e.get("amount"))
    A = [r for r in rows if _rk_got(r) and _lr_date(r) and p[0] <= _lr_date(r) <= p[1]] if who == "*" else []
    ts = [{"title": "Party se mile payment", "total": True, "heads": [("Date", 54, "d"), ("Party", 150, "t"), ("Kiska", 120, "t"), ("Kaise", 46, "c"), ("Note", 110, "t"), ("Amount Rs", 76, "r")],
           "rows": [[_rk_iso(e["date"]), ps[_pkey(e.get("party"))], f"Bill {e['bill']}" if e.get("bill") else "LR " + ", ".join(map(str, e["lrs"])) if e.get("lrs") else "On account", e.get("mode") or "", str(e.get("note") or ""), num(e.get("amount"))] for e in sorted(L, key=lambda e: str(e["date"]))]},
          {"title": "Party-wise", "total": True, "heads": [("Party", 240, "t"), ("Entry", 60, "n"), ("Amount Rs", 110, "r")], "rows": [[ps[k], v[0], round(v[1], 2)] for k, v in sorted(g.items(), key=lambda x: -x[1][1])]}]
    if A:
        ts.append({"title": "LR par mila (Advance / Paid)", "total": True, "heads": [("Date", 54, "d"), ("LR No", 60, "t"), ("Consignor", 160, "t"), ("Consignee", 160, "t"), ("Type", 50, "c"), ("Mila Rs", 76, "r")], "rows": [[_lr_date(r), str(r["lr_no"]), r.get("consignor", ""), r.get("consignee", ""), str(r.get("ftype") or ""), _rk_got(r)] for r in sorted(A, key=_lr_date)]})
    rk_show("Payment Report" + ("" if who == "*" else f" - {ps[who]}"), _rk_sub(p), ts, (("Payment entry", str(len(L))), ("Payment mila", round(sum(num(e.get("amount")) for e in L), 2)), ("LR par mila", round(sum(map(_rk_got, A)), 2))), "rky")

# ---------- Reports page ----------
def rep_center():
    R = {"📄 LR Report (day / month / LR list)": reports_page, "🧾 Invoice Report": rk_invoice, "🚛 Truck-wise Report": rk_truck, "📗 Consignor / Consignee Ledger": rk_ledger, "👥 Party-wise baaki": rk_due, "📈 Profit & Loss": rk_pl, "💸 Kharcha (Expense) Report": rk_exp, "💰 Payment Report": rk_pay}
    w = st.selectbox("📑 Kaunsi report chahiye?", list(R), key="rk_which") if len(R) > 1 else list(R)[0]
    R[w]()

MENU = ["Naya LR", "Saved LR", "🧾 Bill", "🗂️ Saved Bills", "🏢 Parties", "📒 LR Register", "📊 Reports", "📈 Dashboard / Hisab", "💸 Kharcha / Payment", "🚛 Truck Report", "📋 Trip Register", "🚚 Meri Gaadiyan", "Company Details", "💾 Backup", "🔐 Password"]
if st.session_state.get("_open_bill_next"):
    open_bill_cb(st.session_state.pop("_open_bill_next"))
page = st.radio("Menu", MENU, horizontal=True, key="page", label_visibility="collapsed")
if page not in ("Naya LR", "🧾 Bill", "Company Details", "💾 Backup", "🔐 Password"):   # list wale page chaude, taaki Edit / Delete dikhe
    st.markdown("<style>[data-testid='stMainBlockContainer'], .block-container {max-width: 1500px !important;}</style>", unsafe_allow_html=True)
if page != "📒 LR Register":
    st.session_state["rg_edit"] = None      # adhura badlav agli nayi entry par na lage
_del_msg()   # kisi bhi page par delete ka jawab

if page == "💾 Backup":
    backup_page()

if page == "🔐 Password":
    st.subheader("Password badlein")
    with st.form("pw_change", clear_on_submit=True):
        old = st.text_input("Purana password", type="password")
        n1 = st.text_input("Naya password", type="password")
        n2 = st.text_input("Naya password dobara", type="password")
        if st.form_submit_button("💾 Password badlein", type="primary", use_container_width=True):
            try:
                if not pw_check(old, pw_get()):
                    st.error("Purana password galat hai.")
                elif len(n1) < 4:
                    st.error("Naya password kam se kam 4 akshar ka rakhein.")
                elif n1 != n2:
                    st.error("Naye dono password ek jaise nahi hain.")
                else:
                    pw_set(n1)
                    st.success("Password badal gaya. Agli baar naya password daalein.")
            except Exception as e:
                st.error(f"Password nahi badla: {e}")
    st.caption("Password bhool jaayein to Streamlit Secrets mein MASTER_PASSWORD = \"koi password\" daalkar usse khol sakte hain, phir yahan naya password rakh dein.")
    st.divider()
    if st.button("🚪 Logout", use_container_width=True):
        st.session_state["auth"] = False
        st.rerun()

if page == "🧾 Bill":
    bill_page()

if page == "🗂️ Saved Bills":
    saved_bills_page()

if page == "🏢 Parties":
    parties_page()

if page == "📒 LR Register":
    register_page()

if page == "📊 Reports":
    rep_center()

if page == "💸 Kharcha / Payment":
    entry_page()

if page == "📈 Dashboard / Hisab":
    hisab_page()

if page == "🚛 Truck Report":
    truck_page()

if page == "📋 Trip Register":
    trip_reg_page()

if page == "🚚 Meri Gaadiyan":
    fleet_page()


if page == "Naya LR":
    if st.session_state.get("edit_lr"):
        st.info(f"✏️ Edit mode: LR {st.session_state['edit_lr']} - badlav karke PDF download karein, LR apne aap update ho jaayega.")
    _g = st.session_state.get("audio_gen", 0)
    st.audio_input("🎤 Mic dabake bolein, phir rok dein", key=f"mic_{_g}")
    st.file_uploader("📁 Ya voice file upload karein (WhatsApp voice note, mp3, m4a, wav, ogg, opus)",
                     type=["wav", "mp3", "m4a", "aac", "ogg", "opus", "oga", "flac"], key=f"upl_{_g}")
    st.text_area("Ya yahan type karein / bola hua text edit karein", key="spoken", height=80)
    st.button("🤖 Form bharein", type="primary", use_container_width=True, on_click=do_fill)
    if "msg" in st.session_state:
        kind, txt = st.session_state.pop("msg")
        getattr(st, kind)(txt)

    st.subheader("LR Form")
    plist = parties()
    c1, c2 = st.columns(2)
    c1.text_input("LR No.", key="f_lr_no")
    c2.date_input("Date", key="f_date")
    _no = _norm_no(st.session_state["f_lr_no"])
    if _no and _no in lr_numbers() and _norm_no(st.session_state.get("edit_lr")) != _no:
        st.warning(f"⚠️ LR {st.session_state['f_lr_no'].strip()} pehle se ban chuki hai! Naya LR number daalein, "
                   "ya purani LR badalni ho to 'Saved LR' se Edit karein.")
    st.session_state["_pb_full"] = True
    _party_block()
    st.session_state["_pb_full"] = False
    t1, t2 = st.columns(2)
    t1.selectbox("📋 Saved Truck chunein", truck_names(), index=None, key="pick_truck", placeholder="Truck number type karke dhoondhein",
                 on_change=_place_pick_cb, args=("truck",))
    t2.text_input("Truck No.", key="f_truck", placeholder="jaise SK02D0566")
    st.markdown("**Items** (Packages · Method of Packing · Description · Weight sirf pehli line mein)")
    for i in range(int(st.session_state["n_items"])):
        if i:
            st.markdown(f"<div style='margin-top:4px;font-size:0.85em;opacity:.7'>Item {i + 1}</div>", unsafe_allow_html=True)
        if i == 0:
            a, b, w1, w2 = st.columns([1, 1.6, 1.5, 1.1])
        else:   # doosre item mein weight nahi - khaali jagah na bane
            a, b = st.columns([1, 1.6])
        a.text_input("Packages", key=f"f_ipk_{i}", placeholder="jaise 320", on_change=_lr_rate_cb)
        b.text_input("Method of Packing", key=f"f_ipack_{i}", placeholder="jaise BAG")
        # Description: poori chaudai, 2 line ooncha - lamba description poora dikhe
        st.text_area("Description (said to contain)", key=f"f_idesc_{i}", height=72, placeholder="Description (lamba ho to bhi yahan poora likhein)")
        if i == 0:   # Actual / Charged weight sirf pehle item ke saath; 2nd, 3rd item mein khaali
            w1.text_input("Weight Actual", key="f_weight", placeholder="2 MT / 500 KG / Fixed", on_change=_lr_rate_cb,
                          help="Unit saath mein likhein: 2 MT, 500 KG ya Fixed. Sirf number likha to KG maana jaayega.")
            w2.text_input("Weight Charged", key="f_cweight", placeholder="na ho to khaali")
    i1, i2 = st.columns(2)
    i1.button("➕ Item jodein", use_container_width=True, on_click=add_item, disabled=st.session_state["n_items"] >= MAXI)
    i2.button("➖ Aakhri item hatayein", use_container_width=True, on_click=del_item, disabled=st.session_state["n_items"] <= 1)
    st.text_input("Private Marks", key="f_marks")
    r1, r2, r3 = st.columns(3)
    r1.text_input("Rate Rs.", key="f_rate", on_change=_lr_rate_cb, placeholder="jaise 80",
                  help="Rate daalte hi Freight apne aap ban jaata hai (Bag x Rate, ya Weight x Rate). Freight haath se bhi badal sakte hain. Ye rate bill mein bhi jaata hai.")
    r2.selectbox("Rate kis par", list(RATE_UNITS), key="f_runit", format_func=RATE_UNITS.get, on_change=_lr_rate_cb)
    if num(st.session_state.get("f_rate")):
        r3.caption(f"Freight = {(format(pk_total(st.session_state), 'g') + ' bag') if st.session_state['f_runit'] == 'BAG' else (st.session_state.get('f_weight') or '?')} x Rs {st.session_state['f_rate']} {RATE_UNITS[st.session_state['f_runit']].lower()}")
    c1, c2, c3 = st.columns(3)
    c1.selectbox("Freight", ["TBB", "To Pay", "Paid"], key="f_ftype", format_func=lambda v: {"TBB": "To be billed (TBB)"}.get(v, v))
    c2.text_input("Freight Rs.", key="f_freight"); c3.text_input("Advance Rs.", key="f_advance")
    for col_, (k, lab) in zip(st.columns(5), (("hamali", "Hamali"), ("risk", "Risk Charged"), ("stat", "Statistical"), ("dd", "DD Charge"), ("coll", "Collection"))):
        col_.text_input(lab, key="f_" + k)
    v1, v2, v3 = st.columns([2, 1, 1])
    v1.text_input("Invoice No. (ek se zyada ho to comma se)", key="f_invoice"); v2.text_input("Invoice Date", key="f_inv_dt", placeholder="DD-MM-YYYY"); v3.text_input("Invoice Amount", key="f_inv_amt")
    v1, v2 = st.columns([2, 1])
    v1.text_input("Way Bill No.", key="f_waybill"); v2.text_input("Way Bill Date", key="f_waybill_date", placeholder="DD-MM-YYYY")
    c1, c2 = st.columns(2)
    c1.text_input("Value Declared", key="f_value")
    c2.text_input("Mode of Payment", key="f_paymode", placeholder="khaali = Freight type chhapega")
    st.text_input("Remarks", key="f_remarks")
    st.text_input("PO Number (bill mein Buyer's Order No. banega)", key="f_po", placeholder="na ho to khaali")
    tot = lr_total({k: st.session_state["f_" + k] for k in ("freight",) + CHARGES})
    st.write(f"**Total: Rs {inr(tot)}  |  Balance: Rs {inr(tot - num(st.session_state['f_advance']))}**")

    st.checkbox("✍️ Digital signature lagayein", value=True, key="f_sign")
    d = {k: st.session_state["f_" + k] for k in KEYS}
    d["items"] = get_items(st.session_state)
    d["packages"], d["packing"], d["descr"] = items_summary(d["items"])
    d["sign"] = st.session_state["f_sign"]
    d["weight"], d["wunit"] = parse_wt(st.session_state["f_weight"])
    d["cweight"], d["cunit"] = parse_wt(st.session_state["f_cweight"])
    d["ftype"] = st.session_state["f_ftype"]; d["date"] = str(st.session_state["f_date"])
    d["consignor_gst"] = str(st.session_state["f_cnor_gst"]).strip().upper()
    d["consignee_gst"] = str(st.session_state["f_cnee_gst"]).strip().upper()
    d["po_no"] = str(st.session_state.get("f_po", "")).strip()
    d["rate"] = str(st.session_state.get("f_rate", "")).strip(); d["runit"] = st.session_state.get("f_runit", "BAG")
    copy_choice("ncopy_new")
    b1, b2, b3 = st.columns(3)
    editing = st.session_state.get("edit_lr")
    sv = "💾 Update" if editing else "💾 Save"
    pdf = make_pdf(d)
    fname = pdf_name(d)
    wa_to = cfg("WA_TO", "")
    if wa_ready() and wa_number(wa_to):
        st.checkbox(f"📲 PDF download karte hi WhatsApp par {wa_number(wa_to)} ko bhejein", value=True, key="f_wa")
    send = wa_ready() and wa_number(wa_to) and st.session_state.get("f_wa", True)
    if send:
        summary = f"{d['lr_no']} | {d['frm']} se {d['to']} | {d['consignor']}"[:200]
        caption = f"LR No: {d['lr_no']}\n{d['frm']} to {d['to']}\nConsignor: {d['consignor']}\nConsignee: {d['consignee']}\nTruck: {d['truck']}\nGoods: {d['packages']} {d['packing']} {d['descr']}"
        b1.button(f"{sv} + 📄 PDF + WhatsApp", use_container_width=True, type="primary", key='dfr3575', on_click=_defer_cb, args=('dfr3575',))
        _run_defer('dfr3575', dl_cb, (d, pdf, fname, wa_to, caption, summary), dl=(pdf, fname))
    else:
        b1.button(f"{sv} + 📄 PDF", use_container_width=True, type="primary", key='dfr3578', on_click=_defer_cb, args=('dfr3578',))
        _run_defer('dfr3578', dl_cb, (d,), dl=(pdf, fname))
        if not wa_ready():
            st.caption("WhatsApp par apne aap bhejne ke liye secrets mein WA_TOKEN aur WA_PHONE_ID daalein.")
    try:
        b3.download_button("🔳 QR (PNG)", qr_png(lr_qr_payload(d)), file_name=f"{d['lr_no']}_QR.png", mime="image/png", use_container_width=True)
    except Exception as e:
        b3.caption(f"QR nahi bana: {e}")
    b2.button(f"{sv} + 🖨️ Print", use_container_width=True, key='dfr3586', on_click=_defer_cb, args=('dfr3586',))
    _run_defer('dfr3586', save_print_cb, (d,))
    if st.session_state.pop("do_print_lr", False):
        st.caption("LR save ho gaya. Print window na khule (mobile par) to ye button dabayein:")
        print_button(pdf, "🖨️ LR Print karein", "plr", auto=True)
    if "msg2" in st.session_state:
        kind, txt = st.session_state.pop("msg2")
        getattr(st, kind)(txt)
    st.button("🧾 Is LR ka Bill banayein", use_container_width=True, key='dfr3593', on_click=_defer_cb, args=('dfr3593',))
    _run_defer('dfr3593', bill_from_form_cb, (d,))
    st.button("➕ Naya LR (form saaf)", use_container_width=True, on_click=reset_form)


def _lr_table(df, acts):
    """Saved LR list: line par click karke LR chunein. Chuni hui rows lautata hai."""
    st.caption("👇 List mein kisi bhi LR ki line par click karein, neeche uske Bill / Print button aa jayenge. " + CLICK)
    try:
        d, cc, sig = act_cols(df, acts, "lr_table")
        ev = st.dataframe(d, use_container_width=True, hide_index=True, on_select="rerun", column_config=cc,
                          selection_mode="single-row", key=sig)
        return list(ev.selection.rows) if ev is not None else []
    except TypeError:   # bahut purana Streamlit
        st.dataframe(df, use_container_width=True, hide_index=True)
        return []


def _lr_pick_ui(shown, sel):
    """List click ya LR number se ek LR chunein; kuch na chuna ho to None."""
    _click_wins(sel, "lr_jump", "_lr_last")
    j1, _j2 = st.columns([3, 1])
    jn = j1.text_input("Ya LR number likhein", key="lr_jump", placeholder="LR number").strip().upper()
    if jn:
        hit = [i for i, r in enumerate(shown) if str(r.get("lr_no", "")).strip().upper() == jn]
        if hit:
            pick = hit[0]
        else:
            j1.caption("Ye LR number list mein nahi mila.")
            return None
    elif sel and sel[0] < len(shown):
        pick = sel[0]
    else:
        st.info("Upar list mein LR par click karein (ya LR number likhein).")
        return None
    r_ = shown[pick]
    st.markdown(f"**Chuna gaya LR: {r_.get('lr_no', '')}** | {r_.get('date', '')} | {r_.get('consignor', '')} ➜ {r_.get('consignee', '')}")
    return pick


if page == "Saved LR":
    st.caption("Storage: " + storage_mode())
    try:
        rows = lr_all()
    except Exception as e:
        rows = []
        st.error(f"Saved LR nahi mil paye: {e}")
    if not rows:
        st.info("Abhi koi LR save nahi hua. PDF download karte hi LR apne aap save ho jaata hai.")
    else:
        q = st.text_input("🔎 Khojein (LR number, party, truck, city...)", key="lr_q").strip().lower()
        def _line(r):
            return " ".join(str(r.get(k, "")) for k in ("lr_no", "consignor", "consignee", "frm", "to", "truck", "invoice")).lower()
        shown = [r for r in rows if q in _line(r)] if q else rows
        def _dd(x):
            try:
                return dt.date.fromisoformat(str(x)).strftime("%d-%m-%Y")
            except ValueError:
                return str(x)
        df = pd.DataFrame([{"LR No": r["lr_no"], "Date": _dd(r["date"]), "Consignor": r["consignor"], "Consignee": r["consignee"],
                            "From": r["frm"], "To": r["to"], "Truck": r["truck"], "Weight": wtxt(r), "Freight": r["freight"],
                            "Advance": r["advance"], "Invoice": r["invoice"],
                            "Bill No": (r.get("bill") or r.get("billed_in") or {}).get("inv_no", "")} for r in shown])
        _sel_rows = _lr_table(df, [A_lr(r) for r in shown])
        if shown:
            idx = _lr_pick_ui(shown, _sel_rows)
            if idx is not None:
                e1, e2 = st.columns(2)
                e1.button("✏️ Ye LR edit karein / PDF dobara banayein", type="primary", use_container_width=True,
                          on_click=edit_lr_cb, args=(shown[idx],))
                e2.button("🧾 Bill dekhein" if (shown[idx].get("bill") or shown[idx].get("billed_in")) else "🧾 Is LR ka Bill banayein", use_container_width=True,
                          on_click=open_bill_cb, args=(shown[idx]["lr_no"],))
                delete_ui("lr", shown[idx]["lr_no"], f"LR {shown[idx]['lr_no']}", LR_NOTE)
                copy_choice("ncopy_saved")
                p1, p2 = st.columns(2)
                with p1:
                    try:
                        print_button(make_pdf(shown[idx]), f"🖨️ LR {shown[idx]['lr_no']} Print", "slr")
                    except Exception as e:
                        st.caption(f"LR print nahi bana: {e}")
                with p2:
                    if shown[idx].get("bill"):
                        try:
                            print_button(make_bill_pdf(shown[idx], shown[idx]["bill"]), f"🖨️ Bill {shown[idx]['bill'].get('inv_no', '')} Print", "sbill")
                        except Exception as e:
                            st.caption(f"Bill print nahi bana: {e}")
        else:
            st.warning("Koi LR nahi mila.")
        st.download_button("⬇️ Excel/CSV", df.to_csv(index=False).encode("utf-8-sig"), "lr_list.csv", "text/csv")

if page == "Company Details":
    st.caption("Ye details LR aur bill par chhapti hain. Badalkar Save karein.")
    FIELDS = [("COMPANY_NAME", "Company ka naam", ""), ("LR_ADDR1", "LR par address - pehli line", ""), ("LR_ADDR2", "LR par address - doosri line", ""),
              ("COMPANY_ADDRESS", "Poora address (bill, register aur report par)", ""), ("GSTIN", "GSTIN", ""),
              ("MOBILES", "Mobile numbers (comma se alag, max 3)", ""), ("EMAIL", "Email", ""),
              ("JURISDICTION", "Jurisdiction (jaise Siliguri)", ""),
              ("LR_COPIES", "LR ki copies (comma se alag; har copy ka alag page)", "ORIGINAL,DUPLICATE,TRIPLICATE"),
              ("APP_URL", "App ka online link (QR scan par LR isi se khulega, jaise https://xxxx.streamlit.app)", ""), ("LR_COPY_LABELS", "Copies ke naam, usi order mein (comma se alag)", ""), ("LR_PREFIX", "LR number ka prefix (khaali = 001, 002...)", ""), ("LR_START", "Pehla LR number (jahan aapki LR book chal rahi hai)", "1"),
              ("PAY_LABEL", "LR ka payment label (book mein 'Mood of Payment' chhapa hai)", ""),
              ("REG_TITLE", "Trip Register ke upar ka naam", "JAI BABA KI"),
              ("WA_TO", "WhatsApp number jis par LR PDF jaana hai (country code ke saath)", ""),
              ("BILL_PREFIX", "Bill number ka prefix (khaali = 017/26-27)", ""),
              ("BILL_START", "Pehla bill number (is software se banne wala, jaise 17)", "1"),
              ("BILL_COPIES", "Bill ki copies (comma se alag, jaise ORIGINAL FOR RECIPIENT,DUPLICATE FOR TRANSPORTER; khaali = 1 bina naam)", ""),
              ("BILL_TITLE", "Bill ki line ke shuru ke shabd", ""), ("BILL_HSN", "Bill ka HSN/SAC", ""), ("BILL_TERMS", "Bill ki payment terms", ""),
              ] + BANK_FIELDS
    with st.form("company"):
        vals = {k: st.text_input(lab, value=cfg(k, dflt), key="cfg_" + k) for k, lab, dflt in FIELDS}
        stamp_up = st.file_uploader("Rubber stamp (png/jpg) - LR aur bill par sign ke saath lagega", type=["png", "jpg", "jpeg"])
        sign_up = st.file_uploader("Digital signature (png/jpg) - LR aur bill dono par lagega", type=["png", "jpg", "jpeg"])
        if st.form_submit_button("💾 Save Company Details", use_container_width=True):
            with db() as c:
                for k, v in vals.items():
                    c.execute("insert or replace into settings values(?,?)", (k, v.strip()))
            try:
                if stamp_up is not None:
                    open(STAMP, "wb").write(prep_png(stamp_up.getvalue(), ink=(88, 60, 185), max_w=900))
                if sign_up is not None:
                    open(SIGN, "wb").write(prep_png(sign_up.getvalue(), ink=(20, 50, 200), max_w=700))
            except Exception as e:
                st.error(f"Image process nahi hui: {e}")
            st.success("Save ho gaya. Ab se PDF mein ye details aayengi.")
    cc1, cc2 = st.columns(2)
    if os.path.exists(SIGN):
        cc2.image(SIGN, width=140, caption="Current signature")
        delete_ui("img", "sign", "Signature", "LR aur bill par sign nahi chhapega.")
    if os.path.exists(STAMP):
        st.image(STAMP, width=200, caption="Current rubber stamp")
        delete_ui("img", "stamp", "Rubber stamp", "LR aur bill par stamp nahi chhapega.")

st.session_state.pop("_defer", None)   # na chala ho to agli baar mat chalao
