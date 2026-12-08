"""Bazos Sniper v3 - realistic low-capital paper-trading deal finder + free Prague scanner.

Runs on GitHub Actions (no PC needed).
Two independent tracks (both toggleable via env):
  1) Low-capital electronics deals (MAX_ASK <= 3 500 Kc by default):
     - Builds clean price comps per strict model key (RAM/SSD, VRAM, DIMM vs SO-DIMM,
       body-only cameras, no accessories/bundles/resellers/sold/duplicates).
     - Caps resale exit at min(P25, 0.80 * retail_new, sold_p25_if_n>=5).
     - Samples comp disappearance (<= 48 h) as an upper-bound proxy for realized sold prices.
     - Penalizes models whose alerts stay hanging > 3 h (tightens MAX_RATIO to 0.72 for 7 days).
     - Hard-blocks damage, pickup-only outside Prague, noisy models (high IQR), resellers,
       and scam signals (including view count / missing phone / generic copy).
     - Tracks disappearance speed (<= 30 min, <= 2 h, <= 24 h) as the real market validation metric.
  2) Zero-capital Prague "Daruji / za odvoz" track (0 Kc capital risk).

Paper mode only: nothing is bought.
"""
from __future__ import annotations

import html
import json
import math
import os
import re
import statistics
import sys
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path

import requests

ROOT = Path(__file__).resolve().parent.parent
DATA = ROOT / "data"
STATE_PATH = DATA / "state.json"
COMPS_PATH = DATA / "comps.json"
TRADES_PATH = DATA / "trades.json"
FREE_PATH = DATA / "free.json"
RETAIL_PATH = DATA / "retail.json"

SCHEMA_VERSION = 3

WEBHOOK = os.environ.get("DISCORD_WEBHOOK", "").strip()
LOOP_MINUTES = float(os.environ.get("LOOP_MINUTES", "0"))  # 0 = single pass
POLL_SEC = int(os.environ.get("POLL_SEC", "180"))
DRY = os.environ.get("DRY_RUN") == "1"

# ---- strategy parameters (env-configurable, low-capital defaults) -----------
ENABLE_DEALS = os.environ.get("ENABLE_DEALS", "1") == "1"
ENABLE_FREE_PRAHA = os.environ.get("ENABLE_FREE_PRAHA", "1") == "1"

MIN_ASK = int(os.environ.get("MIN_ASK", "300"))          # ignore symbolic 1-299 Kc ads
MAX_ASK = int(os.environ.get("MAX_ASK", "3500"))         # hard capital cap per item
MIN_COMPS = int(os.environ.get("MIN_COMPS", "10"))       # minimum clean comps per model
MAX_IQR_RATIO = float(os.environ.get("MAX_IQR_RATIO", "0.45"))  # (P75-P25)/median max spread
MAX_RATIO = float(os.environ.get("MAX_RATIO", "0.80"))   # ask <= 80 % of median
MIN_RATIO = float(os.environ.get("MIN_RATIO", "0.50"))   # below 50 % of median = scam/broken/accessory
EXIT_QUANTILE = float(os.environ.get("EXIT_QUANTILE", "0.25"))  # conservative resale = P25
SELL_FEE = float(os.environ.get("SELL_FEE", "0.06"))     # Aukro / marketplace fee (~6 %)
SHIP_COST = int(os.environ.get("SHIP_COST", "150"))      # shipping in + out (Zasilkovna)
SHIP_PRAGUE = int(os.environ.get("SHIP_PRAGUE", "80"))   # local pickup in Prague + shipping out
MIN_PROFIT = int(os.environ.get("MIN_PROFIT", "450"))    # Kc minimum net profit
MIN_ROI = float(os.environ.get("MIN_ROI", "0.25"))       # minimum 25 % ROI on ask

# ---- v3 realism & self-correction parameters --------------------------------
RETAIL_CAP_MULT = float(os.environ.get("RETAIL_CAP_MULT", "0.80"))
SOLD_MAX_TTL_H = float(os.environ.get("SOLD_MAX_TTL_H", "48.0"))
SOLD_MIN_SAMPLES = int(os.environ.get("SOLD_MIN_SAMPLES", "5"))
SOLD_SAMPLE_BUDGET = int(os.environ.get("SOLD_SAMPLE_BUDGET", "15"))
STALE_HOURS = float(os.environ.get("STALE_HOURS", "3.0"))
PENALTY_DAYS = int(os.environ.get("PENALTY_DAYS", "7"))
PENALIZED_MAX_RATIO = float(os.environ.get("PENALIZED_MAX_RATIO", "0.72"))
EST_HOURS_PRAGUE = float(os.environ.get("EST_HOURS_PRAGUE", "1.5"))
EST_HOURS_SHIP = float(os.environ.get("EST_HOURS_SHIP", "2.0"))
HIGH_VIEWS_THRESHOLD = int(os.environ.get("HIGH_VIEWS_THRESHOLD", "120"))

COMPS_MAX_AGE_D = 45
COMPS_MAX_PER_KEY = 400
SOLD_MAX_RECORDS = 2000
TRACK_DAYS = 7
SEED_PAGES = int(os.environ.get("SEED_PAGES", "15"))
PASS_PAGES = int(os.environ.get("PASS_PAGES", "8"))

UA = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
      "(KHTML, like Gecko) Chrome/131.0 Safari/537.36")
S = requests.Session()
S.headers.update({"User-Agent": UA, "Accept-Language": "cs-CZ,cs;q=0.9"})

CATEGORIES = [
    ("mobil", "apple", "iphone"),
    ("mobil", "smartwatch", "watch"),
    ("elektro", "sluchatka", "audio"),
    ("pc", "playstation", "console"),
    ("pc", "pamet", "ram"),
    ("pc", "graficka", "gpu"),
    ("pc", "notebook", "macbook"),
    ("foto", "digitalni", "camera"),
    ("foto", "zrcadlovky", "camera"),
    ("foto", "objektivy", "lens"),
]

FREE_SUBS = ["pc", "elektro", "hudba", "sport"]

# ---- filters ----------------------------------------------------------------
BAD_TITLE = re.compile(
    r"koup[ií]m|sh[aá]n[ií]m|vym[eě]n[ií]m|v[yý]m[eě]n[ay]|pron[aá]jem|pronaj|p[uů]j[cč]|"
    r"na d[ií]ly|nefunk[cč]n|rozbit|praskl|po[sš]kozen|vadn[yýeéaá]|z[aá]vad|"
    r"icloud|blokovan|zablokovan|mdm|bypass|na sou[cč][aá]stk|"
    r"pouze (kryt|obal|krabic|pouzdro|nab[ií]je[cč]|lev[eéaá]|prav[eéaá])|"
    r"samotn[eéaá] (krabi[cč]k|pouzdro|lev[eéaá]|prav[eéaá]|sluch[aá]t)|"
    r"krabice od|pr[aá]zdn[aá] krabic|n[aá]hradn[ií]|"
    r"\b(kryt|obal|pouzdro|sklo|f[oó]li[ei]|kabel|nab[ií]je[cč]k[auy]?|adapt[eé]r|"
    r"[rř]em[ií]n(?:ek|ky|k[uů]|kem)|p[aá]s(?:ek|ky|k[uů])|tah\b|n[aá]u[sš]n[ií]k|stojan|stoj[aá]nek|dr[zž][aá]k|"
    r"bra[sš]n[au]|batoh|stativ|clon[au]|krytk[au]|redukc[ei]|extender|dokovac[ií]|"
    r"replika|kopie|neorig|pad[eě]lek|fake|1:1|klon)\b",
    re.I,
)

DAMAGE = re.compile(
    r"praskl|rozbit|nefunk[cč]|vadn|po[sš]kozen|nejde |nefunguje|icloud|blokac|"
    r"zablokov|z[aá]vad|vym[eě]n[eě]n[yý] displej|neorig|kopie|replika|pad[eě]lek|fake|1:1|"
    r"na d[ií]ly|na opravu|vyp[aá]len[yý]|flek na displej|pruhy na displej|mrtv[yý] pixel|"
    r"baterie\s*(?:pod\s*7\d|6\d|5\d|ko|mrtv|[sš]patn)|ne[cč]te|nenab[ií]j[ií]|"
    r"drift|p[rř]eh[rř][ií]v[aá]|artefakt|bez (?:nab[ií]jec[ií]ho )?pouzdra|jen (?:lev[eé]|prav[eé])",
    re.I,
)

