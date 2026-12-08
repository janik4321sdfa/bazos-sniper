"""Unit and historical replay tests for Bazos Sniper v2."""
from __future__ import annotations

import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
FIX = ROOT / "tests" / "fixtures"  # frozen v1 snapshot (commit b5c0c6d); runtime data/ is wiped by v3 migration
sys.path.insert(0, str(ROOT / "sniper"))

import sniper  # noqa: E402


def test_model_key_strictness():
    # MacBook requires RAM + SSD
    assert sniper.model_key("macbook", "MacBook Air 13 M1 2020 8/256GB") == "mb-air-m1-13-8g-256gb"
    assert sniper.model_key("macbook", "MacBook Air 13 M1 16GB/512GB") == "mb-air-m1-13-16g-512gb"
    assert sniper.model_key("macbook", "MacBook Air M1 pěkný stav") is None

    # GPU VRAM separation for multi-VRAM cards
    assert sniper.model_key("gpu", "MSI RTX 3060 12GB Gaming X") == "rtx3060-12gb"
    assert sniper.model_key("gpu", "ASUS RTX 3060 8GB Dual") == "rtx3060-8gb"
    assert sniper.model_key("gpu", "RTX 3060 grafická karta") is None
    assert sniper.model_key("gpu", "RTX 3070 Ventus") == "rtx3070"

    # RAM distinguishes 2x8 vs 1x16 and excludes laptop/server/ECC
    assert sniper.model_key("ram", "Kingston Fury 2x8GB DDR4 3200MHz") == "ddr4-2x8gb"
    assert sniper.model_key("ram", "Kingston Fury 16GB DDR4 3200MHz") == "ddr4-1x16gb"
    assert sniper.model_key("ram", "Corsair 16GB DDR4 kit 2 moduly") is None
    assert sniper.model_key("ram", "Samsung 16GB DDR4 SO-DIMM") == "ddr4-sodimm-1x16gb"  # v3: SO-DIMM = own key
    assert sniper.model_key("ram", "Notebook Lenovo 16GB DDR4") is None  # whole laptop
    assert sniper.model_key("ram", "HP 32GB DDR4 ECC RDIMM serverová") is None

    # Consoles reject accessories and multi-game bundles
    assert sniper.model_key("console", "PS5 Pro 2TB") == "ps5-pro-disc"
    assert sniper.model_key("console", "PS5 Pro + 5 her + 2 ovladače") is None
    assert sniper.model_key("console", "Ovladač DualSense k PS5 Pro") is None
    assert sniper.model_key("console", "Nintendo Switch Lite tyrkysový") == "switch-lite"
    assert sniper.model_key("console", "PS4 Slim 500GB") == "ps4-slim"

    # Cameras: body only, reject kits
    assert sniper.model_key("camera", "Nikon D7200 tělo") == "nikon-d7200-body"
    assert sniper.model_key("camera", "Nikon D7200 + objektiv 18-105mm") is None

    # Low-ticket audio / watch / lens
    assert sniper.model_key("audio", "Apple AirPods Pro 2. generace") == "airpods-pro-2"
    assert sniper.model_key("audio", "AirPods Pro 2 pouze levé sluchátko") is None
    assert sniper.model_key("audio", "AirPods Pro 2 1:1 kopie") is None
    assert sniper.model_key("watch", "Apple Watch Series 7 45mm") == "aw-s7"
    assert sniper.model_key("watch", "Řemínek pro Apple Watch Series 7") is None
    assert sniper.model_key("lens", "Canon EF 50mm f/1.8 STM") == "canon-ef-50-18-stm"


def test_comps_reject_outliers():
    comps: dict = {}
    for i, p in enumerate([32000, 33000, 34000, 31000, 35000, 32500, 33500]):
        assert sniper.add_comp(comps, "ps5-pro-disc", {"id": i, "price": p, "title": "PS5 Pro", "desc": ""})
    # 700 Kc and 3500 Kc accessories must be rejected from comps
    assert not sniper.add_comp(comps, "ps5-pro-disc", {"id": 99, "price": 700, "title": "PS5 Pro", "desc": ""})
    assert not sniper.add_comp(comps, "ps5-pro-disc", {"id": 100, "price": 3500, "title": "PS5 Pro", "desc": ""})
    assert "99" not in comps["ps5-pro-disc"]
    assert "100" not in comps["ps5-pro-disc"]


