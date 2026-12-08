"""Bazos Sniper - paper-trading deal finder.

Runs on GitHub Actions (no PC needed). Polls Bazos.cz categories, builds a
price database (comps) per normalized model, flags listings far below the
median asking price, posts alerts to Discord and keeps a virtual P&L log
(paper mode: no real money is spent).
"""
from __future__ import annotations

import html
import json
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

WEBHOOK = os.environ.get("DISCORD_WEBHOOK", "").strip()
LOOP_MINUTES = float(os.environ.get("LOOP_MINUTES", "0"))  # 0 = single pass
POLL_SEC = int(os.environ.get("POLL_SEC", "180"))
DRY = os.environ.get("DRY_RUN") == "1"

UA = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
      "(KHTML, like Gecko) Chrome/131.0 Safari/537.36")
S = requests.Session()
S.headers.update({"User-Agent": UA, "Accept-Language": "cs-CZ,cs;q=0.9"})

# ---- strategy parameters (paper mode) --------------------------------------
MIN_COMPS = 6            # need at least this many comparable listings
MAX_RATIO = 0.78         # ask must be <= 78 % of median ask
MIN_RATIO = 0.45         # below 45 % of median = accessory / scam / broken
EXIT_FACTOR = 0.92       # expected real sale price = 92 % of median ask
SELL_FEE = 0.06          # marketplace fee when reselling (Aukro ~5.5-7.5 %)
SHIP_COST = 150          # Kc, shipping in + out (Zasilkovna)
MIN_PROFIT = 1500        # Kc, minimum estimated profit to alert
COMPS_MAX_AGE_D = 45
COMPS_MAX_PER_KEY = 400
TRACK_DAYS = 7
SEED_PAGES = 30
PASS_PAGES = 12

CATEGORIES = [
    ("mobil", "apple", "iphone"),
    ("pc", "playstation", "console"),
    ("pc", "notebook", "macbook"),
    ("pc", "graficka", "gpu"),
    ("pc", "pamet", "ram"),
    ("foto", "digitalni", "camera"),
    ("foto", "zrcadlovky", "camera"),
]

BAD_TITLE = re.compile(
    r"koup[ií]m|sh[aá]n[ií]m|vym[eě]n[ií]m|v[yý]m[eě]n[ay]|pron[aá]jem|pronaj|"
    r"na d[ií]ly|nefunk[cč]n|rozbit|praskl|icloud|blokovan|zablokovan|"
    r"pouze (kryt|obal|krabic)|krabice od|n[aá]hradn[ií]|\bkryt\b|\bobal\b",
    re.I)
DAMAGE = re.compile(
    r"praskl|rozbit|nefunk|vadn|po[sš]kozen|nejde |nefunguje|icloud|blokac|"
    r"z[aá]vad|vym[eě]n[eě]n[yý] displej|neorig|kopie|replika",
    re.I)
SHIPS = re.compile(r"z[aá]silkovn|bal[ií]kovn|po[sš]lu|za[sš]lu|zasl[aá]n|"
                   r"odesl|po[sš]tou|dob[ií]rk|ppl|dpd|z-?box|alzabox", re.I)
PICKUP_ONLY = re.compile(r"pouze osobn|jen osobn|nepos[ií]l[aá]m|nezas[ií]l[aá]m", re.I)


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
    tmp.write_text(json.dumps(obj, ensure_ascii=False, separators=(",", ":")),
                   encoding="utf-8")
    tmp.replace(path)


# ---- parsing ----------------------------------------------------------------
def parse_price(s: str | None) -> int | None:
    if not s:
        return None
    d = re.sub(r"[^\d]", "", s)
    if not d:
        return None
    v = int(d)
    return v if 500 <= v <= 400000 else None


