"""v3 regression tests: retail cap, resellers/duplicates, SOLD filter, RAM keys,
sold-price proxy, stale-alert penalties, alert text, KILL criterion.

Written by agent A against the v3 contract of sniper/sniper.py (agent B).
Every test is offline (no HTTP): detail pages are synthetic HTML or fake fetchers.
"""
from __future__ import annotations

import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
FIX = ROOT / "tests" / "fixtures"
sys.path.insert(0, str(ROOT / "sniper"))

import sniper  # noqa: E402

NOW = 1_800_000_000
GOOD_DETAIL = {
    "ok": True, "gone": False, "has_phone": True, "views": 40, "seller_id": "111",
    "desc": "Plně funkční, otestováno, osobní předání Praha nebo pošlu Zásilkovnou.",
}


def _comps(key: str, prices: list[int], ts: int = NOW) -> dict:
    return {key: {str(1000 + i): [p, ts] for i, p in enumerate(prices)}}


def DDR4_COMPS() -> dict:
    """12 clean 2x8 GB DDR4 comps: median 2 500, P25 ~2 312 (shape of the real 2026-12-08 market)."""
    return _comps("ddr4-2x8gb", [2250, 2300, 2300, 2350, 2400, 2450, 2550, 2600, 2650, 2700, 2750, 2800])


def _fixture(name: str) -> dict:
    return json.loads((FIX / name).read_text(encoding="utf-8"))


# ---------------------------------------------------------------- retail.json
def test_retail_json_is_valid_and_keys_are_real_model_keys():
    raw = json.loads((ROOT / "data" / "retail.json").read_text(encoding="utf-8"))
    assert "_meta" in raw
    retail = sniper.load_retail()
    assert "_meta" not in retail
    assert len(retail) == len([k for k in raw if not k.startswith("_")])
    for k, v in retail.items():
        assert isinstance(v["new_czk"], int) and v["new_czk"] > 0, k
        assert v["type"] in ("new", "refurb"), k
        assert v["src"].startswith("https://"), k
        assert v["date"] == "2026-12-08", k
    # every low-ticket key must be producible by model_key (no typos -> silent "unverified")
    samples = {
        "ddr4-1x8gb": ("ram", "DDR4 8GB 3200"),
        "ddr4-2x8gb": ("ram", "Kingston Fury 16GB (2x8GB) DDR4 3200"),
        "ddr4-1x16gb": ("ram", "DDR4 16GB 3200 Kingston"),
        "ddr4-2x16gb": ("ram", "DDR4 32GB 2x16GB"),
        "ddr4-sodimm-1x16gb": ("ram", "Samsung 16GB DDR4 SO-DIMM"),
        "ddr5-1x16gb": ("ram", "Kingston Fury 16GB DDR5 5600"),
        "ddr5-2x8gb": ("ram", "16 GB (2× 8 GB) DDR5 5600"),
        "ddr5-sodimm-1x16gb": ("ram", "DDR5 16GB SODIMM 5600"),
        "switch-lite": ("console", "Nintendo Switch Lite"),
        "switch-oled": ("console", "Nintendo Switch OLED"),
        "canon-ef-50-18-stm": ("lens", "Canon EF 50mm f/1.8 STM"),
        "airpods-4": ("audio", "AirPods 4"),
        "airpods-4-anc": ("audio", "AirPods 4 ANC"),
        "airpods-pro-2": ("audio", "Apple AirPods Pro 2. generace"),
        "sony-wh1000xm4": ("audio", "Sony WH-1000XM4"),
        "galaxy-buds-3": ("audio", "Samsung Galaxy Buds 3"),
        "galaxy-buds-3-pro": ("audio", "Galaxy Buds 3 Pro"),
        "rtx3050": ("gpu", "RTX 3050 8GB"),
        "iphone-se-2022-64gb": ("iphone", "iPhone SE 2022 64GB"),
        "iphone-11-64gb": ("iphone", "iPhone 11 64GB"),
        "iphone-12-64gb": ("iphone", "iPhone 12 64GB"),
        "iphone-13-128gb": ("iphone", "iPhone 13 128GB"),
        "nikon-d3100-body": ("camera", "Nikon D3100"),
        "ps5-pro-disc": ("console", "PS5 Pro 2TB"),
        "iphone-16-promax-256gb": ("iphone", "iPhone 16 Pro Max 256GB"),
        "iphone-17-promax-256gb": ("iphone", "Apple iPhone 17 Pro Max 256GB"),
    }
    assert set(samples) == set(retail), set(retail) ^ set(samples)
    for key, (kind, title) in samples.items():
        assert sniper.model_key(kind, title) == key, (title, sniper.model_key(kind, title))