def test_p25_and_iqr_guard():
    tight = {"test-item": {str(i): [p, 9999999999] for i, p in enumerate(
        [2900, 3000, 3000, 3100, 3200, 3200, 3300, 3400, 3400, 3500]
    )}}
    st = sniper.comp_stats(tight, "test-item", -1)
    assert st is not None
    assert st["p25"] == 3025
    assert st["iqr_ratio"] <= 0.45

    noisy = {"noisy-item": {str(i): [p, 9999999999] for i, p in enumerate(
        [2000, 2100, 2200, 2300, 3500, 3600, 4800, 4900, 5000, 5100]
    )}}
    assert sniper.comp_stats(noisy, "noisy-item", -1) is None


def test_replay_all_6_historical_v1_alerts_blocked():
    """All 6 false/over-cap v1 alerts from data/trades.json MUST be rejected by v2."""
    trades = json.loads((FIX / "trades_2026-12-08.json").read_text(encoding="utf-8"))
    comps = json.loads((FIX / "comps_2026-12-08.json").read_text(encoding="utf-8"))
    assert len(trades) == 6
    kind_map = {
        "iphone": "iphone",
        "mb": "macbook",
        "ps5": "console",
        "nikon": "camera",
    }
    for tid, t in trades.items():
        prefix = t["key"].split("-")[0]
        kind = kind_map[prefix]
        item = {"id": t["id"], "title": t["title"], "desc": "", "price": t["ask"], "loc": t["loc"]}
        res = sniper.evaluate_decision(item, kind, comps, detail_info={"ok": True, "gone": False, "desc": "", "has_phone": True})
        assert not res["ok"], f"Historical v1 alert {tid} ({t['title']}) unexpectedly passed: {res}"
        assert res["reason"] == "over_max_ask", f"Expected over_max_ask for {tid}, got {res['reason']}"


def test_replay_v1_alerts_even_without_price_cap():
    """Even if MAX_ASK were raised, scam/damage/small-n/low-margin traps must still be caught."""
    orig_max = sniper.MAX_ASK
    try:
        sniper.MAX_ASK = 50000
        comps = json.loads((FIX / "comps_2026-12-08.json").read_text(encoding="utf-8"))
        # 1) iPhone 17 PM "pozůstalost ze sbírky", email-only
        r1 = sniper.evaluate_decision(
            {"id": 227493772, "title": "Apple iPhone 17 Pro Max 256GB - nový, nerozbalený", "desc": "", "price": 20000, "loc": "Zlín"},
            "iphone", comps,
            detail_info={"ok": True, "gone": False, "desc": "Prodám z pozůstalosti, pište pouze na email.", "has_phone": False},
        )
        assert not r1["ok"] and r1["reason"] in ("scam_text_blocked", "low_profit", "low_roi", "isolated_low_outlier")

        # 2) iPhone 16 PM damage=true
        r2 = sniper.evaluate_decision(
            {"id": 227500454, "title": "apple iphone 16 PRO MAX 256gb Black Titanium", "desc": "", "price": 14200, "loc": "Uherské Hradiště"},
            "iphone", comps,
            detail_info={"ok": True, "gone": False, "desc": "Prasklé zadní sklo, jinak funkční.", "has_phone": True},
        )
        assert not r2["ok"] and r2["reason"] in ("damage_blocked", "low_roi", "low_profit")

        # 3) Nikon D7200 n=6 < MIN_COMPS(10)
        r3 = sniper.evaluate_decision(
            {"id": 227498425, "title": "Nikon D7200", "desc": "", "price": 9000, "loc": "Pardubice"},
            "camera", comps,
            detail_info={"ok": True, "gone": False, "desc": "88744 cvaků", "has_phone": True},
        )
        assert not r3["ok"] and r3["reason"] == "weak_or_noisy_comps"

        # 4) PS5 Pro 15000 vs median 32990 -> ratio 0.45 < MIN_RATIO(0.50)
        r4 = sniper.evaluate_decision(
            {"id": 227496357, "title": "Sony Playstation 5 pro", "desc": "", "price": 15000, "loc": "Jeseník"},
            "console", comps,
            detail_info={"ok": True, "gone": False, "desc": "Prodám PS5 Pro.", "has_phone": True},
        )
        assert not r4["ok"] and r4["reason"] in ("below_min_ratio_scam", "isolated_low_outlier")
    finally:
        sniper.MAX_ASK = orig_max


