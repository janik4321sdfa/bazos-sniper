# Bazoš Sniper (paper mode)

Runs 24/7 on GitHub Actions. No PC needed.

- Scans Bazoš rubrics: iPhone, PS5/Switch/Steam Deck, MacBook, GPU, RAM, cameras.
- Builds median asking price per normalized model (`data/comps.json`).
- New listing <= 78 % of median and estimated profit >= 1 500 Kč after 6 % fee, 150 Kč shipping and 8 % exit discount -> Discord alert.
- Every alert = virtual trade in `data/trades.json`. Tracks whether the ad disappears (sold) within 7 days.
- Daily Discord report at 20:00 Prague time.
- GO criterion after 7 days: >= 8 clean alerts per week with profit >= 1 500 Kč.

Paper mode only. Nothing is bought.