NEGATED_DAMAGE = re.compile(
    r"\bbezvadn\w*"
    r"|\bneblokovan\w*|\bnepo[sš]kozen\w*|\bnepraskl\w*"
    r"|\b(?:odhl[aá][sš]en\w*|smaz[aá]n\w*|vypnut\w*|vy[rř]azen\w*)\s+(?:z\s+|od\s+|na\s+)?icloud\w*"
    r"|\bicloud\w*\s+(?:je\s+)?(?:odhl[aá][sš]en\w*|vypnut\w*|smaz[aá]n\w*|voln\w*|[cč]ist\w*|v\s+po[rř][aá]dku)"
    r"|\b(?:[cč]ist[yýeéaá]|voln[yýeéaá])\s+icloud\w*"
    r"|\b(?:bez|[zž][aá]dn[yýeéaáou]|nen[ií]\s+ni[cč])\s+"
    r"(?:(?:jak[eéyý]hokoliv|jak[yý]chkoliv|jedin[eé]ho|viditeln[yýeéaá]\w*|dal[sš][ií]\w*|"
    r"jin[eéyý]\w*|v[yý]razn[yýeéaá]\w*|kosmetick[yýeéaá]\w*|funk[cč]n[ií]\w*|mechanick[yýeéaá]\w*|"
    r"zn[aá]m(?:ek|ky)|v[eě]t[sš][ií]\w*)\s+){0,4}"
    r"(?:po[sš]kozen\w*|z[aá]vad\w*|blokac\w*|vad\w*|[sš]kr[aá]banc\w*|od[eě]rek\w*|vl[aá]se[cč]nic\w*|prasklin\w*|icloud\w*|drift\w*|defekt\w*)"
    r"(?:(?:\s*,\s*|\s+(?:a|[cč]i|nebo|ani)\s+)"
    r"(?:(?:jak[eéyý]hokoliv|jak[yý]chkoliv|dal[sš][ií]\w*|jin[eéyý]\w*|v[yý]razn[yýeéaá]\w*|"
    r"kosmetick[yýeéaá]\w*|funk[cč]n[ií]\w*|mechanick[yýeéaá]\w*)\s+){0,3}"
    r"(?:po[sš]kozen\w*|z[aá]vad\w*|blokac\w*|vad\w*|[sš]kr[aá]banc\w*|od[eě]rek\w*|vl[aá]se[cč]nic\w*|prasklin\w*|icloud\w*|drift\w*|defekt\w*)){0,4}",
    re.I,
)

SCAM_TEXT = re.compile(
    r"poz[uů]stalost|ze sb[ií]rk|jen\s+e-?mail|pouze\s+e-?mail|pi[sš]te\s+(?:jen|pouze)\s+(?:na\s+)?e-?mail|"
    r"kontakt\s+(?:jen|pouze)\s+(?:na\s+)?e-?mail|[cč][ií]slo\s+(?:je\s+)?(?:smy[sš]len|neplatn|fale[sš]n)|"
    r"telefon\s+(?:je\s+)?(?:smy[sš]len|neplatn)|z[aá]loh[au]\s+p[rř]edem|platb[au]\s+p[rř]edem|"
    r"kur[yý]r\s+vyzvedne|dpd\s+kur[yý]r|z[aá]silkovn[au]\s+kur[yý]r|"
    r"nevy[zž][aá]dan[yý]\s+d[aá]rek.*nerozbalen|vyhr[aá]l\s+jsem.*nerozbalen",
    re.I,
)

SOLD_TEXT = re.compile(
    r"\bprod[aá]no\b|\brezervov[aá]no\b|\brezervace\b|\bzad[aá]no\b|\bneaktu[aá]ln[ií]\b|\bsold\b",
    re.I,
)

RESELLER_TEXT = re.compile(
    r"\bskladem\b|skladov[yýeéaá]\w*\s+z[aá]sob|v[yý]prodej\s+sklad|"
    r"v[ií]ce\s+kus[uů]|m[aá]m\s+v[ií]ce\s+ks|k\s+dispozici\s+(?:v[ií]ce|\d+\s*ks)|"
    r"\b(?:[5-9]|[1-9]\d+)\s*\+?\s*ks\b|velkoobchod|\bi[cč]o\b|\bdi[cč]\b|"
    r"pl[aá]tce\s+dph|s\s+dph|bez\s+dph|faktur[au]\s+(?:s\s+dph|vystav|na\s+firm)|"
    r"da[nň]ov[yý]\s+doklad|\be-?shop\b|zastav[aá]rn|kamenn[aá]\s+prodejn|"
    r"v[yý]kup\s+a\s+prodej|mo[zž]no\s+i\s+v[ií]ce\s+kus",
    re.I,
)

SHIPS = re.compile(
    r"z[aá]silkovn|bal[ií]kovn|po[sš]lu|za[sš]lu|zasl[aá]n|odesl|po[sš]tou|dob[ií]rk|ppl|dpd|z-?box|alzabox",
    re.I,
)
PICKUP_ONLY = re.compile(r"pouze osobn|jen osobn|nepos[ií]l[aá]m|nezas[ií]l[aá]m|pouze p[rř]ed[aá]n", re.I)
PRAGUE_LOC = re.compile(r"\bpraha\b|\bpraze\b", re.I)

BUNDLE_CONSOLE = re.compile(
    r"\+\s*(?:[2-9]|\d{2})\s*h(?:er|ry)|(?:\b[3-9]|\b\d{2})\s*h(?:er|ry)|"
    r"\+\s*(?:2|3|4)\s*ovlada|s\s+(?:2|3|4)\s*ovlada|s\s+p[rř][ií]slu[sš]enstv[ií]m|"
    r"bal[ií][cč]ek\s+her|komplet\s+s\s+hrami|\+\s*vr\b|\+\s*volant",
    re.I,
)

FREE_BAD = re.compile(
    r"rozbit|nefunk[cč]|na d[ií]ly|po[sš]kozen|praskl|vyhozen|krabic[ei]|obal[yu]?|"
    r"kazet|vhs|crt|tisk[aá]rn.*inkoust|inkoustov|deskjet|officejet|ko[tť][aá]tk|mor[cč]|pes|ko[cč]k|"
    r"sk[rř][ií][nň]|seda[cč]k|gau[cč]|postel|matrac|oble[cč]|boty|ply[sš]|ko[cč][aá]r|vani[cč]k|"
    r"autoseda[cč]k|smet[ií]|su[tť]|hl[ií]n|d[rř]evo|palet|okn[oa]|dve[rř]e|koberc|lino|"
    r"koup[ií]m|sh[aá]n[ií]m|popt[aá]v|cd/dvd|obaly na cd|"
    r"st[rř]e[sš]n[ií]\s+nosi[cč]|nosi[cč]\s+na\s+(?:j[ií]zdn[ií]\s+)?kol|"
    r"star[eéaá]\s+(?:ko[zž]en[eé]\s+)?brusl|z\s+roku\s+19[5-9]\d",
    re.I,
)
FREE_GOOD = re.compile(
    r"\b(monitor|notebook|laptop|po[cč][ií]ta[cč]|pc\b|router|switch|kl[aá]vesnic|my[sš]\b|"
    r"repro|reproduktor|zesilova[cč]|receiver|gramofon|kytar|kl[aá]vesy|piano|keyboard|"
    r"k[aá]vovar|mikrovlnk|kolo\b|kolob[eě][zž]k|brusle|[cč]ink|lego|laserov|kamera|"
    r"fo[tť][aá]k|fotoapar[aá]t|objektiv|sluch[aá]tk|konzol|playstation|xbox|nintendo|"
    r"ovlada[cč]|dyson|vysava[cč]|tablet|ipad|iphone|mobil|projektor|scanner|skener|"
    r"grafick|ram\b|ssd\b|disk\b|zdroj\b|case\b|k[rř]eslo|kancel[aá][rř]sk)\b",
    re.I,
)


def now() -> datetime:
    return datetime.now(timezone.utc)


def load(path: Path, default):
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except Exception:
        return default


def save(path: Path, obj) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(obj, ensure_ascii=False, separators=(",", ":")), encoding="utf-8")
    tmp.replace(path)


def load_retail(path: Path = RETAIL_PATH) -> dict:
    """Load retail/refurb price caps from data/retail.json, ignoring _meta keys."""
    raw = load(path, {})
    if not isinstance(raw, dict):
        return {}
    out: dict = {}
    for k, v in raw.items():
        if not isinstance(k, str) or k.startswith("_"):
            continue
        if not isinstance(v, dict):
            continue
        nc = v.get("new_czk")
        if isinstance(nc, (int, float)) and nc > 0:
            entry = dict(v)
            entry["new_czk"] = int(round(nc))
            entry.setdefault("type", "new")
            out[k] = entry
    return out


def is_sold_or_reserved(title: str, desc: str = "") -> bool:
    txt = f"{title or ''} {desc or ''}"
    return bool(SOLD_TEXT.search(txt))


def is_reseller(title: str, desc: str = "") -> bool:
    txt = f"{title or ''} {desc or ''}"
    return bool(RESELLER_TEXT.search(txt))


def is_reseller_or_sold(title: str, desc: str = "") -> bool:
    return is_sold_or_reserved(title, desc) or is_reseller(title, desc)


def _strip_negations(text: str) -> str:
    """Remove negated defect phrases ('bez poškození', 'odhlášený z iCloudu', 'bezvadný') before DAMAGE check."""
    return NEGATED_DAMAGE.sub(" ", text or "")


def has_damage(text: str) -> bool:
    return bool(DAMAGE.search(_strip_negations(text)))


def _norm_text(s: str) -> str:
    return (
        (s or "")
        .lower()
        .replace("\u00a0", " ")
        .replace("×", "x")
        .replace("✕", "x")
        .replace("✖", "x")
    )


def _title_sig(title: str) -> str:
    return re.sub(r"[^a-z0-9]+", "", _norm_text(title))[:40]


# ---- parsing ----------------------------------------------------------------
def parse_price(s: str | None) -> int | None:
    if not s:
        return None
    d = re.sub(r"[^\d]", "", s)
    if not d:
        return None
    v = int(d)
    return v if MIN_ASK <= v <= 400000 else None


