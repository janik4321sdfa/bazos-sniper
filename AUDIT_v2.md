# Bazoš Sniper v3 – replay audit (2026-12-08, agent A)

Generováno: `python tools/replay_audit.py` nad zmraženým snímkem v1 (`tests/fixtures/*_2026-12-08.json`, commit b5c0c6d, 9 h sběru) a `data/retail.json`.

Pravidla v3: ask 300–3 500 Kč · n ≥ 10 · IQR/medián ≤ 0,45 · ask ≤ 80 % mediánu (72 % při penalizaci) · exit = **min(P25, 0,8 × nová/repas cena, P25 prodaných)** · poplatek 6 % · doprava 150 Kč · zisk ≥ 450 Kč · ROI ≥ 25 %.


## 1. Šest skutečných v1 alertů → v3

| Alert | Ask | v1 „zisk“ | Nová cena | v3 (strop 3 500) | v3 i bez stropu ceny |
|---|---:|---:|---:|---|---|
| Iphone 16 Pro Max 256GB | 12 000 | 3 848 | 26 771 | `over_max_ask` | `PROŠEL` |
| MacBook Air 13” M1 2020 8/256GB | 9 499 | 2 024 | – | `over_max_ask` | `weak_or_noisy_comps` |
| Apple iPhone 17 Pro Max 256GB - nový, nerozbalen | 20 000 | 2 114 | 28 644 | `over_max_ask` | `low_roi` |
| Sony Playstation 5 pro | 15 000 | 13 379 | 39 990 | `over_max_ask` | `below_min_ratio_scam` |
| Nikon D7200 | 9 000 | 3 822 | – | `over_max_ask` | `weak_or_noisy_comps` |
| apple iphone 16 PRO MAX 256gb Black Titanium / B | 14 200 | 2 072 | 26 771 | `over_max_ask` | `low_roi` |

**Zablokováno 6/6.**

Pozor: sloupec vpravo ukazuje, že iPhone 16 PM za 12 000 by bez stropu 3 500 Kč cenově prošel (nejlevnější z 53, v realitě podezřelý). Hlavní pojistkou proti drahým podvodům je tedy strop `MAX_ASK` a filtry textu/telefonu z detailu – nezvedat ho.


## 2. Všechny levné inzeráty ze snímku (leave-one-out)

- Inzerátů 300–3 500 Kč: **245** v **59** modelech (klíče v1).
- Modelů pokrytých `retail.json`: **10/59** (ddr4-16gb, ddr4-32gb, ddr4-8gb, ddr5-16gb, iphone-11-64gb, iphone-12-64gb, iphone-13-128gb, nikon-d3100-body, ps5-pro-disc, switch-lite).
- Prošlo bez stropu nové ceny (logika v2): **6**.
- Prošlo s retail stropem (v3): **5**.
- Retail strop zabil jako falešný zisk: **1**.

| Důvod | v2 (bez retail) | v3 (s retail) |
|---|---:|---:|
| `weak_or_noisy_comps` | 104 | 104 |
| `above_max_ratio` | 70 | 70 |
| `low_profit` | 31 | 32 |
| `below_min_ratio_scam` | 31 | 31 |
| `deal` | 6 | 5 |
| `low_roi` | 3 | 3 |

### Prošly ve v3

| Model | ID | Ask | Exit | Zdroj exitu | Zisk | Ověřená nová cena |
|---|---|---:|---:|---|---:|---|
| ddr5-16gb | 227096040 | 3000 | 4222 | p25 | 818 | ano |
| ddr5-16gb | 226930187 | 3000 | 4222 | p25 | 818 | ano |
| ddr4-16gb | 227052266 | 1200 | 1999 | p25 | 529 | ano |
| ddr4-16gb | 227500644 | 1200 | 1999 | p25 | 529 | ano |
| ddr4-16gb | 227468201 | 1250 | 1999 | p25 | 479 | ano |

### Zabité retail stropem (byly by falešné alerty)

| Model | ID | Ask | Exit | Zdroj exitu | Zisk | Ověřená nová cena |
|---|---|---:|---:|---|---:|---|
| nikon-d3100-body | 227271146 | 2100 | 3000 | p25 | 570 | NE |

## 3. Co to znamená

- Žádný alert nad 3 500 Kč už nepřijde; všech 6 dnešních falešných alertů v3 blokuje.
- Strop podle ceny nového/repasovaného kusu ruší „zisky“, které vznikly jen tím, že na Bazoši lidé nabízejí dráž, než stojí repas se zárukou (Nikon D3100: P25 3 000 vs. bazar se zárukou 2 990 Kč).
- Alert bez záznamu v `retail.json` přijde označený „bez ověření nové ceny“ a nepočítá se do GO/KILL.
- P25 prodaných (zmizel do 48 h, n ≥ 5) se začne sbírat až v ostrém běhu v3 – v tomto snímku nebyl. Zmizení ≠ jistý prodej, proto jen jako horní mez exitu.
- Dobré kusy mizí do 15–40 min → alert říká „Reaguj do 10 min“. Po 3–5 dnech papírového testu: < 3 ověřené obchody/týden (zisk ≥ 450 Kč, zmizel ≤ 2 h, ověřená nová cena) → elektroniku vypnout.
- Ceny RAM v prosinci 2026 rostou („RAMageddon“) – `data/retail.json` aktualizovat aspoň 1× měsíčně.

