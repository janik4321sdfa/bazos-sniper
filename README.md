# Bazoš Sniper v2 (nízký kapitál + Praha zdarma, papírový režim)

Běží 24/7 na GitHub Actions (PC nemusí být zapnuté). Nic nekupuje.

## Co se změnilo oproti v1 (audit 2026-12-08)
V1 hlásila jen drahé věci (9–20 tis. Kč) a 0/6 alertů bylo bezpečně ziskových (podvody, vady, míchání konfigurací a nafouknutý medián nabídkových cen).

V2 zavádí realistická pravidla:
- **Strop kapitálu:** `MAX_ASK = 3 500 Kč` (konfigurovatelné přes env).
- **Konzervativní exit:** 25. percentil (`P25`) čistých cen místo 92 % mediánu, min. zisk `450 Kč` a `ROI ≥ 25 %` po poplatku 6 % a dopravě (80 Kč Praha / 150 Kč mimo Prahu).
- **Čisté modely a comps:** povinné RAM+SSD u MacBooků, VRAM u vícepaměťových GPU, rozdělení RAM `2x8GB` vs `1x16GB` bez SO-DIMM/ECC, holá těla foťáků, žádné bundly/příslušenství ani extrémy `<45 %` / `>220 %` mediánu; `MIN_COMPS ≥ 10` a rozptyl `IQR/medián ≤ 45 %`.
- **Tvrdé bloky:** vady (`DAMAGE`), podvodné vzory (pozůstalost, jen e-mail, bez telefonu, ratio `<50 %`, izolovaný extrém pod `80 %` 2. nejnižší ceny), a `osobní odběr` mimo Prahu.
- **Validace rychlostí zmizení:** denní report ve 20:00 sleduje podíl inzerátů zmizelých do **30 min**, **2 h** a **24 h** (skutečně podhodnocený kus mizí v řádu minut).
- **Nulový kapitál (`ENABLE_FREE_PRAHA=1`):** samostatné alerty na prodejné věci `Zdarma` v Praze (PC, elektro, hudba, sport).
- **KILL kritérium (3–5 dní):** pokud nevychází ≥ 3 čisté obchody týdně do 3 500 Kč se ziskem ≥ 450 Kč, vypnout elektroniku (`ENABLE_DEALS=0`) a nechat sniper jen jako hlídač slev / cenový odhadce / Praha zdarma.

## Testy
```bash
python tests/test_sniper.py
```
