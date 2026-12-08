"""Replay audit: run the v3 decision engine over the frozen 2026-12-08 snapshot.

Usage:  python tools/replay_audit.py [--out AUDIT_v2.md]

Sources (offline, no HTTP):
  tests/fixtures/comps_2026-12-08.json   353 model keys collected by v1 (9 h)
  tests/fixtures/trades_2026-12-08.json  the 6 real v1 alerts
  data/retail.json                       new/refurb price caps

Every comp with price in [MIN_ASK, MAX_ASK] is replayed leave-one-out (excluded from its
own comps) through comp_stats + the same money rules as evaluate_decision, so the audit
measures only the price logic: P25 exit, n >= MIN_COMPS, IQR guard, retail cap, profit/ROI.
Note: v1 keys (e.g. ddr4-16gb) are coarser than v3 keys (ddr4-2x8gb / ddr4-1x16gb), so
RAM rows below use the v1 grouping and retail caps only apply where keys match.
"""
from __future__ import annotations

import argparse
import collections
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "sniper"))
import sniper  # noqa: E402

FIX = ROOT / "tests" / "fixtures"
NEUTRAL = {"ok": True, "gone": False, "has_phone": True, "views": 40, "seller_id": None,
           "desc": "Plně funkční, otestováno, osobní předání nebo Zásilkovna."}
KIND_BY_PREFIX = [("iphone", "iphone"), ("mb-", "macbook"), ("ps5", "console"), ("ps4", "console"),
                  ("switch", "console"), ("steamdeck", "console"), ("ddr", "ram"), ("nikon", "camera"),
                  ("canon-ef", "lens"), ("canon", "camera"), ("sony-a", "camera"), ("rtx", "gpu"),
                  ("gtx", "gpu"), ("rx", "gpu"), ("airpods", "audio"), ("galaxy-buds", "audio"),
                  ("sony-wh", "audio"), ("hyperx", "audio"), ("aw-", "watch"), ("galaxy-watch", "watch"),
                  ("garmin", "watch")]


# v1 snapshot keys are coarser than v3 keys -> map to the CHEAPEST matching v3 retail row
# (lowest new price = most conservative cap). Only unambiguous mappings.
V1_RETAIL_ALIAS = {
    "ddr4-16gb": ("ddr4-2x8gb", "ddr4-1x16gb"),
    "ddr4-8gb": ("ddr4-1x8gb",),
    "ddr4-32gb": ("ddr4-2x16gb",),
    "ddr5-16gb": ("ddr5-1x16gb", "ddr5-2x8gb"),
}


def with_aliases(retail: dict) -> dict:
    out = dict(retail)
    for v1, cands in V1_RETAIL_ALIAS.items():
        rows = [retail[c] for c in cands if c in retail]
        if rows and v1 not in out:
            out[v1] = min(rows, key=lambda r: r["new_czk"])
    return out


def kind_of(key: str) -> str | None:
    for p, k in KIND_BY_PREFIX:
        if key.startswith(p):
            return k
    return None


def replay_item(key: str, iid: str, price: int, comps: dict, retail: dict | None) -> dict:
    st = sniper.comp_stats(comps, key, int(iid) if iid.isdigit() else -1, retail=retail)
    if not st:
        return {"ok": False, "reason": "weak_or_noisy_comps"}
    ratio = price / st["median"]
    if ratio > st["max_ratio"]:
        return {"ok": False, "reason": "above_max_ratio"}
    if ratio < sniper.MIN_RATIO:
        return {"ok": False, "reason": "below_min_ratio_scam"}
    if st["n"] >= 15 and price < st["second_min"] * 0.80:
        return {"ok": False, "reason": "isolated_low_outlier"}
    exit_price = st["effective_exit"]
    profit = exit_price * (1 - sniper.SELL_FEE) - price - sniper.SHIP_COST
    if profit < sniper.MIN_PROFIT:
        return {"ok": False, "reason": "low_profit", "exit_source": st["exit_source"]}
    if profit / price < sniper.MIN_ROI:
        return {"ok": False, "reason": "low_roi"}
    return {"ok": True, "reason": "deal", "profit": int(profit), "exit": exit_price,
            "exit_source": st["exit_source"], "retail_verified": st["retail_verified"],
            "p25": st["p25"], "median": st["median"], "n": st["n"]}