def test_load_retail_ignores_meta_and_bad_rows(tmp_path):
    p = tmp_path / "r.json"
    p.write_text(json.dumps({
        "_meta": {"new_czk": 1}, "a": {"new_czk": 1000.4}, "b": {"new_czk": 0},
        "c": "x", "d": {"new_czk": 2000, "type": "refurb"},
    }), encoding="utf-8")
    r = sniper.load_retail(p)
    assert set(r) == {"a", "d"}
    assert r["a"]["new_czk"] == 1000 and r["a"]["type"] == "new"
    assert r["d"]["type"] == "refurb"
    assert sniper.load_retail(tmp_path / "missing.json") == {}


# ------------------------------------------------------------- retail cap
def test_retail_cap_kills_fake_profit_nikon_d3100():
    """Replay of the real 2026-12-08 Nikon D3100 'deal' (2 100 Kc): P25 3 000 looked
    like +570 Kc, but a body with warranty sells new-ish at 2 990 -> cap 2 392 -> loss."""
    comps = _fixture("comps_2026-12-08.json")
    item = {"id": 1, "title": "Nikon D3100", "desc": "", "price": 2100, "loc": "Brno"}
    no_cap = sniper.evaluate_decision(item, "camera", comps)
    assert no_cap["ok"] and no_cap["retail_verified"] is False and no_cap["exit_source"] == "p25"
    capped = sniper.evaluate_decision(item, "camera", comps, retail=sniper.load_retail())
    assert not capped["ok"] and capped["reason"] == "low_profit"
    assert capped["exit_source"] == "retail_cap" and capped["exit_price"] == 2392


def test_retail_cap_math_and_source():
    comps = _comps("x-key", [3000, 3100, 3200, 3300, 3400, 3500, 3600, 3700, 3800, 3900, 4000, 4100])
    st = sniper.comp_stats(comps, "x-key", -1, retail={"x-key": {"new_czk": 3500, "type": "new"}}, now_ts=NOW)
    assert st["retail_cap"] == 2800 and st["retail_verified"] is True
    assert st["effective_exit"] == 2800 and st["exit_source"] == "retail_cap"
    # cap above P25 -> P25 stays the exit
    st2 = sniper.comp_stats(comps, "x-key", -1, retail={"x-key": {"new_czk": 9000}}, now_ts=NOW)
    assert st2["effective_exit"] == st2["p25"] and st2["exit_source"] == "p25"
    st3 = sniper.comp_stats(comps, "x-key", -1, now_ts=NOW)
    assert st3["retail_verified"] is False and st3["retail_cap"] is None


def test_good_low_cap_deal_still_passes_with_retail_cap():
    """The real winners of 2026-12-08 were DDR4 2x8 kits at 1 200-1 250 Kc (gone in 15-40 min).
    v3 must not kill them: new kit 2 790 -> cap 2 232 still leaves >= 450 Kc."""
    comps = DDR4_COMPS()
    retail = {"ddr4-2x8gb": {"new_czk": 2790, "type": "new"}}
    item = {"id": 7, "title": "Kingston Fury 16GB (2x8GB) DDR4 3200", "desc": "", "price": 1300,
            "loc": "Praha 9", "url": "https://pc.bazos.cz/inzerat/7/x.php"}
    r = sniper.evaluate_decision(item, "ram", comps, detail_info=GOOD_DETAIL, retail=retail, now_ts=NOW)
    assert r["ok"], r
    assert r["exit_source"] == "retail_cap" and r["exit_price"] == 2232
    assert r["retail_verified"] is True and r["profit"] >= sniper.MIN_PROFIT
    assert r["hourly_czk"] > 0 and r["est_hours"] in (sniper.EST_HOURS_PRAGUE, sniper.EST_HOURS_SHIP)


# ------------------------------------------- resellers / SOLD / duplicates
def test_reseller_and_sold_detection_real_texts():
    # live ad 227328529 (2026-12-08): "Výprodej skladových zásob! Nabízím zcela nové..."
    assert sniper.is_reseller("Kingston 8GB DDR4 SO-DIMM", "Výprodej skladových zásob! Nabízím zcela nové")
    assert sniper.is_reseller("DDR4 16GB 2x8GB", "skladem 50 ks, faktura s DPH")
    assert sniper.is_reseller("RAM", "Mám více kusů, IČO 12345678")
    assert sniper.is_sold_or_reserved("Monitor Dell 24 - PRODÁNO")
    assert sniper.is_sold_or_reserved("iPhone 12 64GB", "REZERVOVÁNO do pátku")
    assert sniper.is_reseller_or_sold("PS5", "zadáno")
    assert not sniper.is_reseller_or_sold("Kingston Fury 2x8GB DDR4", "Prodám, vyndáno z PC, funkční.")


