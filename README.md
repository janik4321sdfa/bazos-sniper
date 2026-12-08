# Bazoš Sniper v3 (nízký kapitál + strop nového + prodané proxy + Praha zdarma)

Běží 24/7 na GitHub Actions (PC nemusí být zapnuté). **Papírový režim – nic nekupuje.**

## Co řeší v3 oproti v1/v2
V1 hlásila drahé kusy (9–20 tis. Kč) s 0/6 bezpečně ziskovými alerty. V2 přidala strop 3 500 Kč, P25 exit a blok vad/podvodů. V3 zavírá zbývající strukturální díry:

- **Strop podle ceny nového/repas kusu (`data/retail.json`):** `effective_exit = min(P25, 0,80 × new_czk, sold_p25)`. Přestřelené inzeráty na Bazoši už nevytvoří fiktivní zisk. Pokud model v `retail.json` chybí, alert nese označení **bez ověření nové ceny** a nepočítá se do GO/KILL kritéria.
- **Proxy prodaných cen (`sample_sold_comps`):** při každém průchodu kontroluje až 15 comps na zmizení; kusy zmizelé do **48 h** se evidují jako proxy prodané ceny a od `n ≥ 5` slouží jako horní mez exitu.
- **Čisté comps bez překupníků a duplicit:** `add_comp()` blokuje překupníky (`skladem`, `výprodej`, `více kusů`, `IČO`, `faktura`), `PRODÁNO`/`REZERVOVÁNO`, `SCAM_TEXT`, duplicitní inzeráty (stejný titulek + cena nebo stejný `seller_id`) a extrémy.
- **Přesné model-klíče:** RAM normalizuje Unicode `×` → `x` (`2× 8 GB` → `2x8gb`) a striktně odděluje desktop (`ddr4-2x8gb`, `ddr4-1x16gb`) a notebook (`ddr4-sodimm-1x16gb`); blokuje `PRODÁNO/REZERVOVÁNO` v obou větvích.
- **Anti-scam signály z detailu:** parsuje počet zhlédnutí (`Vidělo: X lidí`) a `seller_id` – levný kus s vysokým počtem zhlédnutí zvyšuje `scam_score`.
- **Zpětná vazba ze stale alertů (`update_key_penalties`):** alert, který nezmizí do **3 h**, zpřísní daný model-klíč z `MAX_RATIO = 0,80` na `0,72` na **7 dní**.
- **Informační alert:** zobrazuje výzvu **reaguj do 10 min**, odhad **Kč/h**, zdroj exitu (P25 / strop nového / prodané) a ověřovací checklist.
- **Nulový kapitál (`ENABLE_FREE_PRAHA=1`):** samostatné alerty na prodejné věci `Zdarma` v Praze bez `PRODÁNO` a nepoužitelného haraburdí.
- **KILL kritérium (3–5 dní):** pokud nevychází ≥ 3 **ověřené** čisté obchody týdně (≤ 3 500 Kč, zisk ≥ 450 Kč, zmizelé ≤ 2 h), vypnout elektroniku (`ENABLE_DEALS=0`).

## Testy a audit
```bash
python -m pytest -q tests
python tools/replay_audit.py
```