def parse_list(text: str, sub: str) -> list[dict]:
    out = []
    for blk in text.split('<div class="inzeraty inzeratyflex">')[1:]:
        m = re.search(r'href="(?:https?://[a-z]+\.bazos\.cz)?(/inzerat/(\d+)/[^"]*)"', blk)
        if not m:
            continue
        ti = re.search(r"<h2 class=nadpis><a [^>]*>(.*?)</a>", blk, re.S)
        pr = re.search(r'<div class="inzeratycena"><b><span translate="no">\s*(.*?)</span>', blk, re.S)
        lo = re.search(r'<div class="inzeratylok">(.*?)<br>', blk, re.S)
        im = re.search(r'<img src="([^"]+)"', blk)
        ds = re.search(r"<div class=popis>(.*?)</div>", blk, re.S)
        raw_price = html.unescape(pr.group(1)).strip() if pr else ""
        out.append({
            "id": int(m.group(2)),
            "url": f"https://{sub}.bazos.cz{m.group(1)}",
            "title": html.unescape(re.sub("<[^>]+>", "", ti.group(1))).strip() if ti else "",
            "price": parse_price(raw_price),
            "price_raw": raw_price,
            "loc": html.unescape(lo.group(1).strip()) if lo else "",
            "img": im.group(1) if im else None,
            "desc": html.unescape(re.sub("<[^>]+>", " ", ds.group(1))).strip()[:400] if ds else "",
            "top": 'class="ztop"' in blk,
        })
    return out


def fetch(url: str, tries: int = 3) -> requests.Response | None:
    for i in range(tries):
        try:
            r = S.get(url, timeout=25, allow_redirects=False)
            if r.status_code in (200, 301, 302, 404):
                return r
        except requests.RequestException:
            pass
        time.sleep(3 + 4 * i)
    return None


def fetch_page(sub: str, cat: str, offset: int) -> list[dict] | None:
    url = f"https://{sub}.bazos.cz/{cat}/" + (f"{offset}/" if offset else "")
    r = fetch(url)
    time.sleep(1.0)
    if r is None or r.status_code != 200:
        return None
    return parse_list(r.text, sub)


def fetch_free_page(sub: str) -> list[dict] | None:
    url = (f"https://{sub}.bazos.cz/?hledat=daruji&rubriky={sub}"
           "&hlokalita=11000&humkreis=15&cenaod=&cenado=&Submit=Hledat")
    r = fetch(url)
    time.sleep(1.0)
    if r is None or r.status_code != 200:
        return None
    return parse_list(r.text, sub)


# ---- strict model normalization ---------------------------------------------
def _storage(t: str) -> str | None:
    m = re.search(r"\b(1|2|4)\s*tb\b", t)
    if m:
        return f"{m.group(1)}tb"
    m = re.search(r"\b(64|128|256|512)\s*gb?\b", t)
    return f"{m.group(1)}gb" if m else None


def _mb_ram_ssd(text: str) -> tuple[str, str] | None:
    # Match "8/256", "16 / 512", "8GB/256GB", "16GB RAM 512GB SSD", "16GB 1TB"
    m = re.search(r"\b(8|16|18|24|32|36|48|64)\s*(?:gb)?\s*/\s*(256|512|1|2)\s*(tb|gb)?\b", text)
    if m:
        ram = f"{m.group(1)}g"
        ssd_num, unit = m.group(2), m.group(3)
        ssd = f"{ssd_num}tb" if (unit == "tb" or ssd_num in ("1", "2")) else f"{ssd_num}gb"
        return ram, ssd
    rm = re.search(r"\b(8|16|18|24|32|36|48|64)\s*gb\s*(?:ram|pam[eě][tť]|unified)?\b", text)
    sm = re.search(r"\b(256|512)\s*gb\s*(?:ssd)?\b|\b(1|2|4)\s*tb\s*(?:ssd)?\b", text)
    if rm and sm:
        ram = f"{rm.group(1)}g"
        ssd = f"{sm.group(1)}gb" if sm.group(1) else f"{sm.group(2)}tb"
        return ram, ssd
    return None


def _gpu_vram(text: str) -> str | None:
    m = re.search(r"\b(6|8|10|12|16|20|24|32)\s*gb\b", text)
    return f"{m.group(1)}gb" if m else None


# GPUs that exist in materially different VRAM tiers
MULTI_VRAM_GPUS = {
    "rtx3060", "rtx3080", "rtx4060ti", "rtx5060ti", "rtx4070ti",
    "rx6700", "rx7600", "rx9060xt", "rtx2060",
}

LAPTOP_WHOLE_MACHINE = re.compile(
    r"^\s*(?:notebook|laptop|ntb)\b|\b(thinkpad|ideapad|elitebook|probook|latitude|"
    r"inspiron|pavilion|zenbook|vivobook|legion|nitro|aspire|predator|ultrabook|chromebook)\b",
    re.I,
)