def test_resellers_sold_scam_never_enter_comps():
    comps: dict = {}
    base = {"price": 2400, "title": "Kingston Fury 2x8GB DDR4", "url": "u"}
    assert not sniper.add_comp(comps, "ddr4-2x8gb", {**base, "id": 1, "desc": "skladem 50 ks"})
    assert not sniper.add_comp(comps, "ddr4-2x8gb", {**base, "id": 2, "title": "Kingston Fury 2x8GB DDR4 PRODÁNO", "desc": ""})
    assert not sniper.add_comp(comps, "ddr4-2x8gb", {**base, "id": 3, "desc": "Prodám z pozůstalosti, pište pouze na email"})
    assert sniper.add_comp(comps, "ddr4-2x8gb", {**base, "id": 4, "desc": "funkční"})
    assert list(comps["ddr4-2x8gb"]) == ["4"]


def test_duplicate_postings_are_deduplicated():
    comps: dict = {}
    it = {"price": 2400, "title": "Kingston Fury 2x8GB DDR4 3200", "desc": "", "url": "u"}
    assert sniper.add_comp(comps, "ddr4-2x8gb", {**it, "id": 1})
    # same ad re-posted (same title, price within 50 Kc)
    assert not sniper.add_comp(comps, "ddr4-2x8gb", {**it, "id": 2, "price": 2430})
    # same seller, different title
    assert sniper.add_comp(comps, "ddr4-2x8gb", {**it, "id": 3, "title": "Corsair 2x8 DDR4", "seller_id": "77"})
    assert not sniper.add_comp(comps, "ddr4-2x8gb", {**it, "id": 4, "title": "G.Skill 2x8 DDR4", "seller_id": "77"})
    # re-seeing the same id keeps its first_seen timestamp (needed for the 48 h sold TTL)
    first = comps["ddr4-2x8gb"]["1"][1]
    assert sniper.add_comp(comps, "ddr4-2x8gb", {**it, "id": 1})
    assert comps["ddr4-2x8gb"]["1"][1] == first
    assert set(comps["ddr4-2x8gb"]) == {"1", "3"}


def test_reseller_blocked_in_decision_and_after_detail():
    comps = DDR4_COMPS()
    item = {"id": 9, "title": "Kingston Fury 2x8GB DDR4", "desc": "skladem více kusů", "price": 1300, "loc": "Praha"}
    assert sniper.evaluate_decision(item, "ram", comps)["reason"] == "reseller_or_sold_blocked"
    item2 = {**item, "desc": ""}
    det = {**GOOD_DETAIL, "desc": "Výprodej skladových zásob, faktura s DPH."}
    assert sniper.evaluate_decision(item2, "ram", comps, detail_info=det)["reason"] == "reseller_or_sold_blocked"


def test_free_praha_rejects_sold_items():
    it = {"price_raw": "Zdarma", "loc": "Praha 4", "title": "Monitor Dell 24 PRODÁNO", "desc": "daruji monitor"}
    assert not sniper.is_good_free_item(it)


# -------------------------------------------------------------- RAM keys
def test_ram_keys_split_dimm_sodimm_and_kits():
    mk = sniper.model_key
    assert mk("ram", "16 GB (2× 8 GB) DDR5 5600") == "ddr5-2x8gb"      # unicode ×, live bug
    assert mk("ram", "Kingston Fury 16GB (2x8GB) DDR4 3200") == "ddr4-2x8gb"
    assert mk("ram", "DDR4 16GB 3200 Kingston") == "ddr4-1x16gb"
    assert mk("ram", "Samsung 16GB DDR4 SO-DIMM") == "ddr4-sodimm-1x16gb"
    assert mk("ram", "Kingston 8GB DDR4 3200MHz SO-DIMM pro notebook") == "ddr4-sodimm-1x8gb"
    assert mk("ram", "DDR5 16GB SODIMM 5600") == "ddr5-sodimm-1x16gb"
    assert mk("ram", "Notebook Lenovo 16GB DDR4") is None             # whole machine
    assert mk("ram", "HP 32GB DDR4 ECC RDIMM serverová") is None
    assert mk("ram", "DDR4 16GB 2x8GB") != mk("ram", "DDR4 16GB SO-DIMM 2x8GB")