def parse_list(text: str, sub: str) -> list[dict]:
    out = []
    for blk in text.split('<div class="inzeraty inzeratyflex">')[1:]:
        m = re.search(r'href="(/inzerat/(\d+)/[^"]*)"', blk)
        if not m:
            continue
        ti = re.search(r"<h2 class=nadpis><a [^>]*>(.*?)</a>", blk, re.S)
        pr = re.search(r'<div class="inzeratycena"><b><span translate="no">\s*(.*?)</span>', blk, re.S)
        lo = re.search(r'<div class="inzeratylok">(.*?)<br>', blk, re.S)
        im = re.search(r'<img src="([^"]+)"', blk)
        ds = re.search(r"<div class=popis>(.*?)</div>", blk, re.S)
        out.append({
            "id": int(m.group(2)),
            "url": f"https://{sub}.bazos.cz{m.group(1)}",
            "title": html.unescape(re.sub("<[^>]+>", "", ti.group(1))).strip() if ti else "",
            "price": parse_price(pr.group(1) if pr else None),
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
    time.sleep(1.2)
    if r is None or r.status_code != 200:
        return None
    return parse_list(r.text, sub)


# ---- model normalization ----------------------------------------------------
def _storage(t: str) -> str | None:
    m = re.search(r"\b(1|2)\s*tb\b", t)
    if m:
        return f"{m.group(1)}tb"
    m = re.search(r"\b(64|128|256|512)\s*gb?\b", t)
    return f"{m.group(1)}gb" if m else None


def model_key(kind: str, title: str, desc: str = "") -> str | None:
    t = " " + title.lower().replace("\u00a0", " ") + " "
    d = " " + desc.lower().replace("\u00a0", " ") + " "
    if BAD_TITLE.search(t):
        return None
    if kind == "iphone":
        m = re.search(r"iphone\s*(1[1-9]|air|se)\s*(pro\s*max|pro|plus|max|mini|e)?\b", t)
        if not m:
            return None
        gen, var = m.group(1), re.sub(r"\s+", "", m.group(2) or "")
        st = _storage(t) or _storage(d)
        if not st:
            return None
        return f"iphone-{gen}{('-' + var) if var else ''}-{st}"
    if kind == "console":
        if re.search(r"\b(hra|hry|her|ovlada[cč]e?|dualsense|joy-?con|kamera|nab[ií]je[cč]ka|"
                     r"stojan|kabel|sluch[aá]tka|headset|disk na|kryt|obal|skin|"
                     r"chladi[cč]|volant|pronaj|p[uů]j[cč]en)", t):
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
        if re.search(r"switch", t):
            if re.search(r"switch\s*2", t):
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
        size = re.search(r"\b(13|14|15|16)[\"”',. ]", t)
        return f"mb-{m.group(1)}-m{c.group(1)}{c.group(2) or ''}-{size.group(1) if size else 'x'}"
    if kind == "gpu":
        if re.search(r"notebook|laptop|sestav|po[cč][ií]ta[cč]|\bpc\b", t):
            return None
        m = re.search(r"\brtx\s*(\d{4})\s*(ti\s*super|ti|super)?", t)
        if m:
            return f"rtx{m.group(1)}{re.sub(r'\s+', '', m.group(2) or '')}"
        m = re.search(r"\brx\s*(\d{4})\s*(xtx|xt|gre)?", t)
        if m:
            return f"rx{m.group(1)}{m.group(2) or ''}"
        return None
    if kind == "ram":
        if re.search(r"sestav|po[cč][ií]ta[cč]|\bpc\b|notebook|z[aá]kladn[ií] deska|procesor", t):
            return None
        g = re.search(r"ddr\s*([45])", t)
        if not g or re.search(r"notebook|so-?dimm|sodimm", t):
            return None
        m = re.search(r"(\d)\s*x\s*(\d{1,2})\s*gb", t)
        if m:
            tot = int(m.group(1)) * int(m.group(2))
        else:
            m = re.search(r"\b(16|32|48|64|96|128)\s*gb", t)
            if not m:
                return None
            tot = int(m.group(1))
        return f"ddr{g.group(1)}-{tot}gb"
    if kind == "camera":
        kit = "kit" if re.search(r"objektiv|\bkit\b|\+\s*\d{2}", t) else "body"
        m = re.search(r"sony\s*(?:alpha\s*)?a\s*(7c?|7r|7s|9|1|6\d00)\s*(v|iv|iii|ii|4|3|2)?\b", t)
        if m:
            return f"sony-a{m.group(1)}{m.group(2) or ''}-{kit}"
        m = re.search(r"fuji(?:film)?\s*x-?\s*(t|s|e|h|pro)\s*(\d{1,2})", t)
        if m:
            return f"fuji-x{m.group(1)}{m.group(2)}-{kit}"
        m = re.search(r"canon\s*(?:eos\s*)?(r\d{0,2}|\d{1,2}d)\b", t)
        if m:
            return f"canon-{m.group(1)}-{kit}"
        m = re.search(r"nikon\s*(z\s*\d{1,2}|zf|zfc|d\d{3,4})\b", t)
        if m:
            return f"nikon-{m.group(1).replace(' ', '')}-{kit}"
        return None
    return None


# ---- comps ------------------------------------------------------------------
def add_comp(comps: dict, key: str, item: dict) -> None:
    lst = comps.setdefault(key, {})
    lst[str(item["id"])] = [item["price"], int(now().timestamp())]


def prune_comps(comps: dict) -> None:
    cutoff = int((now() - timedelta(days=COMPS_MAX_AGE_D)).timestamp())
    for key in list(comps):
        d = {k: v for k, v in comps[key].items() if v[1] >= cutoff}
        if len(d) > COMPS_MAX_PER_KEY:
            d = dict(sorted(d.items(), key=lambda kv: kv[1][1])[-COMPS_MAX_PER_KEY:])
        comps[key] = d
        if not d:
            del comps[key]


def comp_stats(comps: dict, key: str, exclude_id: int) -> tuple[int, int] | None:
    vals = [v[0] for k, v in comps.get(key, {}).items() if k != str(exclude_id)]
    if len(vals) < MIN_COMPS:
        return None
    med = statistics.median(vals)
    core = [v for v in vals if 0.5 * med <= v <= 1.8 * med]
    if len(core) < MIN_COMPS:
        return None
    return int(statistics.median(core)), len(core)


# ---- discord ----------------------------------------------------------------
def discord(payload: dict) -> None:
    if DRY or not WEBHOOK:
        print("[discord]", json.dumps(payload, ensure_ascii=False)[:600])
        return
    payload.setdefault("username", "Bazoš Sniper")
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
def detail(url: str) -> dict:
    """Bazos: deleted ad -> 301 redirect; live ad -> page with popisdetail."""
    r = fetch(url)
    time.sleep(1.0)
    if r is None:
        return {"ok": False}
    if r.status_code in (301, 302):
        return {"ok": True, "gone": True}
    m = re.search(r"<div class=popisdetail>(.*?)</div>", r.text, re.S)
    if not m:
        return {"ok": True, "gone": r.status_code == 404}
    desc = html.unescape(re.sub("<[^>]+>", " ", m.group(1)))
    return {"ok": True, "gone": False, "desc": re.sub(r"\s+", " ", desc).strip()}


# ---- core -------------------------------------------------------------------
def evaluate(item: dict, kind: str, comps: dict, state: dict, trades: dict) -> None:
    key = model_key(kind, item["title"], item["desc"])
    if not key or not item["price"]:
        return
    st = comp_stats(comps, key, item["id"])
    add_comp(comps, key, item)
    state["stats"]["new_seen"] = state["stats"].get("new_seen", 0) + 1
    if not st:
        return
    med, n = st
    ratio = item["price"] / med
    if ratio > MAX_RATIO:
        return
    if ratio < MIN_RATIO:
        state["stats"]["too_cheap"] = state["stats"].get("too_cheap", 0) + 1
        return
    exit_price = med * EXIT_FACTOR
    profit = exit_price * (1 - SELL_FEE) - item["price"] - SHIP_COST
    if profit < MIN_PROFIT:
        return
    sid = str(item["id"])
    if sid in trades:
        return
    d = detail(item["url"])
    if d.get("gone"):
        return
    desc = d.get("desc", "") or item["desc"]
    damage = DAMAGE.search(desc)
    pickup = bool(PICKUP_ONLY.search(desc))
    flags = []
    if damage:
        flags.append(f"⚠️ možná vada: „{damage.group(0)}“")
    if pickup:
        flags.append("📍 jen osobní odběr")
    elif SHIPS.search(desc):
        flags.append("📦 posílá zásilkou")
    trades[sid] = {
        "id": item["id"], "url": item["url"], "title": item["title"][:120],
        "key": key, "ask": item["price"], "median": med, "n": n,
        "profit": int(profit), "loc": item["loc"], "damage": bool(damage),
        "pickup_only": pickup, "alert_ts": int(now().timestamp()),
        "gone_ts": None, "checks": 0,
    }
    emb = {
        "title": item["title"][:200],
        "url": item["url"],
        "color": 0x2ecc71 if not damage else 0xe67e22,
        "description": (f"**{kc(item['price'])}** vs medián {kc(med)} "
                        f"(n={n}) → **−{int(round((1 - ratio) * 100))} %**\n"
                        f"Odhad zisku po poplatcích: **{kc(profit)}**\n"
                        f"Model: `{key}` · {item['loc']}\n" + " · ".join(flags)),
        "footer": {"text": "PAPÍROVÝ REŽIM – nic se nekupuje, jen se měří"},
        "timestamp": now().isoformat(),
    }
    if item.get("img"):
        emb["thumbnail"] = {"url": item["img"]}
    discord({"embeds": [emb]})
    state["stats"]["alerts"] = state["stats"].get("alerts", 0) + 1


def scan_category(sub: str, cat: str, kind: str, comps: dict, state: dict,
                  trades: dict, seeding: bool) -> None:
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
            if it["id"] > last and not seeding:
                evaluate(it, kind, comps, state, trades)
            else:
                k = model_key(kind, it["title"], it["desc"])
                if k and it["price"]:
                    add_comp(comps, k, it)
        nontop = [x["id"] for x in items if not x["top"]]
        # TOP block comes first; stop once a whole page of normal ads is old
        if not seeding and nontop and max(nontop) <= last:
            break
        off += 40
    cs["last_id"] = newest


def track_trades(trades: dict, budget: int = 25) -> None:
    t_now = now().timestamp()
    open_ = [t for t in trades.values()
             if t["gone_ts"] is None and t_now - t["alert_ts"] < TRACK_DAYS * 86400]
    open_.sort(key=lambda t: t.get("last_check", 0))
    for t in open_[:budget]:
        d = detail(t["url"])
        t["checks"] += 1
        t["last_check"] = int(t_now)
        if d.get("ok") and d.get("gone"):
            t["gone_ts"] = int(now().timestamp())


def summary(trades: dict, state: dict, comps: dict) -> None:
    t_now = now().timestamp()
    week = [t for t in trades.values() if t_now - t["alert_ts"] < 7 * 86400]
    day = [t for t in week if t_now - t["alert_ts"] < 86400]
    clean = [t for t in week if not t["damage"]]
    gone24 = {t["id"] for t in week if t["gone_ts"] and t["gone_ts"] - t["alert_ts"] < 86400}
    ships = [t for t in clean if not t["pickup_only"]]
    pnl_all = sum(t["profit"] for t in clean)
    pnl_ship = sum(t["profit"] for t in ships)
    best = sorted(clean, key=lambda t: -t["profit"])[:5]
    lines = [f"• [{t['title'][:60]}]({t['url']}) – {kc(t['ask'])}, zisk ~{kc(t['profit'])}"
             + (" ✅ zmizel do 24 h" if t["id"] in gone24 else "") for t in best]
    started = state.get("started_ts", t_now)
    days = int((t_now - started) // 86400) + 1
    emb = {
        "title": f"📊 Bazoš Sniper – denní report (den {days} papírového testu)",
        "color": 0x3498db,
        "description": (
            f"Alerty za 24 h: **{len(day)}** · za 7 dní: **{len(week)}**\n"
            f"Bez známek vady (7 d): **{len(clean)}**, z toho posílá zásilkou: **{len(ships)}**\n"
            f"Zmizelo do 24 h (zájem trhu): **{len(gone24)}/{len(week)}**\n"
            f"Virtuální zisk 7 d (bez vad): **{kc(pnl_all)}** · jen se zásilkou: **{kc(pnl_ship)}**\n"
            f"Nových inzerátů prověřeno celkem: {state['stats'].get('new_seen', 0)} · "
            f"modelů: {len(comps)} · cenových záznamů: {sum(len(v) for v in comps.values())}\n\n"
            + ("**Nejlepší příležitosti:**\n" + "\n".join(lines) if lines else "Zatím žádná příležitost.")
            + "\n\nKritérium GO: ≥8 čistých alertů/týden se ziskem ≥1 500 Kč."),
        "timestamp": now().isoformat(),
    }
    discord({"embeds": [emb]})


def one_pass(comps, state, trades) -> None:
    seeding = not state.get("seeded")
    for sub, cat, kind in CATEGORIES:
        scan_category(sub, cat, kind, comps, state, trades, seeding)
    if seeding:
        state["seeded"] = True
        state["started_ts"] = int(now().timestamp())
        discord({"embeds": [{
            "title": "🟢 Bazoš Sniper spuštěn (papírový režim)",
            "color": 0x2ecc71,
            "description": (f"Načteno {sum(len(v) for v in comps.values())} cenových záznamů "
                            f"pro {len(comps)} modelů v {len(CATEGORIES)} rubrikách "
                            "(iPhone, PS5/Switch/Steam Deck, MacBook, GPU, RAM, foťáky).\n"
                            "Běží na GitHub Actions, PC nemusí být zapnuté.\n"
                            "Každý alert = virtuální obchod. Denní report ve 20:00."),
        }]})
    else:
        track_trades(trades)


def main() -> int:
    DATA.mkdir(exist_ok=True)
    state = load(STATE_PATH, {})
    state.setdefault("cats", {})
    state.setdefault("stats", {})
    comps = load(COMPS_PATH, {})
    trades = load(TRADES_PATH, {})
    t_end = time.time() + LOOP_MINUTES * 60
    passes = 0
    while True:
        one_pass(comps, state, trades)
        passes += 1
        prune_comps(comps)
        prague = now() + timedelta(hours=1)
        today = prague.strftime("%Y-%m-%d")
        if prague.hour >= 20 and state.get("last_report") != today and state.get("seeded"):
            summary(trades, state, comps)
            state["last_report"] = today
        state["last_run"] = now().isoformat()
        save(STATE_PATH, state)
        save(COMPS_PATH, comps)
        save(TRADES_PATH, trades)
        if time.time() + POLL_SEC > t_end:
            break
        time.sleep(POLL_SEC)
    print(f"passes={passes} comps_keys={len(comps)} trades={len(trades)} stats={state['stats']}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