def model_key(kind: str, title: str, desc: str = "") -> str | None:
    t = " " + _norm_text(title) + " "
    d = " " + _norm_text(desc) + " "
    both = t + " " + d
    t_clean = _strip_negations(t)
    if BAD_TITLE.search(t_clean) or DAMAGE.search(t_clean) or SOLD_TEXT.search(t):
        return None

    if kind == "iphone":
        m = re.search(r"iphone\s*(1[1-9]|air|se)\s*(pro\s*max|pro|plus|max|mini|e)?\b", t)
        if not m:
            return None
        gen, var = m.group(1), re.sub(r"\s+", "", m.group(2) or "")
        if gen == "se":
            g2 = re.search(r"\b(2020|2022|2\.?\s*gen|3\.?\s*gen)\b", both)
            if not g2:
                return None
            var = "2022" if ("2022" in g2.group(1) or "3" in g2.group(1)) else "2020"
        st = _storage(t) or _storage(d)
        if not st:
            return None
        return f"iphone-{gen}{('-' + var) if var else ''}-{st}"

    if kind == "console":
        if re.search(
            r"\b(hra|hry|her|ovlada[cč]e?|dualsense|dualshock|joy-?con|kamera|nab[ií]je[cč]ka|"
            r"stojan|kabel|sluch[aá]tka|headset|disk na|kryt|obal|skin|mechanik[au]\s+pro|"
            r"chladi[cč]|volant|pronaj|p[uů]j[cč]en|[uú][cč]et|k[oó]d|poukaz|pouze\s+hra|"
            r"kart[au]|pam[eě][tť]ov|ssd\s+pro|pouzdro)\b",
            t,
        ):
            return None
        if BUNDLE_CONSOLE.search(t):
            return None
        if re.search(r"steam\s*deck", t):
            st = _storage(t) or _storage(d)
            if not st:
                return None
            return f"steamdeck-{'oled' if 'oled' in t else 'lcd'}-{st}"
        if re.search(r"\bps\s*5\b|playstation\s*5", t):
            if re.search(r"portal", t):
                return "ps5-portal"
            if re.search(r"\bvr\s*2|psvr", t):
                return "psvr2"
            var = "pro" if re.search(r"\bpro\b", t) else ("slim" if "slim" in t else "fat")
            dig = "digital" if re.search(r"digit|bez mechaniky", t) else "disc"
            return f"ps5-{var}-{dig}"
        if re.search(r"\bps\s*4\b|playstation\s*4", t):
            if re.search(r"\bvr\b|psvr", t):
                return None
            var = "pro" if re.search(r"\bpro\b", t) else ("slim" if "slim" in t else "fat")
            return f"ps4-{var}"
        if re.search(r"switch", t):
            if re.search(r"switch\s*2\b", t):
                return "switch-2"
            if "oled" in t:
                return "switch-oled"
            if "lite" in t:
                return "switch-lite"
            return None
        return None

    if kind == "macbook":
        m = re.search(r"macbook\s*(air|pro)", t)
        c = re.search(r"\bm([1-5])\s*(pro|max)?\b", t)
        if not (m and c):
            return None
        cfg = _mb_ram_ssd(both)
        if not cfg:
            return None  # mandatory RAM+SSD to avoid mixing 8/256 with 16/512
        size = re.search(r"\b(13|14|15|16)[\"”',. ]", t)
        return f"mb-{m.group(1)}-m{c.group(1)}{c.group(2) or ''}-{size.group(1) if size else 'x'}-{cfg[0]}-{cfg[1]}"

    if kind == "gpu":
        if re.search(r"notebook|laptop|sestav|po[cč][ií]ta[cč]|\bpc\b|vodn[ií]\s*blok|backplate|ventil[aá]tor|chladi[cč]", t):
            return None
        base = None
        m = re.search(r"\brtx\s*(\d{4})\s*(ti\s*super|ti|super)?\b", t)
        if m:
            base = f"rtx{m.group(1)}{re.sub(r'\s+', '', m.group(2) or '')}"
        else:
            m = re.search(r"\brx\s*(\d{4})\s*(xtx|xt|gre)?\b", t)
            if m:
                base = f"rx{m.group(1)}{m.group(2) or ''}"
        if not base:
            return None
        if base in MULTI_VRAM_GPUS:
            vr = _gpu_vram(both)
            if not vr:
                return None
            return f"{base}-{vr}"
        return base

    if kind == "ram":
        if re.search(r"sestav|po[cč][ií]ta[cč]|\bpc\b|z[aá]kladn[ií] deska|procesor|cpu\b|"
                     r"\becc\b|server|rdimm|lrdimm|registered|macbook|imac|lpddr", both):
            return None
        if LAPTOP_WHOLE_MACHINE.search(title):
            return None
        is_sodimm = bool(re.search(r"so-?dimm|sodimm", both))
        if not is_sodimm and re.search(r"notebook|laptop|\bntb\b", both):
            return None  # ambiguous laptop ad without explicit SO-DIMM
        g = re.search(r"ddr\s*([45])\b", t)
        if not g:
            return None
        prefix = f"ddr{g.group(1)}-sodimm" if is_sodimm else f"ddr{g.group(1)}"
        # Reject mixed RAM bundles (e.g. "16GB + 16GB + 8GB", "2x 16GB + 2x8GB", "16GB, 8GB")
        if re.search(r"\b\d{1,3}\s*gb\s*(?:\+|,|&|\ba\b)\s*(?:\d+\s*x\s*)?\d{1,3}\s*gb\b", both):
            return None
        kits = [(int(c), int(e)) for c, e in re.findall(r"([124])\s*x\s*(\d{1,2})\s*gb", both)]
        if len(set(kits)) > 1:
            return None
        if kits:
            cnt, each = kits[0]
            tot = cnt * each
            if tot not in (8, 16, 32, 48, 64, 96, 128):
                return None
            return f"{prefix}-{cnt}x{each}gb"
        # Without explicit kit layout, reject multiple capacity mentions in title or ambiguous kits
        caps = re.findall(r"\b(4|8|16|32|64)\s*gb\b", t)
        if len(caps) != 1 or caps[0] not in ("8", "16", "32"):
            return None
        if re.search(r"\bkit\b|set\b|p[aá]r\b|dvojice|2ks|2\s*ks|2\s*moduly", both):
            return None
        return f"{prefix}-1x{int(caps[0])}gb"

    if kind == "camera":
        # Strict body-only: reject kits/bundles with unknown lenses
        if re.search(r"objektiv|\bkit\b|\+\s*\d{2}|\b\d{2}-\d{2,3}\s*mm\b|se\s+skl|s\s+objektiv|set\b|sada\b|bateriov[yý]\s*grip", t):
            return None
        m = re.search(r"sony\s*(?:alpha\s*)?a\s*(7c?|7r|7s|9|1|6\d00)\s*(v|iv|iii|ii|4|3|2)?\b", t)
        if m:
            return f"sony-a{m.group(1)}{m.group(2) or ''}-body"
        m = re.search(r"fuji(?:film)?\s*x-?\s*(t|s|e|h|pro)\s*(\d{1,2})\b", t)
        if m:
            return f"fuji-x{m.group(1)}{m.group(2)}-body"
        m = re.search(r"canon\s*(?:eos\s*)?(r\d{0,2}|\d{1,4}d)\s*(mark\s*(?:ii|iii|iv|2|3|4))?\b", t)
        if m:
            mk = re.sub(r"\s+", "", m.group(2) or "")
            return f"canon-{m.group(1)}{mk}-body"
        m = re.search(r"nikon\s*(z\s*\d{1,2}|zf|zfc|d\d{3,4})\b", t)
        if m:
            return f"nikon-{m.group(1).replace(' ', '')}-body"
        return None

    if kind == "lens":
        if re.search(r"t[eě]lo|fotoapar[aá]t|zrcadlovk|set\b|sada\b|\+", t):
            return None
        if re.search(r"canon\s*ef\s*50\s*mm.*(?:1[.,]8|f/?1[.,]8)", t):
            ver = "stm" if "stm" in t else "ii"
            return f"canon-ef-50-18-{ver}"
        if re.search(r"canon\s*ef\s*50\s*mm.*(?:1[.,]4|f/?1[.,]4)", t):
            return "canon-ef-50-14"
        if re.search(r"canon\s*rf\s*50\s*mm.*(?:1[.,]8|f/?1[.,]8)", t):
            return "canon-rf-50-18"
        if re.search(r"sony\s*(?:fe|e)\s*50\s*mm.*(?:1[.,]8|f/?1[.,]8)", t):
            mount = "fe" if re.search(r"\bfe\b", t) else "e"
            return f"sony-{mount}-50-18"
        if re.search(r"nikon.*50\s*mm.*(?:1[.,]8|f/?1[.,]8)", t):
            return "nikon-50-18"
        if re.search(r"helios\s*44\s*m", t):
            return "helios-44m"
        return None

    if kind == "audio":
        if re.search(r"pouze\s+(?:lev|prav|krabi[cč]|pouzdro)|jen\s+(?:lev|prav|krabi[cč]|pouzdro)|"
                     r"nab[ií]jec[ií]\s+pouzdro\s+(?:k|pro|na)|1:1|super\s*kopie", both):
            return None
        if re.search(r"airpods\s*pro\s*2\b|airpods\s*pro\s*2\.", t):
            return "airpods-pro-2"
        if re.search(r"airpods\s*pro\b(?!\s*[23])", t):
            return "airpods-pro-1"
        if re.search(r"airpods\s*4\b", t):
            return "airpods-4-anc" if re.search(r"\banc\b|potla[cč]en", both) else "airpods-4"
        if re.search(r"airpods\s*3\b", t):
            return "airpods-3"
        if re.search(r"wh-?1000\s*xm\s*5\b", t):
            return "sony-wh1000xm5"
        if re.search(r"wh-?1000\s*xm\s*4\b", t):
            return "sony-wh1000xm4"
        if re.search(r"wf-?1000\s*xm\s*5\b", t):
            return "sony-wf1000xm5"
        if re.search(r"galaxy\s*buds\s*3\s*pro\b", t):
            return "galaxy-buds-3-pro"
        if re.search(r"galaxy\s*buds\s*3\b(?!\s*pro)", t):
            return "galaxy-buds-3"
        if re.search(r"galaxy\s*buds\s*2\s*pro\b", t):
            return "galaxy-buds-2-pro"
        if re.search(r"hyperx\s*cloud\s*(?:iii|3)\b", t):
            return "hyperx-cloud-3"
        if re.search(r"hyperx\s*cloud\s*(?:ii|2)\b", t):
            return "hyperx-cloud-2"
        return None

    if kind == "watch":
        if re.search(r"apple\s*watch\s*ultra\s*2\b", t):
            return "aw-ultra-2"
        if re.search(r"apple\s*watch\s*ultra\b(?!\s*2)", t):
            return "aw-ultra-1"
        if re.search(r"apple\s*watch\s*se\s*(?:2|2022|2023|2024)\b", t):
            return "aw-se-2"
        m = re.search(r"apple\s*watch\s*(?:series\s*|s)?(7|8|9|10)\b", t)
        if m:
            return f"aw-s{m.group(1)}"
        m = re.search(r"galaxy\s*watch\s*(4|5|6|7)\s*(classic|pro|ultra)?\b", t)
        if m:
            var = f"-{m.group(2)}" if m.group(2) else ""
            return f"galaxy-watch-{m.group(1)}{var}"
        m = re.search(r"garmin\s*fenix\s*(6|7)\s*(pro|x|s)?\b", t)
        if m:
            var = f"-{m.group(2)}" if m.group(2) else ""
            return f"garmin-fenix-{m.group(1)}{var}"
        return None

    return None


# ---- comps, sold proxy, penalties & quantile statistics ---------------------
def percentile(sorted_vals: list[int | float], q: float) -> float:
    if not sorted_vals:
        return 0.0
    if len(sorted_vals) == 1:
        return float(sorted_vals[0])
    pos = (len(sorted_vals) - 1) * q
    lo = int(math.floor(pos))
    hi = int(math.ceil(pos))
    if lo == hi:
        return float(sorted_vals[lo])
    return sorted_vals[lo] + (sorted_vals[hi] - sorted_vals[lo]) * (pos - lo)


def add_comp(comps: dict, key: str, item: dict) -> bool:
    """Add item to comps if it is clean, non-reseller, non-duplicate, and not an extreme outlier."""
    price = item.get("price")
    if not price:
        return False
    title = item.get("title", "")
    desc = item.get("desc", "")
    if has_damage(title) or has_damage(desc):
        return False
    if SCAM_TEXT.search(title) or SCAM_TEXT.search(desc):
        return False
    if is_reseller_or_sold(title, desc):
        return False

    lst = comps.setdefault(key, {})
    sid = str(item["id"])
    sig = _title_sig(title)
    seller_id = item.get("seller_id")

    # Deduplicate repeated postings of the same ad (identical normalized title + price or same seller)
    for k, v in lst.items():
        if k == sid:
            continue
        prev_price = v[0]
        prev_sig = v[3] if len(v) >= 4 else None
        prev_seller = v[4] if len(v) >= 5 else None
        if sig and prev_sig and sig == prev_sig and abs(price - prev_price) <= 50:
            return False
        if seller_id and prev_seller and str(seller_id) == str(prev_seller):
            return False

    existing = [v[0] for k, v in lst.items() if k != sid]
    if len(existing) >= 6:
        med = statistics.median(existing)
        if price < 0.45 * med or price > 2.2 * med:
            return False  # reject accessories / extreme outliers before polluting comps

    # Preserve original first_seen_ts when re-seeing an existing comp (needed for 48h TTL accuracy)
    prev = lst.get(sid)
    first_ts = prev[1] if prev and len(prev) >= 2 else int(now().timestamp())
    url = item.get("url") or (prev[2] if prev and len(prev) >= 3 else "")
    entry = [int(price), int(first_ts), url, sig]
    if seller_id:
        entry.append(str(seller_id))
    elif prev and len(prev) >= 5:
        entry.append(prev[4])
    lst[sid] = entry
    return True