# ------------------------------------------------------- sold-price proxy
def test_compute_sold_stats_ttl_and_min_samples():
    recs = [{"key": "k", "id": i, "price": p, "first_ts": NOW, "gone_ts": NOW + 3600 * (i + 1)}
            for i, p in enumerate([2000, 2100, 2200, 2300, 2400])]
    st = sniper.compute_sold_stats(recs)
    assert st["k"]["n"] == 5 and st["k"]["median"] == 2200 and 2000 <= st["k"]["p25"] <= 2200
    assert sniper.compute_sold_stats(recs[:4]) == {}                    # n < 5
    old = [{**r, "gone_ts": r["first_ts"] + 49 * 3600} for r in recs]   # gone after 48 h != sold proxy
    assert sniper.compute_sold_stats(old) == {}
    bad = [{**r, "gone_ts": r["first_ts"] - 10} for r in recs]
    assert sniper.compute_sold_stats(bad) == {}


def test_sold_p25_is_only_an_upper_bound():
    comps = _comps("x-key", [3000, 3100, 3200, 3300, 3400, 3500, 3600, 3700, 3800, 3900, 4000, 4100])
    low = sniper.comp_stats(comps, "x-key", -1, sold_stats={"x-key": {"n": 6, "p25": 2500, "median": 2700}}, now_ts=NOW)
    assert low["effective_exit"] == 2500 and low["exit_source"] == "sold_p25" and low["sold_n"] == 6
    high = sniper.comp_stats(comps, "x-key", -1, sold_stats={"x-key": {"n": 6, "p25": 9000, "median": 9000}}, now_ts=NOW)
    assert high["effective_exit"] == high["p25"] and high["exit_source"] == "p25"   # never raises the exit
    both = sniper.comp_stats(comps, "x-key", -1, retail={"x-key": {"new_czk": 3000}},
                             sold_stats={"x-key": {"n": 6, "p25": 2600, "median": 2700}}, now_ts=NOW)
    assert both["effective_exit"] == min(both["p25"], 2400, 2600) == 2400


def test_sample_sold_comps_with_fake_fetcher_respects_budget():
    comps = {"k": {str(i): [2000 + 100 * i, NOW - 3600, f"https://x/{i}", "sig"] for i in range(20)}}
    comps["k"]["old"] = [1500, NOW - 72 * 3600, "https://x/old", "sig"]   # > 48 h: not probed
    calls: list[str] = []

    def fake(url: str) -> dict:
        calls.append(url)
        return {"ok": True, "gone": url.rsplit("/", 1)[1] in {"0", "1", "2", "3", "4", "5"}}

    state: dict = {}
    res = sniper.sample_sold_comps(comps, state, budget=15, fetcher=fake, now_ts=NOW)
    assert res["checked"] == 15 == len(calls)
    assert "https://x/old" not in calls
    assert res["gone"] == res["recorded"] == len(state["sold"])
    for r in state["sold"]:
        assert {"key", "id", "price", "first_ts", "gone_ts"} <= set(r)
        assert str(r["id"]) not in comps["k"]                      # removed from live comps
    # second pass checks the remaining (never-checked first) and reaches >= 5 sold -> stats
    sniper.sample_sold_comps(comps, state, budget=15, fetcher=fake, now_ts=NOW + 120)
    assert len(state["sold"]) == 6
    assert state["sold_stats"]["k"]["n"] == 6


