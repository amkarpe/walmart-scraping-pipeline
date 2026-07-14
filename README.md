# Walmart Scraping Pipeline

A lightweight, browser-free scraper that pulls a Walmart brand/seller's full product
catalog, pricing, per-variant stock data, and complete paginated review history —
built entirely on the **SerpAPI Walmart API**.

Unlike the [Amazon scraping pipeline](https://github.com/amkarpe/amazon-scraping-pipeline),
this one needs no Playwright, no login, and no manual CAPTCHA handling — Walmart's
SerpAPI engines expose everything needed as structured JSON, so the whole run is a
single unattended Python process.

## Pipeline

```
Phase 1 — Discover      walmart_search (paginated, by brand facet)
                         → collects every product's us_item_id / product_id
                                        │
Phase 2 — Product data   walmart_product (per product)
                         → price, stock, specs, per-variant (color × size)
                           pricing/availability, descriptions, star breakdown
                                        │
Phase 3 — Reviews        walmart_product_reviews (paginated, per product)
                         → every individual review + accurate star-distribution
                           recount from the reviews endpoint itself
```

Each phase feeds the next in one `main()` run — no separate scripts to chain,
no checkpointing needed since a single SerpAPI-only run has no login state to lose.

## Features

- **Zero browser dependency** — pure `requests` + SerpAPI, so it runs headless
  anywhere (CI, a server, a Raspberry Pi) with no Playwright/Chromium install.
- **Full catalog discovery by brand facet** — paginates Walmart's search results
  (up to SerpAPI's 100-page max) filtered to a specific brand, deduping by
  `us_item_id` as it goes.
- **Per-variant pricing, not just top-level price** — for products with color/size
  swatches, extracts a full `variant_details_json` breakdown (price, was-price,
  stock status, and `product_id` for *each individual size within each color*),
  not just the headline price.
- **Self-correcting review stats** — the star-rating breakdown and total review
  count are recomputed from the dedicated reviews endpoint on page 1 (more
  accurate than the summary shown on the product page) and back-filled into
  every review row.
- **Resilient pagination** — stops cleanly on empty pages, missing "next page"
  links, or a short final page (<20 reviews), so it never loops indefinitely or
  under-fetches the last page.
- **Exponential backoff with jitter** — retries transient SerpAPI errors
  (429/500/502/503/504) automatically; random jitter between requests keeps
  request timing from looking scripted.
- **Debug JSON per request** — every raw SerpAPI response (search page, product,
  review page) is saved to `walmart_debug_json/`, so a parsing bug can be
  diagnosed against the exact API response that caused it.

## Project structure

```
walmart-scraping-pipeline/
├── walmartScrape.py       # Full 3-phase pipeline: discover → product → reviews
├── requirements.txt
├── .env.example
└── .gitignore
```

## Tech stack

- **Python 3.10+**
- **SerpAPI** — `walmart` (search), `walmart_product`, and `walmart_product_reviews`
  engines
- **requests** — HTTP + retry/backoff logic
- **pandas** — CSV output
- **python-dotenv** — API key management

## Setup

```bash
git clone https://github.com/amkarpe/walmart-scraping-pipeline.git
cd walmart-scraping-pipeline

python -m venv venv
source venv/bin/activate        # Windows: venv\Scripts\activate

pip install -r requirements.txt
```

Create a `.env` file with your SerpAPI key:

```bash
cp .env.example .env
# then edit .env and add your key from https://serpapi.com/
```

## Usage

Edit the config block at the top of `walmartScrape.py` for the brand/seller you
want to scrape:

```python
BRAND_NAME = "Fancyglim"
SELLER_URL = "https://www.walmart.com/browse/0?facet=brand:Fancyglim"
CAT_ID     = "0"
FACET      = f"brand:{BRAND_NAME}"
```

`CAT_ID` and `FACET` are derived directly from the Walmart brand-browse URL — copy
the `facet=` value from the URL bar when browsing a brand's page on walmart.com.

Then run:

```bash
python walmartScrape.py
```

Outputs `<BRAND_NAME>_walmart_products.csv` and `<BRAND_NAME>_walmart_reviews.csv`
in the working directory, plus raw JSON debug dumps in `walmart_debug_json/`.

## Output data

| File | Contents |
|---|---|
| `<BRAND>_walmart_products.csv` | Title, price/was-price, stock status, seller, manufacturer, colors/sizes, full per-variant pricing JSON, specs JSON, descriptions, star breakdown, product URL/images |
| `<BRAND>_walmart_reviews.csv` | One row per individual review — title, text, rating, date, reviewer nickname, verified-purchase flag, helpful/unhelpful counts — with product-level summary stats (rating, top mentions, top positive/negative review) repeated on every row for easy filtering/pivoting |

## Notes & limitations

- Requires a [SerpAPI](https://serpapi.com/) account — the free tier includes a
  limited number of monthly searches, and each product + each review page counts
  as a separate search.
- Scraping any retailer's storefront may be against its Terms of Service; this
  project was built for personal/educational market-research purposes on a small
  set of brand storefronts, not for high-volume or commercial use.
- SerpAPI's parsed fields (`product_result`, `reviews_results`, etc.) can change
  as Walmart updates its site — if a field starts coming back empty, check
  `walmart_debug_json/` against the current SerpAPI Walmart docs.
- The [Amazon equivalent](https://github.com/amkarpe/amazon-scraping-pipeline) of
  this pipeline is a separate repo.