def prune_comps(comps: dict) -> None:
    cutoff = int((now() - timedelta(days=COMPS_MAX_AGE_D)).timestamp())
    for key in list(comps):
        d = {k: v for k, v in comps[key].items() if v[1] >= cutoff}
        if len(d) >= 6:
            med = statistics.median(v[0] for v in d.values())
            d = {k: v for k, v in d.items() if 0.45 * med <= v[0] <= 2.2 * med}
        if len(d) > COMPS_MAX_PER_KEY:
            d = dict(sorted(d.items(), key=lambda kv: kv[1][1])[-COMPS_MAX_PER_KEY:])
        if d:
            comps[key] = d
        else:
            del comps[key]


def compute_sold_stats(
    sold_records: list[dict],
    max_ttl_h: float = SOLD_MAX_TTL_H,
    min_samples: int = SOLD_MIN_SAMPLES,
) -> dict:
    """Aggregate disappeared comps (gone_ts - first_ts <= max_ttl_h) into per-key sold price proxies."""
    max_ttl_s = max_ttl_h * 3600.0
    buckets: dict[str, list[int]] = {}
    for rec in sold_records or []:
        if not isinstance(rec, dict):
            continue
        k = rec.get("key")
        p = rec.get("price")
        ft = rec.get("first_ts")
        gt = rec.get("gone_ts")
        if not k or not isinstance(p, (int, float)) or ft is None or gt is None:
            continue
        ttl = gt - ft
        if 0 <= ttl <= max_ttl_s:
            buckets.setdefault(k, []).append(int(round(p)))

    stats: dict[str, dict] = {}
    for k, prices in buckets.items():
        if len(prices) < min_samples:
            continue
        s = sorted(prices)
        stats[k] = {
            "n": len(s),
            "p25": int(round(percentile(s, EXIT_QUANTILE))),
            "median": int(round(statistics.median(s))),
        }
    return stats


def sample_sold_comps(
    comps: dict,
    state: dict,
    budget: int = SOLD_SAMPLE_BUDGET,
    fetcher=None,
    now_ts: int | None = None,
) -> dict:
    """Probe a bounded sample of comps for disappearance to build a realized-price upper bound."""
    fetch_fn = fetcher or detail
    t_now = int(now_ts if now_ts is not None else now().timestamp())
    sold = state.setdefault("sold", [])
    checks = state.setdefault("comp_checks", {})
    seen_sold = {(r.get("key"), str(r.get("id"))) for r in sold if isinstance(r, dict)}

    candidates: list[tuple[int, int, str, str, list]] = []
    max_ttl_s = SOLD_MAX_TTL_H * 3600.0
    for key, bucket in comps.items():
        if not isinstance(bucket, dict):
            continue
        for sid, v in bucket.items():
            if not isinstance(v, list) or len(v) < 3 or not v[2]:
                continue
            if (key, str(sid)) in seen_sold:
                continue
            first_ts = int(v[1])
            age = t_now - first_ts
            if age < 0 or age > max_ttl_s:
                continue
            last_chk = int(checks.get(str(sid), 0))
            candidates.append((last_chk, -first_ts, key, str(sid), v))

    candidates.sort(key=lambda x: (x[0], x[1]))
    checked = 0
    gone = 0
    recorded = 0
    for _, _, key, sid, v in candidates[: max(0, int(budget))]:
        url = v[2]
        d = fetch_fn(url)
        checked += 1
        checks[sid] = t_now
        if not isinstance(d, dict) or not d.get("ok"):
            continue
        if d.get("gone"):
            gone += 1
            first_ts = int(v[1])
            price = int(v[0])
            comps.get(key, {}).pop(sid, None)
            checks.pop(sid, None)
            if 0 <= t_now - first_ts <= max_ttl_s:
                sold.append({
                    "key": key,
                    "id": int(sid) if sid.isdigit() else sid,
                    "price": price,
                    "first_ts": first_ts,
                    "gone_ts": t_now,
                })
                recorded += 1

    # Prune old sold records and stale check timestamps
    cutoff = t_now - COMPS_MAX_AGE_D * 86400
    sold[:] = [
        r for r in sold
        if isinstance(r, dict) and r.get("gone_ts", 0) >= cutoff
    ][-SOLD_MAX_RECORDS:]
    live_ids = {str(sid) for b in comps.values() if isinstance(b, dict) for sid in b}
    for sid in list(checks):
        if sid not in live_ids:
            del checks[sid]

    state["sold_stats"] = compute_sold_stats(sold)
    return {
        "checked": checked,
        "gone": gone,
        "recorded": recorded,
        "sold_keys": len(state["sold_stats"]),
    }


def update_key_penalties(
    trades: dict,
    state: dict,
    now_ts: int | None = None,
) -> dict:
    """Penalize model keys whose alerts stayed hanging > STALE_HOURS (tightens MAX_RATIO for PENALTY_DAYS)."""
    t_now = int(now_ts if now_ts is not None else now().timestamp())
    penalties = state.setdefault("penalties", {})

    # Remove expired penalties
    for k in list(penalties):
        entry = penalties.get(k)
        if not isinstance(entry, dict) or entry.get("until_ts", 0) <= t_now:
            del penalties[k]

    stale_sec = STALE_HOURS * 3600.0
    penalty_sec = PENALTY_DAYS * 86400
    stale_by_key: dict[str, list[tuple[int, int]]] = {}
    for t in (trades or {}).values():
        if not isinstance(t, dict) or t.get("v", 1) < 2:
            continue
        if t.get("gone_ts") is not None:
            continue
        key = t.get("key")
        alert_ts = t.get("alert_ts")
        if not key or alert_ts is None:
            continue
        if t_now - alert_ts >= stale_sec:
            until_ts = int(alert_ts + stale_sec + penalty_sec)
            if until_ts > t_now:
                stale_by_key.setdefault(key, []).append((until_ts, int(t.get("id", 0))))

    for key, entries in stale_by_key.items():
        best_until, reason_id = max(entries, key=lambda x: x[0])
        prev = penalties.get(key)
        if isinstance(prev, dict) and prev.get("until_ts", 0) > best_until:
            best_until = prev["until_ts"]
        penalties[key] = {
            "until_ts": best_until,
            "max_ratio": PENALIZED_MAX_RATIO,
            "reason_id": reason_id,
            "stale_count": len(entries),
        }
    return penalties


def comp_stats(
    comps: dict,
    key: str,
    exclude_id: int,
    retail: dict | None = None,
    penalties: dict | None = None,
    sold_stats: dict | None = None,
    now_ts: int | None = None,
) -> dict | None:
    vals = sorted(v[0] for k, v in comps.get(key, {}).items() if k != str(exclude_id))
    if len(vals) < MIN_COMPS:
        return None
    med0 = statistics.median(vals)
    core = sorted(v for v in vals if 0.50 * med0 <= v <= 1.80 * med0)
    if len(core) < MIN_COMPS:
        return None
    med = statistics.median(core)
    p25 = percentile(core, EXIT_QUANTILE)
    p75 = percentile(core, 0.75)
    iqr_ratio = (p75 - p25) / med if med > 0 else 9.9
    if iqr_ratio > MAX_IQR_RATIO:
        return None  # mixed/noisy model -> do not trade

    t_now = int(now_ts if now_ts is not None else now().timestamp())
    p25_int = int(round(p25))

    # Retail/refurb price cap (upper bound = 80 % of new/refurb price)
    r_entry = (retail or {}).get(key)
    retail_new = (
        int(round(r_entry["new_czk"]))
        if isinstance(r_entry, dict) and isinstance(r_entry.get("new_czk"), (int, float)) and r_entry["new_czk"] > 0
        else None
    )
    retail_type = r_entry.get("type", "new") if (isinstance(r_entry, dict) and retail_new) else None
    retail_cap = int(round(retail_new * RETAIL_CAP_MULT)) if retail_new else None
    retail_verified = retail_cap is not None

    # Disappeared-comp proxy (upper bound only, requires n >= SOLD_MIN_SAMPLES)
    s_entry = (sold_stats or {}).get(key)
    sold_n = int(s_entry.get("n", 0)) if isinstance(s_entry, dict) else 0
    sold_p25 = (
        int(round(s_entry["p25"]))
        if isinstance(s_entry, dict) and sold_n >= SOLD_MIN_SAMPLES and s_entry.get("p25")
        else None
    )

    effective_exit = p25_int
    exit_source = "p25"
    if retail_cap is not None and retail_cap < effective_exit:
        effective_exit = retail_cap
        exit_source = "retail_cap"
    if sold_p25 is not None and sold_p25 < effective_exit:
        effective_exit = sold_p25
        exit_source = "sold_p25"

    # Active stale-alert penalty tightens max_ratio from 0.80 -> 0.72 for 7 days
    pen = (penalties or {}).get(key)
    penalized = isinstance(pen, dict) and pen.get("until_ts", 0) > t_now
    max_ratio = float(pen.get("max_ratio", PENALIZED_MAX_RATIO)) if penalized else MAX_RATIO
    penalty_mult = round(max_ratio / MAX_RATIO, 3) if MAX_RATIO > 0 else 1.0

    return {
        "median": int(round(med)),
        "p25": p25_int,
        "p75": int(round(p75)),
        "iqr_ratio": round(iqr_ratio, 3),
        "min": int(core[0]),
        "second_min": int(core[1]) if len(core) >= 2 else int(core[0]),
        "n": len(core),
        "retail_new": retail_new,
        "retail_type": retail_type,
        "retail_cap": retail_cap,
        "retail_verified": retail_verified,
        "sold_p25": sold_p25,
        "sold_n": sold_n,
        "effective_exit": effective_exit,
        "exit_source": exit_source,
        "max_ratio": max_ratio,
        "penalty_mult": penalty_mult,
        "penalized": penalized,
    }