# ---------------------------------------------------- stale-alert penalty
def test_stale_alert_penalizes_key_for_7_days_and_tightens_ratio():
    trades = {
        "1": {"v": 3, "id": 1, "key": "k", "alert_ts": NOW - 4 * 3600, "gone_ts": None, "profit": 600},
        "2": {"v": 3, "id": 2, "key": "fast", "alert_ts": NOW - 4 * 3600, "gone_ts": NOW - 4 * 3600 + 900},
        "3": {"v": 3, "id": 3, "key": "young", "alert_ts": NOW - 3600, "gone_ts": None},
    }
    state: dict = {"penalties": {"expired": {"until_ts": NOW - 1, "max_ratio": 0.72}}}
    pen = sniper.update_key_penalties(trades, state, now_ts=NOW)
    assert set(pen) == {"k"}
    assert pen["k"]["max_ratio"] == 0.72 and pen["k"]["reason_id"] == 1
    assert pen["k"]["until_ts"] == NOW - 4 * 3600 + 3 * 3600 + 7 * 86400
    assert state["penalties"] is pen

    comps = DDR4_COMPS()
    st = sniper.comp_stats(comps, "ddr4-2x8gb", -1, now_ts=NOW)
    ask = int(st["median"] * 0.76)                       # ok normally (<= 0.80) ...
    item = {"id": 5, "title": "Kingston Fury 2x8GB DDR4", "desc": "", "price": ask, "loc": "Praha"}
    pens = {"ddr4-2x8gb": {"until_ts": NOW + 3600, "max_ratio": 0.72}}
    r = sniper.evaluate_decision(item, "ram", comps, penalties=pens, now_ts=NOW)
    assert not r["ok"] and r["reason"] == "penalized_above_max_ratio"   # ... blocked while penalized
    r2 = sniper.evaluate_decision(item, "ram", comps, penalties={"ddr4-2x8gb": {"until_ts": NOW - 1}}, now_ts=NOW)
    assert r2["reason"] != "penalized_above_max_ratio"


# ------------------------------------------------------ detail parsing
def test_parse_detail_html_views_seller_phone_and_gone():
    html_live = (
        "<div class=popisdetail>Prodám RAM, funkční.</div>"
        "<td>Viděl0</td><tr><td>Vidělo:</td><td colspan=2><br>1 006 lidí</td></tr>"
        "<span>zobraz číslo</span>"
        "<a onclick=\"odeslatakci('rating','22807057','23419188','MyvalProdava');return false;\">x</a>"
    )
    d = sniper.parse_detail_html(html_live, 200)
    assert d["ok"] and not d["gone"] and d["has_phone"] is True
    assert d["views"] == 1006 and d["seller_id"] == "22807057"
    assert "Prodám RAM" in d["desc"]
    assert sniper.parse_detail_html("<html>nic</html>", 404) == {"ok": True, "gone": True}


def test_very_high_views_on_cheap_item_is_blocked():
    comps = DDR4_COMPS()
    item = {"id": 8, "title": "Kingston Fury 2x8GB DDR4", "desc": "", "price": 1300, "loc": "Praha"}
    det = {**GOOD_DETAIL, "views": sniper.HIGH_VIEWS_THRESHOLD * 3}
    r = sniper.evaluate_decision(item, "ram", comps, detail_info=det)
    assert not r["ok"] and r["reason"] == "scam_score_blocked"


# ------------------------------------------------------------ alert text
def test_alert_embed_has_timing_hourly_checklist_and_unverified_flag():
    comps = DDR4_COMPS()
    item = {"id": 7, "title": "Kingston Fury 16GB (2x8GB) DDR4 3200", "desc": "", "price": 1300,
            "loc": "Praha 9", "url": "https://pc.bazos.cz/inzerat/7/x.php"}
    ver = sniper.evaluate_decision(item, "ram", comps, detail_info=GOOD_DETAIL,
                                   retail={"ddr4-2x8gb": {"new_czk": 2790, "type": "new"}})
    unv = sniper.evaluate_decision(item, "ram", comps, detail_info=GOOD_DETAIL)
    assert ver["ok"] and unv["ok"]
    e1 = sniper.build_alert_embed(item, ver)["description"]
    e2 = sniper.build_alert_embed(item, unv)["description"]
    for e in (e1, e2):
        assert "Reaguj do 10 min" in e
        assert "/h" in e and "Checklist" in e and "záloha" in e
    assert "bez ověření nové ceny" in e2 and "bez ověření nové ceny" not in e1
    assert "80 %" in e1


def test_kill_criterion_ignores_unverified_alerts():
    t_now = sniper.now().timestamp()
    state = {"started_ts": t_now - 3 * 86400, "v2_started_ts": t_now - 3 * 86400, "stats": {}}

    def mk(i, verified):
        return {"v": 3, "id": i, "url": "u", "title": f"d{i}", "ask": 1200, "profit": 600,
                "alert_ts": t_now - 10800, "gone_ts": t_now - 10800 + 900, "retail_verified": verified}

    unverified = {str(i): mk(i, False) for i in range(3)}
    emb = sniper.build_summary_embed(unverified, {}, state, {})
    assert "KILL SIGNÁL" in emb["description"], emb["description"]
    verified = {str(i): mk(i, True) for i in range(3)}
    emb_ok = sniper.build_summary_embed(verified, {}, state, {})
    assert "KILL SIGNÁL" not in emb_ok["description"], emb_ok["description"]