def test_valid_low_cap_deal_passes_and_pickup_rules():
    comps = {"ddr4-2x16gb": {str(i): [p, 9999999999] for i, p in enumerate(
        [3600, 3700, 3800, 3900, 4000, 4000, 4100, 4200, 4300, 4400, 4500, 4500]
    )}}
    # P25 = 3875 -> net exit ~3642. Ask = 2600 -> profit Prague = 3642 - 2600 - 80 = 962 (ROI 37%) -> PASS
    item_prg = {"id": 5001, "title": "Corsair 2x16GB DDR4 3200MHz", "desc": "", "price": 2600, "loc": "Praha 4"}
    r_ok = sniper.evaluate_decision(
        item_prg, "ram", comps,
        detail_info={"ok": True, "gone": False, "desc": "Plně funkční, pouze osobní odběr Praha 4, vyzkoušení možné.", "has_phone": True},
    )
    assert r_ok["ok"], f"Expected Prague pickup deal to pass, got {r_ok}"
    assert r_ok["profit"] >= 900

    # Same pickup_only outside Prague -> BLOCKED
    item_ostrava = {**item_prg, "id": 5002, "loc": "Ostrava"}
    r_blk = sniper.evaluate_decision(
        item_ostrava, "ram", comps,
        detail_info={"ok": True, "gone": False, "desc": "Plně funkční, pouze osobní odběr v Ostravě.", "has_phone": True},
    )
    assert not r_blk["ok"] and r_blk["reason"] == "pickup_outside_prague"


def test_free_praha_filter():
    good = {"title": "Daruji LCD monitor Dell 24", "desc": "Funkční, Praha 6", "price_raw": "Zdarma", "loc": "Praha 6"}
    bad_broken = {"title": "Daruji monitor Dell", "desc": "Nefunkční na díly", "price_raw": "Zdarma", "loc": "Praha 6"}
    bad_paid = {"title": "Monitor Dell 24", "desc": "Daruji kabel k tomu", "price_raw": "1 500 Kč", "loc": "Praha 6"}
    bad_city = {"title": "Daruji LCD monitor Dell", "desc": "Funkční", "price_raw": "Zdarma", "loc": "Brno"}
    assert sniper.is_good_free_item(good)
    assert not sniper.is_good_free_item(bad_broken)
    assert not sniper.is_good_free_item(bad_paid)
    assert not sniper.is_good_free_item(bad_city)


def test_summary_kill_criterion_uses_gone2h():
    t_now = int(sniper.now().timestamp())
    state = {"v2_started_ts": t_now - 3 * 86400, "stats": {}}
    comps = {"ddr4-2x8gb": {str(i): [p, t_now] for i, p in enumerate(
        [1900, 2000, 2000, 2100, 2200, 2200, 2300, 2400, 2400, 2500]
    )}}
    # 5 hanging v2 alerts (gone_ts=None) MUST trigger KILL even though len(week)==5
    hanging_trades = {
        str(100 + i): {
            "v": 2, "id": 100 + i, "url": f"https://pc.bazos.cz/inzerat/{100+i}/x.php",
            "title": f"Visící inzerát {i}", "ask": 1200, "profit": 600,
            "alert_ts": t_now - 10800, "gone_ts": None,
        }
        for i in range(5)
    }
    emb_kill = sniper.build_summary_embed(hanging_trades, {}, state, comps)
    assert "KILL SIGNÁL" in emb_kill["description"], emb_kill["description"]
    assert "použitelných: 1" in emb_kill["description"], emb_kill["description"]

    # 3 alerts that disappeared within 2 h with profit >= MIN_PROFIT over 3 days -> rate 7.0/week -> OK
    fast_trades = {
        str(200 + i): {
            "v": 2, "id": 200 + i, "url": f"https://pc.bazos.cz/inzerat/{200+i}/x.php",
            "title": f"Rychlý deal {i}", "ask": 1200, "profit": 500,
            "alert_ts": t_now - 10800, "gone_ts": t_now - 10800 + 1800,
        }
        for i in range(3)
    }
    emb_ok = sniper.build_summary_embed(fast_trades, {}, state, comps)
    assert "Průběžně OK" in emb_ok["description"], emb_ok["description"]
    assert "KILL SIGNÁL" not in emb_ok["description"], emb_ok["description"]


if __name__ == "__main__":
    for fn in [
        test_model_key_strictness,
        test_comps_reject_outliers,
        test_p25_and_iqr_guard,
        test_replay_all_6_historical_v1_alerts_blocked,
        test_replay_v1_alerts_even_without_price_cap,
        test_valid_low_cap_deal_passes_and_pickup_rules,
        test_free_praha_filter,
        test_summary_kill_criterion_uses_gone2h,
    ]:
        fn()
        print("PASS:", fn.__name__)
    print("ALL TESTS PASSED")