# ---- discord ----------------------------------------------------------------
def discord(payload: dict) -> None:
    if DRY or not WEBHOOK:
        msg = json.dumps(payload, ensure_ascii=False)[:600]
        print("[discord]", msg.encode("ascii", "replace").decode("ascii"))
        return
    payload.setdefault("username", "Bazoš Sniper v3")
    for _ in range(4):
        try:
            r = requests.post(WEBHOOK, json=payload, timeout=20)
            if r.status_code == 429:
                time.sleep(float(r.json().get("retry_after", 2)) + 0.5)
                continue
            time.sleep(0.6)
            return
        except requests.RequestException:
            time.sleep(2)


def kc(v: float) -> str:
    return f"{int(round(v)):,}".replace(",", " ") + " Kč"


# ---- detail page ------------------------------------------------------------
def parse_detail_html(text: str, status_code: int = 200) -> dict:
    """Parse Bazos ad detail HTML (description, phone presence, views, seller_id)."""
    m = re.search(r"<div class=popisdetail>(.*?)</div>", text, re.S)
    if not m:
        return {"ok": True, "gone": status_code == 404}
    desc = html.unescape(re.sub("<[^>]+>", " ", m.group(1)))
    has_phone = bool(re.search(r"zobraz\s*[čc][ií]slo|tel:", text, re.I))
    vm = re.search(r"Vid[eě]lo:.*?(\d[\d\s]*)\s*lid[ií]", text, re.I | re.S)
    views = int(re.sub(r"\s+", "", vm.group(1))) if vm else None
    sm = re.search(r"odeslatakci\(\s*['\"]rating['\"]\s*,\s*['\"](\d+)['\"]", text, re.I)
    seller_id = sm.group(1) if sm else None
    return {
        "ok": True,
        "gone": False,
        "desc": re.sub(r"\s+", " ", desc).strip(),
        "has_phone": has_phone,
        "views": views,
        "seller_id": seller_id,
    }


def detail(url: str) -> dict:
    """Bazos: deleted ad -> 301 redirect; live ad -> page with popisdetail."""
    r = fetch(url)
    time.sleep(1.0)
    if r is None:
        return {"ok": False}
    if r.status_code in (301, 302):
        return {"ok": True, "gone": True}
    return parse_detail_html(r.text, r.status_code)


# ---- deal evaluation --------------------------------------------------------
def evaluate_decision(
    item: dict,
    kind: str,
    comps: dict,
    detail_info: dict | None = None,
    retail: dict | None = None,
    penalties: dict | None = None,
    sold_stats: dict | None = None,
    now_ts: int | None = None,
) -> dict:
    """Pure decision engine (also used by unit/replay tests).

    Returns {"ok": bool, "reason": str, ...}.
    """
    price = item.get("price")
    if not price or price < MIN_ASK:
        return {"ok": False, "reason": "price_low"}
    if price > MAX_ASK:
        return {"ok": False, "reason": "over_max_ask"}
    if is_reseller_or_sold(item.get("title", ""), item.get("desc", "")):
        return {"ok": False, "reason": "reseller_or_sold_blocked"}
    key = model_key(kind, item.get("title", ""), item.get("desc", ""))
    if not key:
        return {"ok": False, "reason": "no_model_key"}
    st = comp_stats(
        comps,
        key,
        item["id"],
        retail=retail,
        penalties=penalties,
        sold_stats=sold_stats,
        now_ts=now_ts,
    )
    if not st:
        return {"ok": False, "reason": "weak_or_noisy_comps", "key": key}

    ratio = price / st["median"]
    if ratio > st["max_ratio"]:
        reason = "penalized_above_max_ratio" if (st["penalized"] and ratio <= MAX_RATIO) else "above_max_ratio"
        return {"ok": False, "reason": reason, "key": key, "ratio": round(ratio, 3), "max_ratio": st["max_ratio"]}
    if ratio < MIN_RATIO:
        return {"ok": False, "reason": "below_min_ratio_scam", "key": key, "ratio": round(ratio, 3)}
    # Isolated extreme low outlier among many comps -> high scam/defect probability
    if st["n"] >= 15 and price < st["second_min"] * 0.80:
        return {"ok": False, "reason": "isolated_low_outlier", "key": key}

    is_prague = bool(PRAGUE_LOC.search(item.get("loc", "")))
    ship = SHIP_PRAGUE if is_prague else SHIP_COST
    exit_price = st["effective_exit"]
    profit = exit_price * (1 - SELL_FEE) - price - ship
    roi = profit / price if price > 0 else 0.0
    if profit < MIN_PROFIT:
        return {
            "ok": False,
            "reason": "low_profit",
            "key": key,
            "profit": int(round(profit)),
            "exit_price": exit_price,
            "exit_source": st["exit_source"],
        }
    if roi < MIN_ROI:
        return {"ok": False, "reason": "low_roi", "key": key, "roi": round(roi, 3)}

    est_hours = EST_HOURS_PRAGUE if is_prague else EST_HOURS_SHIP
    hourly_czk = int(round(profit / est_hours)) if est_hours > 0 else 0

    if detail_info is not None:
        if detail_info.get("gone"):
            return {"ok": False, "reason": "already_gone", "key": key}
        desc = detail_info.get("desc", "") or item.get("desc", "")
        full_text = f"{item.get('title', '')} {desc}"
        if is_reseller_or_sold(item.get("title", ""), desc):
            return {"ok": False, "reason": "reseller_or_sold_blocked", "key": key}
        if has_damage(full_text):
            return {"ok": False, "reason": "damage_blocked", "key": key}
        if SCAM_TEXT.search(full_text):
            return {"ok": False, "reason": "scam_text_blocked", "key": key}
        pickup = bool(PICKUP_ONLY.search(desc))
        if pickup and not is_prague:
            return {"ok": False, "reason": "pickup_outside_prague", "key": key}

        views = detail_info.get("views")
        seller_id = detail_info.get("seller_id")
        scam_score = 0
        if detail_info.get("has_phone") is False:
            scam_score += 2
        if len(desc.strip()) < 25 and price >= 1500:
            scam_score += 1
        if ratio < 0.58 and not is_prague:
            scam_score += 1
        if isinstance(views, int) and views >= HIGH_VIEWS_THRESHOLD * 3:
            scam_score += 2
        elif isinstance(views, int) and views >= HIGH_VIEWS_THRESHOLD and ratio < 0.72:
            scam_score += 1
        if scam_score >= 2:
            return {
                "ok": False,
                "reason": "scam_score_blocked",
                "key": key,
                "scam_score": scam_score,
                "views": views,
            }

        return {
            "ok": True,
            "reason": "alert",
            "key": key,
            "stats": st,
            "ratio": round(ratio, 3),
            "exit_price": exit_price,
            "exit_source": st["exit_source"],
            "retail_verified": st["retail_verified"],
            "retail_new": st["retail_new"],
            "retail_type": st["retail_type"],
            "retail_cap": st["retail_cap"],
            "sold_p25": st["sold_p25"],
            "sold_n": st["sold_n"],
            "penalized": st["penalized"],
            "max_ratio": st["max_ratio"],
            "ship": ship,
            "profit": int(round(profit)),
            "roi": round(roi, 3),
            "est_hours": est_hours,
            "hourly_czk": hourly_czk,
            "is_prague": is_prague,
            "pickup_only": pickup,
            "ships": bool(SHIPS.search(desc)),
            "scam_score": scam_score,
            "views": views,
            "seller_id": seller_id,
        }

    return {
        "ok": True,
        "reason": "precheck_ok",
        "key": key,
        "stats": st,
        "exit_price": exit_price,
        "exit_source": st["exit_source"],
        "retail_verified": st["retail_verified"],
        "profit": int(round(profit)),
        "hourly_czk": hourly_czk,
    }


def build_alert_embed(item: dict, res: dict) -> dict:
    """Build Discord alert embed with timing warning, Kč/h estimate, retail check, and checklist."""
    st = res["stats"]
    flags = []
    if res["is_prague"]:
        flags.append("🏙️ Praha (osobně = 0 riziko)")
    elif res["ships"]:
        flags.append("📦 posílá zásilkou")
    if res["pickup_only"]:
        flags.append("📍 jen osobní odběr (Praha)")
    if res.get("views") is not None:
        flags.append(f"👁️ {res['views']} zhlédnutí")

    exit_labels = {
        "p25": "P25",
        "retail_cap": "strop 80 % nového",
        "sold_p25": f"prodané P25 (n={st.get('sold_n', 0)})",
    }
    exit_lbl = exit_labels.get(res.get("exit_source", "p25"), "P25")

    lines = [
        f"⏱️ **Reaguj do 10 min** (skutečně levné kusy mizí do 15–40 min)",
        f"**{kc(item['price'])}** vs exit **{kc(res['exit_price'])}** ({exit_lbl}) · "
        f"P25 {kc(st['p25'])} / medián {kc(st['median'])} (n={st['n']}, IQR={int(st['iqr_ratio']*100)} %)",
    ]
    if res.get("retail_verified") and res.get("retail_new"):
        kind_lbl = "repas" if res.get("retail_type") == "refurb" else "nový"
        lines.append(f"🏷️ Strop ({kind_lbl} {kc(res['retail_new'])} × 80 %): **{kc(res['retail_cap'])}**")
    else:
        lines.append("⚠️ **bez ověření nové ceny** (chybí v `retail.json` – nepočítá se do GO/KILL)")

    lines.append(
        f"Čistý zisk (exit − 6 % − {res['ship']} Kč): **{kc(res['profit'])}** "
        f"(ROI {int(res['roi']*100)} %) · odhad **~{kc(res['hourly_czk'])}/h** (~{res['est_hours']:.1f} h práce)"
    )
    lines.append(f"Model: `{res['key']}` · {item.get('loc', '')}" + (" · " + " · ".join(flags) if flags else ""))
    lines.append("✅ **Checklist:** ověř iCloud/IMEI a funkčnost na místě · nikdy záloha předem · zkontroluj cenu nového kusu.")

    emb = {
        "title": item["title"][:200],
        "url": item["url"],
        "color": 0x2ecc71 if res.get("retail_verified") else 0xf39c12,
        "description": "\n".join(lines),
        "footer": {"text": f"PAPÍROVÝ REŽIM v3 · strop {kc(MAX_ASK)} · nic se nekupuje"},
        "timestamp": now().isoformat(),
    }
    if item.get("img"):
        emb["thumbnail"] = {"url": item["img"]}
    return emb