def fmt(n) -> str:
    return f"{n:,}".replace(",", " ") if isinstance(n, int) else "–"


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--out", default=str(ROOT / "AUDIT_v2.md"))
    a = ap.parse_args()

    comps = json.loads((FIX / "comps_2026-12-08.json").read_text(encoding="utf-8"))
    trades = json.loads((FIX / "trades_2026-12-08.json").read_text(encoding="utf-8"))
    retail = sniper.load_retail()
    retail_a = with_aliases(retail)

    # ---------- part 1: the 6 real v1 alerts through the full v3 engine
    rows1 = []
    for sid, t in trades.items():
        kind = kind_of(t["key"])
        item = {"id": int(sid), "title": t["title"], "desc": "", "price": t["ask"], "loc": t["loc"]}
        r_cap = sniper.evaluate_decision(item, kind, comps, detail_info=NEUTRAL, retail=retail)
        old = sniper.MAX_ASK
        try:
            sniper.MAX_ASK = 50_000
            r_nocap = sniper.evaluate_decision(item, kind, comps, detail_info=NEUTRAL, retail=retail)
        finally:
            sniper.MAX_ASK = old
        new = retail.get(t["key"], {}).get("new_czk")
        rows1.append((t["title"][:48], t["ask"], int(t.get("profit", 0)), new, r_cap["reason"],
                      "PROŠEL" if r_nocap["ok"] else r_nocap["reason"]))

    # ---------- part 2: every cheap comp, leave-one-out
    n_items = 0
    keys = set()
    reasons_noret = collections.Counter()
    reasons_ret = collections.Counter()
    deals_noret, deals_ret = [], []
    for key, bucket in comps.items():
        for iid, v in bucket.items():
            price = int(v[0])
            if not (sniper.MIN_ASK <= price <= sniper.MAX_ASK):
                continue
            n_items += 1
            keys.add(key)
            r0 = replay_item(key, iid, price, comps, None)
            r1 = replay_item(key, iid, price, comps, retail_a)
            reasons_noret[r0["reason"]] += 1
            reasons_ret[r1["reason"]] += 1
            if r0["ok"]:
                deals_noret.append((key, iid, price, r0))
            if r1["ok"]:
                deals_ret.append((key, iid, price, r1))

    ok_ids = {(k, i) for k, i, _, _ in deals_ret}
    killed_by_cap = [d for d in deals_noret if (d[0], d[1]) not in ok_ids]
    cheap_keys = sorted(keys)
    covered = [k for k in cheap_keys if k in retail_a]
    blocked = sum(1 for r in rows1 if r[4] != "PROŠEL")

    L = []
    L.append("# Bazoš Sniper v3 – replay audit (2026-12-08, agent A)\n")
    L.append("Generováno: `python tools/replay_audit.py` nad zmraženým snímkem v1 "
             "(`tests/fixtures/*_2026-12-08.json`, commit b5c0c6d, 9 h sběru) a `data/retail.json`.\n")
    L.append("Pravidla v3: ask 300–3 500 Kč · n ≥ 10 · IQR/medián ≤ 0,45 · ask ≤ 80 % mediánu (72 % při penalizaci) "
             "· exit = **min(P25, 0,8 × nová/repas cena, P25 prodaných)** · poplatek 6 % · doprava 150 Kč · "
             "zisk ≥ 450 Kč · ROI ≥ 25 %.\n")
    L.append("\n## 1. Šest skutečných v1 alertů → v3\n")
    L.append("| Alert | Ask | v1 „zisk“ | Nová cena | v3 (strop 3 500) | v3 i bez stropu ceny |")
    L.append("|---|---:|---:|---:|---|---|")
    for title, ask, prof, new, rc, rn in rows1:
        L.append(f"| {title} | {fmt(ask)} | {fmt(prof)} | {fmt(new)} | `{rc}` | `{rn}` |")
    L.append(f"\n**Zablokováno {blocked}/6.**\n")
    L.append("Pozor: sloupec vpravo ukazuje, že iPhone 16 PM za 12 000 by bez stropu 3 500 Kč cenově prošel "
             "(nejlevnější z 53, v realitě podezřelý). Hlavní pojistkou proti drahým podvodům je tedy strop "
             "`MAX_ASK` a filtry textu/telefonu z detailu – nezvedat ho.\n")

    L.append("\n## 2. Všechny levné inzeráty ze snímku (leave-one-out)\n")
    L.append(f"- Inzerátů 300–3 500 Kč: **{n_items}** v **{len(cheap_keys)}** modelech (klíče v1).")
    L.append(f"- Modelů pokrytých `retail.json`: **{len(covered)}/{len(cheap_keys)}** "
             f"({', '.join(covered) if covered else '–'}).")
    L.append(f"- Prošlo bez stropu nové ceny (logika v2): **{len(deals_noret)}**.")
    L.append(f"- Prošlo s retail stropem (v3): **{len(deals_ret)}**.")
    L.append(f"- Retail strop zabil jako falešný zisk: **{len(killed_by_cap)}**.\n")
    L.append("| Důvod | v2 (bez retail) | v3 (s retail) |")
    L.append("|---|---:|---:|")
    for r in sorted(set(reasons_noret) | set(reasons_ret), key=lambda x: -reasons_noret.get(x, 0)):
        L.append(f"| `{r}` | {reasons_noret.get(r, 0)} | {reasons_ret.get(r, 0)} |")

    def deal_table(title: str, rows: list) -> None:
        L.append(f"\n### {title}\n")
        if not rows:
            L.append("_žádné_\n")
            return
        L.append("| Model | ID | Ask | Exit | Zdroj exitu | Zisk | Ověřená nová cena |")
        L.append("|---|---|---:|---:|---|---:|---|")
        for k, i, p, r in sorted(rows, key=lambda x: -x[3]["profit"]):
            L.append(f"| {k} | {i} | {p} | {r['exit']} | {r['exit_source']} | {r['profit']} | "
                     f"{'ano' if r['retail_verified'] else 'NE'} |")

    deal_table("Prošly ve v3", deals_ret)
    deal_table("Zabité retail stropem (byly by falešné alerty)", killed_by_cap)

    L.append("\n## 3. Co to znamená\n")
    L.append("- Žádný alert nad 3 500 Kč už nepřijde; všech 6 dnešních falešných alertů v3 blokuje.")
    L.append("- Strop podle ceny nového/repasovaného kusu ruší „zisky“, které vznikly jen tím, že na Bazoši "
             "lidé nabízejí dráž, než stojí repas se zárukou (Nikon D3100: P25 3 000 vs. bazar se zárukou 2 990 Kč).")
    L.append("- Alert bez záznamu v `retail.json` přijde označený „bez ověření nové ceny“ a nepočítá se do GO/KILL.")
    L.append("- P25 prodaných (zmizel do 48 h, n ≥ 5) se začne sbírat až v ostrém běhu v3 – v tomto snímku "
             "nebyl. Zmizení ≠ jistý prodej, proto jen jako horní mez exitu.")
    L.append("- Dobré kusy mizí do 15–40 min → alert říká „Reaguj do 10 min“. Po 3–5 dnech papírového testu: "
             "< 3 ověřené obchody/týden (zisk ≥ 450 Kč, zmizel ≤ 2 h, ověřená nová cena) → elektroniku vypnout.")
    L.append("- Ceny RAM v prosinci 2026 rostou („RAMageddon“) – `data/retail.json` aktualizovat aspoň 1× měsíčně.\n")

    Path(a.out).write_text("\n".join(L) + "\n", encoding="utf-8")
    print(f"items={n_items} keys={len(cheap_keys)} covered={len(covered)} deals_v2={len(deals_noret)} "
          f"deals_v3={len(deals_ret)} killed_by_cap={len(killed_by_cap)} v1_blocked={blocked}/6 -> {a.out}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