# ------------------------------------------ the 6 real false alerts (v1)
def test_all_6_real_false_alerts_of_2026_12_08_are_blocked_in_v3():
    trades = _fixture("trades_2026-12-08.json")
    comps = _fixture("comps_2026-12-08.json")
    retail = sniper.load_retail()
    kinds = {"iphone": "iphone", "mb": "macbook", "ps5": "console", "nikon": "camera"}
    assert len(trades) == 6
    for sid, t in trades.items():
        kind = next(v for k, v in kinds.items() if t["key"].startswith(k))
        item = {"id": int(sid), "title": t["title"], "desc": "", "price": t["ask"], "loc": t["loc"]}
        r = sniper.evaluate_decision(item, kind, comps, detail_info=GOOD_DETAIL, retail=retail)
        assert not r["ok"], (t["title"], r)
        assert r["reason"] == "over_max_ask", (t["title"], r)   # 9-20k Kc: user has no capital for that


def test_workflow_never_stages_retail_json():
    wf = (ROOT / ".github" / "workflows" / "sniper.yml").read_text(encoding="utf-8")
    assert "git add data/*.json" not in wf
    assert "data/retail.json" not in wf.split("Save state", 1)[1].split("Chain next run", 1)[0].replace(
        "never overwrite data/retail.json", "")


def test_damage_filter_ignores_negations_but_blocks_real_defects():
    clean_phrases = [
        "iPhone 13 128GB bez poškození",
        "Bez jakéhokoliv dalšího poškození, top stav",
        "Telefon je odhlášený z iCloudu a připraven",
        "iCloud odhlášený, bez blokace",
        "V bezvadném stavu, nošen v pouzdře",
        "Bez škrábanců a závad, bez funkčních vad",
        "Bez oděrek či jiného poškození",
        "Bez vlásečnic a jakéhokoliv dalšího poškození",
        "Bez výrazných kosmetických vad či poškození",
    ]
    for txt in clean_phrases:
        assert not sniper.has_damage(txt), txt

    # Healthy item with negated damage passes add_comp and detail evaluation
    comps = DDR4_COMPS()
    assert sniper.add_comp(comps, "ddr4-2x8gb", {
        "id": 9001, "price": 2400, "title": "Kingston 2x8GB DDR4 v bezvadném stavu",
        "desc": "Bez poškození a bez závad.",
    })
    det = dict(GOOD_DETAIL, desc="Odhlášený z iCloudu, bez blokace, bez jakéhokoliv dalšího poškození.")
    r = sniper.evaluate_decision(
        {"id": 9002, "title": "Kingston Fury 2x8GB DDR4", "desc": "", "price": 1300, "loc": "Praha 4"},
        "ram", comps, detail_info=det, retail=sniper.load_retail(),
    )
    assert r["ok"], r

    # Real defects remain blocked (including mixed clean + defect sentence)
    for bad in [
        "lehce prasklý displej",
        "balík nefunkčních pamětí",
        "zablokovaný na iCloud",
        "bez škrábanců, ale prasklý displej",
    ]:
        assert sniper.has_damage(bad), bad
    det_bad = dict(GOOD_DETAIL, desc="Bez škrábanců, ale lehce prasklý displej.")
    r_bad = sniper.evaluate_decision(
        {"id": 9003, "title": "Kingston Fury 2x8GB DDR4", "desc": "", "price": 1300, "loc": "Praha 4"},
        "ram", comps, detail_info=det_bad, retail=sniper.load_retail(),
    )
    assert not r_bad["ok"] and r_bad["reason"] == "damage_blocked", r_bad


def test_mixed_ram_bundles_return_none():
    for title in [
        "16GB + 16GB + 8GB DDR4 RAM 3200MHz",
        "2x 16GB + 2x8GB DDR4",
        "DDR4 16GB, 8GB paměti",
        "DDR4 16GB a 8GB",
        "Kingston DDR4 8GB 16GB mix",
    ]:
        assert sniper.model_key("ram", title) is None, title
    # Single clean kits still work
    assert sniper.model_key("ram", "Kingston Fury 16 GB (2× 8 GB) DDR5-6000") == "ddr5-2x8gb"
    assert sniper.model_key("ram", "Kingston Fury 2x8GB DDR4 3200MHz") == "ddr4-2x8gb"
    assert sniper.model_key("ram", "Kingston Fury 16GB DDR4 3200MHz") == "ddr4-1x16gb"