def evaluate(
    item: dict,
    kind: str,
    comps: dict,
    state: dict,
    trades: dict,
    retail: dict | None = None,
) -> None:
    key = model_key(kind, item["title"], item["desc"])
    if not key or not item["price"]:
        return
    penalties = state.get("penalties", {})
    sold_stats = state.get("sold_stats", {})
    pre = evaluate_decision(
        item, kind, comps,
        detail_info=None, retail=retail, penalties=penalties, sold_stats=sold_stats,
    )
    add_comp(comps, key, item)
    state["stats"]["new_seen"] = state["stats"].get("new_seen", 0) + 1
    if not pre["ok"]:
        r = pre["reason"]
        if r in ("below_min_ratio_scam", "isolated_low_outlier"):
            state["stats"]["scam_blocked"] = state["stats"].get("scam_blocked", 0) + 1
        elif r == "over_max_ask":
            state["stats"]["over_cap"] = state["stats"].get("over_cap", 0) + 1
        elif r == "reseller_or_sold_blocked":
            state["stats"]["reseller_blocked"] = state["stats"].get("reseller_blocked", 0) + 1
        elif r == "penalized_above_max_ratio":
            state["stats"]["penalized_blocked"] = state["stats"].get("penalized_blocked", 0) + 1
        return

    sid = str(item["id"])
    if sid in trades:
        return
    d = detail(item["url"])
    if not d.get("ok"):
        return
    res = evaluate_decision(
        item, kind, comps,
        detail_info=d, retail=retail, penalties=penalties, sold_stats=sold_stats,
    )
    if not res["ok"]:
        r = res["reason"]
        if "damage" in r:
            state["stats"]["damage_blocked"] = state["stats"].get("damage_blocked", 0) + 1
        elif "scam" in r:
            state["stats"]["scam_blocked"] = state["stats"].get("scam_blocked", 0) + 1
        elif "pickup" in r:
            state["stats"]["pickup_blocked"] = state["stats"].get("pickup_blocked", 0) + 1
        elif "reseller" in r:
            state["stats"]["reseller_blocked"] = state["stats"].get("reseller_blocked", 0) + 1
        # If detail exposed damage/scam/reseller, purge the comp added during precheck
        if r in ("damage_blocked", "scam_text_blocked", "scam_score_blocked", "reseller_or_sold_blocked", "already_gone"):
            comps.get(key, {}).pop(sid, None)
        return

    st = res["stats"]
    trades[sid] = {
        "v": SCHEMA_VERSION,
        "id": item["id"],
        "url": item["url"],
        "title": item["title"][:120],
        "key": key,
        "ask": item["price"],
        "median": st["median"],
        "p25": st["p25"],
        "exit_price": res["exit_price"],
        "exit_source": res["exit_source"],
        "retail_verified": res["retail_verified"],
        "iqr": st["iqr_ratio"],
        "n": st["n"],
        "profit": res["profit"],
        "roi": res["roi"],
        "hourly_czk": res["hourly_czk"],
        "loc": item["loc"],
        "is_prague": res["is_prague"],
        "damage": False,
        "pickup_only": res["pickup_only"],
        "views": res.get("views"),
        "seller_id": res.get("seller_id"),
        "alert_ts": int(now().timestamp()),
        "gone_ts": None,
        "checks": 0,
    }
    emb = build_alert_embed(item, res)
    discord({"embeds": [emb]})
    state["stats"]["alerts"] = state["stats"].get("alerts", 0) + 1


# ---- zero-capital Prague "Daruji / za odvoz" track --------------------------
def is_good_free_item(item: dict) -> bool:
    if "zdarma" not in item.get("price_raw", "").lower():
        return False
    if not PRAGUE_LOC.search(item.get("loc", "")):
        return False
    title = item.get("title", "")
    desc = item.get("desc", "")
    if is_sold_or_reserved(title, desc):
        return False
    txt = f"{title} {desc}"
    if FREE_BAD.search(txt):
        return False
    return bool(FREE_GOOD.search(txt))


def scan_free_praha(free_log: dict, state: dict, seeding: bool) -> None:
    if not ENABLE_FREE_PRAHA:
        return
    for sub in FREE_SUBS:
        items = fetch_free_page(sub)
        if items is None:
            state["stats"]["errors"] = state["stats"].get("errors", 0) + 1
            continue
        for it in items:
            sid = str(it["id"])
            if sid in free_log:
                continue
            if not is_good_free_item(it):
                continue
            free_log[sid] = {
                "id": it["id"],
                "sub": sub,
                "url": it["url"],
                "title": it["title"][:120],
                "loc": it["loc"],
                "seen_ts": int(now().timestamp()),
                "alerted": not seeding,
            }
            if not seeding:
                emb = {
                    "title": f"🆓 {it['title'][:190]}",
                    "url": it["url"],
                    "color": 0x9b59b6,
                    "description": (
                        f"**Zdarma (0 Kč kapitál)** · {it['loc']} · sekce `{sub}`\n"
                        f"{it['desc'][:220]}"
                    ),
                    "footer": {"text": "NULOVÝ KAPITÁL · Praha Daruji / za odvoz"},
                    "timestamp": now().isoformat(),
                }
                if it.get("img"):
                    emb["thumbnail"] = {"url": it["img"]}
                discord({"embeds": [emb]})
                state["stats"]["free_alerts"] = state["stats"].get("free_alerts", 0) + 1


def scan_category(
    sub: str,
    cat: str,
    kind: str,
    comps: dict,
    state: dict,
    trades: dict,
    seeding: bool,
    retail: dict | None = None,
) -> None:
    ck = f"{sub}/{cat}"
    cs = state["cats"].setdefault(ck, {"last_id": 0})
    last = cs["last_id"]
    newest = last
    off = 0
    for _ in range(SEED_PAGES if seeding else PASS_PAGES):
        items = fetch_page(sub, cat, off)
        if items is None:
            state["stats"]["errors"] = state["stats"].get("errors", 0) + 1
            break
        if not items:
            break
        for it in items:
            newest = max(newest, it["id"])
            if it["id"] > last and not seeding and last > 0:
                evaluate(it, kind, comps, state, trades, retail=retail)
            else:
                k = model_key(kind, it["title"], it["desc"])
                if k and it["price"]:
                    add_comp(comps, k, it)
        nontop = [x["id"] for x in items if not x["top"]]
        if not seeding and last > 0 and nontop and max(nontop) <= last:
            break
        off += 40
    cs["last_id"] = newest


def track_trades(trades: dict, budget: int = 25) -> None:
    t_now = now().timestamp()
    open_ = [
        t for t in trades.values()
        if t.get("v", 1) >= 2
        and t["gone_ts"] is None
        and t_now - t["alert_ts"] < TRACK_DAYS * 86400
    ]
    open_.sort(key=lambda t: t.get("last_check", 0))
    for t in open_[:budget]:
        d = detail(t["url"])
        t["checks"] += 1
        t["last_check"] = int(t_now)
        if d.get("ok") and d.get("gone"):
            t["gone_ts"] = int(now().timestamp())


def build_summary_embed(
    trades: dict,
    free_log: dict,
    state: dict,
    comps: dict,
    retail: dict | None = None,
    sold_stats: dict | None = None,
) -> dict:
    t_now = now().timestamp()
    recent = [t for t in trades.values() if t.get("v", 1) >= 2]
    week = [t for t in recent if t_now - t["alert_ts"] < 7 * 86400]
    day = [t for t in week if t_now - t["alert_ts"] < 86400]
    gone30m = {t["id"] for t in week if t["gone_ts"] and t["gone_ts"] - t["alert_ts"] <= 1800}
    # Alerts without retail verification do NOT count toward the GO/KILL threshold
    gone2h = {
        t["id"] for t in week
        if t["gone_ts"]
        and t["gone_ts"] - t["alert_ts"] <= 7200
        and t.get("profit", 0) >= MIN_PROFIT
        and t.get("retail_verified", True) is not False
    }
    gone24 = {t["id"] for t in week if t["gone_ts"] and t["gone_ts"] - t["alert_ts"] <= 86400}
    unverified_cnt = sum(1 for t in week if t.get("retail_verified") is False)
    free_24h = [f for f in free_log.values() if f.get("alerted") and t_now - f["seen_ts"] < 86400]
    pnl_week = sum(t["profit"] for t in week)
    pnl_gone2h = sum(t["profit"] for t in week if t["id"] in gone2h)
    eff_sold = sold_stats if sold_stats is not None else state.get("sold_stats", {})
    penalties = state.get("penalties", {})
    active_pen = sum(1 for p in penalties.values() if isinstance(p, dict) and p.get("until_ts", 0) > t_now)
    eligible = sum(1 for k in comps if comp_stats(comps, k, -1, retail=retail, penalties=penalties, sold_stats=eff_sold))
    best = sorted(week, key=lambda t: -t["profit"])[:5]
    lines = []
    for t in best:
        if t["id"] in gone30m:
            tag = " 🔥 zmizel ≤30 min"
        elif t["id"] in gone2h:
            tag = " ⚡ zmizel ≤2 h"
        elif t["id"] in gone24:
            tag = " ✅ zmizel ≤24 h"
        else:
            tag = " ⏳ visí"
        if t.get("retail_verified") is False:
            tag += " (bez ověření nové ceny)"
        lines.append(f"• [{t['title'][:55]}]({t['url']}) – {kc(t['ask'])}, zisk ~{kc(t['profit'])}{tag}")

    started = state.get("v2_started_ts", t_now)
    days = int((t_now - started) // 86400) + 1
    verdict = ""
    if days >= 3:
        rate_week = len(gone2h) * 7.0 / max(days, 1)
        if rate_week < 3.0:
            verdict = (
                f"\n⚠️ **KILL SIGNÁL:** tempo ověřených (zmizelo ≤2 h, zisk ≥{kc(MIN_PROFIT)}) "
                f"je ~{rate_week:.1f}/týden (< 3/týden) → vypnout elektroniku (`ENABLE_DEALS=0`) "
                "a nechat jen bezkapitálovou cestu."
            )
        else:
            verdict = (
                f"\n✅ **Průběžně OK:** tempo ověřených (zmizelo ≤2 h, zisk ≥{kc(MIN_PROFIT)}) "
                f"je ~{rate_week:.1f}/týden (≥ 3/týden)."
            )

    return {
        "title": f"📊 Bazoš Sniper v3 – denní report (den {days} nízkokapitálového testu)",
        "color": 0x3498db,
        "description": (
            f"Strop nákupu: **{kc(MAX_ASK)}** · Exit: **min(P25, 80 % nového, prodané P25)** · "
            f"Min. zisk: **{kc(MIN_PROFIT)}** (ROI ≥ {int(MIN_ROI*100)} %)\n"
            f"Alerty za 24 h: **{len(day)}** · za 7 dní: **{len(week)}**"
            + (f" (z toho {unverified_cnt} bez ověření nové ceny)" if unverified_cnt else "") + "\n"
            f"🔥 **Zmizelo ≤30 min:** **{len(gone30m)}/{len(week)}** · "
            f"⚡ **≤2 h (ověřený důkaz podhodnocení):** **{len(gone2h)}/{len(week)}** (zisk {kc(pnl_gone2h)})\n"
            f"Zmizelo do 24 h: **{len(gone24)}/{len(week)}**\n"
            f"Konzervativní virtuální zisk 7 d: **{kc(pnl_week)}**\n"
            f"🆓 Praha Daruji/odvoz za 24 h: **{len(free_24h)}**\n"
            f"Blokováno: vady {state['stats'].get('damage_blocked', 0)} · "
            f"scam/extrém {state['stats'].get('scam_blocked', 0)} · "
            f"překupník/prodáno {state['stats'].get('reseller_blocked', 0)} · "
            f"penalizace {state['stats'].get('penalized_blocked', 0)} · "
            f"nad strop {state['stats'].get('over_cap', 0)} · "
            f"osobně mimo Prahu {state['stats'].get('pickup_blocked', 0)}\n"
            f"Modely v databázi: {len(comps)} (**použitelných: {eligible}** s n≥{MIN_COMPS}, IQR≤{int(MAX_IQR_RATIO*100)} %) · "
            f"záznamů: {sum(len(v) for v in comps.values())} · "
            f"prodané proxy klíče: {len(eff_sold)} · aktivní penalizace: {active_pen}\n\n"
            + ("**Nejlepší čisté příležitosti (v3):**\n" + "\n".join(lines) if lines else "Zatím žádná čistá příležitost do 3 500 Kč.")
            + "\n\nKritérium GO po 3–5 dnech: ≥3 ověřené alerty/týden (≤3 500 Kč, zisk ≥450 Kč, zmizelé ≤2 h)."
            + verdict
        ),
        "footer": {"text": f"PAPÍROVÝ REŽIM v3 · strop {kc(MAX_ASK)} · nic se nekupuje"},
        "timestamp": now().isoformat(),
    }


def summary(
    trades: dict,
    free_log: dict,
    state: dict,
    comps: dict,
    retail: dict | None = None,
) -> None:
    discord({"embeds": [build_summary_embed(trades, free_log, state, comps, retail=retail)]})


def migrate_if_needed(state: dict, comps: dict) -> bool:
    """When upgrading schema (<3 -> 3), reset polluted comps & re-seed cleanly."""
    if state.get("schema_version") == SCHEMA_VERSION:
        return False
    comps.clear()
    state["schema_version"] = SCHEMA_VERSION
    state["seeded"] = False
    state["cats"] = {}
    state["stats"] = {}
    state["penalties"] = {}
    state["sold"] = []
    state["sold_stats"] = {}
    state["comp_checks"] = {}
    state["v2_started_ts"] = int(now().timestamp())
    return True


def one_pass(
    comps: dict,
    state: dict,
    trades: dict,
    free_log: dict,
    retail: dict | None = None,
) -> None:
    if retail is None:
        retail = load_retail()
    seeding = not state.get("seeded")
    if not seeding and ENABLE_DEALS:
        update_key_penalties(trades, state)
    if ENABLE_DEALS:
        for sub, cat, kind in CATEGORIES:
            scan_category(sub, cat, kind, comps, state, trades, seeding, retail=retail)
    scan_free_praha(free_log, state, seeding)
    if seeding:
        state["seeded"] = True
        state["v2_started_ts"] = int(now().timestamp())
        eligible = sum(1 for k in comps if comp_stats(comps, k, -1, retail=retail))
        discord({"embeds": [{
            "title": "🟢 Bazoš Sniper v3 spuštěn (strop nového + prodané proxy + penalizace)",
            "color": 0x2ecc71,
            "description": (
                f"Čistá databáze v3: **{sum(len(v) for v in comps.values())}** záznamů, "
                f"**{len(comps)}** přísných modelů (**{eligible}** splňuje n≥{MIN_COMPS} a IQR≤{int(MAX_IQR_RATIO*100)} %), "
                f"strop nové ceny pro **{len(retail)}** modelů.\n"
                f"Pravidla: nákup **≤ {kc(MAX_ASK)}**, exit = **min(P25, 80 % nového, prodané P25)**, "
                f"zisk **≥ {kc(MIN_PROFIT)}** a ROI ≥ {int(MIN_ROI*100)} %.\n"
                f"Tvrdý blok: vady, podvody, překupníci/duplicity/PRODÁNO, osobní odběr mimo Prahu, příslušenství a bundly.\n"
                f"Zpětná vazba: alert visící >3 h zpřísní model na max 72 % mediánu na 7 dní.\n"
                f"Navíc hlídám **Praha Daruji/za odvoz (0 Kč kapitál)**.\n"
                "Denní report ve 20:00 s metrikou zmizení do 2 h."
            ),
        }]})
    else:
        if ENABLE_DEALS:
            track_trades(trades)
            update_key_penalties(trades, state)
            sample_sold_comps(comps, state, budget=SOLD_SAMPLE_BUDGET)


def main() -> int:
    DATA.mkdir(exist_ok=True)
    state = load(STATE_PATH, {})
    state.setdefault("cats", {})
    state.setdefault("stats", {})
    state.setdefault("penalties", {})
    state.setdefault("sold", [])
    state.setdefault("sold_stats", {})
    comps = load(COMPS_PATH, {})
    trades = load(TRADES_PATH, {})
    free_log = load(FREE_PATH, {})
    retail = load_retail(RETAIL_PATH)

    migrate_if_needed(state, comps)

    t_end = time.time() + LOOP_MINUTES * 60
    passes = 0
    while True:
        one_pass(comps, state, trades, free_log, retail=retail)
        passes += 1
        prune_comps(comps)
        prague = now() + timedelta(hours=1)
        today = prague.strftime("%Y-%m-%d")
        if prague.hour >= 20 and state.get("last_report") != today and state.get("seeded"):
            summary(trades, free_log, state, comps, retail=retail)
            state["last_report"] = today
        state["last_run"] = now().isoformat()
        if not DRY:
            save(STATE_PATH, state)
            save(COMPS_PATH, comps)
            save(TRADES_PATH, trades)
            save(FREE_PATH, free_log)
        if time.time() + POLL_SEC > t_end:
            break
        time.sleep(POLL_SEC)
    print(
        f"passes={passes} comps_keys={len(comps)} trades={len(trades)} "
        f"free={len(free_log)} retail={len(retail)} sold_keys={len(state.get('sold_stats', {}))} "
        f"penalties={len(state.get('penalties', {}))} stats={state['stats']}"
    )
    return 0


if __name__ == "__main__":
    sys.exit(main())
