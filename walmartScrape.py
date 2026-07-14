# walmart_scraper.py
# Scrapes Walmart seller/brand products and reviews using SerpAPI only.
# No browser required.
#
# Phase 1: Discover all products for a brand via walmart_search
# Phase 2: For each product, fetch full product info via walmart_product
# Phase 3: For each product, paginate all reviews via walmart_product_reviews
#
# Output:
#   walmart_products.csv  — one row per product
#   walmart_reviews.csv   — one row per review (with summary fields repeated)

import os
import re
import json
import time
import random
import requests
import pandas as pd
from pathlib import Path
from dotenv import load_dotenv

# ======================================
# CONFIG
# ======================================
BRAND_NAME       = "Fancyglim"
SELLER_URL       = "https://www.walmart.com/browse/0?facet=brand:Fancyglim"

# SerpAPI params derived from SELLER_URL:
#   engine=walmart, cat_id=0, facet=brand:Fancyglim
CAT_ID           = "0"
FACET            = f"brand:{BRAND_NAME}"

MAX_SEARCH_PAGES = 100     # SerpAPI max is 100
MAX_REVIEW_PAGES = 50      # pages of reviews per product

SERPAPI_TRIES    = 4
BACKOFF_BASE     = 1.5
BACKOFF_MAX      = 20.0

PRODUCTS_CSV     = f"{BRAND_NAME}_walmart_products.csv"
REVIEWS_CSV      = f"{BRAND_NAME}_walmart_reviews.csv"
DEBUG_DIR        = "walmart_debug_json"

SAVE_DEBUG_JSON  = True

# ======================================
# SERPAPI KEY
# ======================================
load_dotenv()
SERPAPI_KEY = os.getenv("SERPAPI_API_KEY")
if not SERPAPI_KEY:
    raise RuntimeError(
        "Missing SERPAPI_API_KEY.\n"
        "Create a .env file:\nSERPAPI_API_KEY=your_key_here"
    )

SESSION = requests.Session()


# ======================================
# RETRY + SLEEP HELPERS
# ======================================

def _backoff(attempt):
    s = min(BACKOFF_MAX, BACKOFF_BASE * (2 ** attempt)) + random.uniform(0.2, 0.8)
    time.sleep(s)


def _jitter():
    time.sleep(random.uniform(0.3, 0.9))


def serpapi_get(params, label="request", tries=SERPAPI_TRIES):
    params["api_key"] = SERPAPI_KEY
    last = None
    for t in range(tries):
        try:
            r = SESSION.get("https://serpapi.com/search.json", params=params, timeout=60)
            if r.status_code in (429, 500, 502, 503, 504):
                raise RuntimeError(f"HTTP {r.status_code}")
            r.raise_for_status()
            return r.json()
        except Exception as e:
            last = e
            if t == tries - 1:
                break
            print(f"  [retry] {label} ({t+1}/{tries}): {e}")
            _backoff(t)
    raise last


def ensure_dir(path):
    Path(path).mkdir(parents=True, exist_ok=True)


def save_debug(data, label):
    if not SAVE_DEBUG_JSON:
        return
    ensure_dir(DEBUG_DIR)
    with open(Path(DEBUG_DIR) / f"{label}.json", "w", encoding="utf-8") as f:
        json.dump(data, f, indent=2, ensure_ascii=False)


# ======================================
# PHASE 1 — DISCOVER PRODUCTS
# ======================================

def discover_products():
    """Paginate through walmart_search to collect all product IDs for the brand."""
    products = []
    seen_ids = set()

    print(f"\n{'='*60}")
    print(f"PHASE 1 — Product Discovery: {BRAND_NAME}")
    print(f"{'='*60}")

    for page in range(1, MAX_SEARCH_PAGES + 1):
        print(f"[search] page {page}...")
        try:
            data = serpapi_get({
                "engine":  "walmart",
                "cat_id":  CAT_ID,
                "facet":   FACET,
                "page":    page,
                "device":  "desktop",
            }, label=f"search_p{page}")
        except Exception as e:
            print(f"[search] page {page} failed: {e} — stopping.")
            break

        save_debug(data, f"search_p{page}")

        organic = data.get("organic_results") or []
        if not organic:
            print(f"[search] no results on page {page} — done.")
            break

        new_on_page = 0
        for item in organic:
            # SerpAPI returns us_item_id for walmart search results
            us_item_id = str(item.get("us_item_id") or item.get("product_id") or "").strip()
            product_id = str(item.get("product_id") or "").strip()

            if not us_item_id:
                continue
            if us_item_id in seen_ids:
                continue
            seen_ids.add(us_item_id)

            products.append({
                "us_item_id":   us_item_id,
                "product_id":   product_id,
                "title":        item.get("title"),
                "price":        item.get("primary_offer", {}).get("offer_price") if item.get("primary_offer") else item.get("price"),
                "rating":       item.get("rating"),
                "reviews":      item.get("reviews"),
                "product_url":  item.get("product_page_url") or f"https://www.walmart.com/ip/{us_item_id}",
                "thumbnail":    item.get("thumbnail"),
            })
            new_on_page += 1

        print(f"[search] page {page}: +{new_on_page} products (total {len(products)})")

        # Check if there's a next page
        pagination = data.get("pagination") or {}
        if not pagination.get("next_page_url") and not pagination.get("has_next_page"):
            print(f"[search] no next page — done.")
            break

        _jitter()

    print(f"\n[search] Total products discovered: {len(products)}\n")
    return products


# ======================================
# PHASE 2 — PRODUCT DETAILS
# ======================================

def parse_specifications(spec_highlights):
    """Flatten specification_highlights into a dict."""
    out = {}
    for s in (spec_highlights or []):
        key = s.get("key") or s.get("display_name")
        val = s.get("value")
        if key and val:
            out[key] = val
    return out


def parse_variants(variant_swatches):
    """Extract colors, sizes, and full per-variant product details.

    Returns (colors_str, sizes_str, variant_details)
    variant_details is a list of color entries, each with a list of
    {product_id, size, in_stock, price, was_price} per size variant.
    """
    colors, sizes = [], []
    seen_c, seen_s = set(), set()
    variant_details = []

    for swatch in (variant_swatches or []):
        name = (swatch.get("name") or "").lower()

        if "color" in name:
            for sel in (swatch.get("available_selections") or []):
                color_name = (sel.get("name") or "").strip()
                if not color_name:
                    continue
                if color_name.lower() not in seen_c:
                    seen_c.add(color_name.lower())
                    colors.append(color_name)

                color_entry = {
                    "color":            color_name,
                    "swatch_image_url": sel.get("swatch_image_url"),
                    "variants":         [],
                }
                for prod in (sel.get("products") or []):
                    # Extract size from variants list e.g. ["actual_color-black", "clothing_size-xl"]
                    size_val = None
                    for v in (prod.get("variants") or []):
                        if "clothing_size-" in v or "size-" in v:
                            size_val = v.split("-", 1)[-1].upper()
                            break
                    pm = prod.get("price_map") or {}
                    wp = pm.get("was_price") or {}
                    color_entry["variants"].append({
                        "product_id": prod.get("product_id"),
                        "size":       size_val,
                        "in_stock":   prod.get("in_stock"),
                        "price":      pm.get("price"),
                        "was_price":  wp.get("price"),
                        "currency":   pm.get("currency"),
                    })
                variant_details.append(color_entry)

        elif "size" in name:
            for sel in (swatch.get("available_selections") or []):
                val = (sel.get("name") or "").strip()
                if val and val.lower() not in seen_s:
                    seen_s.add(val.lower())
                    sizes.append(val)

    return (
        " | ".join(colors) if colors else None,
        " | ".join(sizes)  if sizes  else None,
        variant_details,
    )


def parse_star_breakdown(ratings_list):
    """Convert ratings list to 1-5 star pct dict."""
    out = {"1_star": None, "2_star": None, "3_star": None, "4_star": None, "5_star": None}
    total = sum(r.get("count", 0) for r in (ratings_list or []))
    if total == 0:
        return out
    for r in (ratings_list or []):
        stars = r.get("stars")
        count = r.get("count", 0)
        if stars in (1, 2, 3, 4, 5):
            out[f"{stars}_star"] = round(count / total * 100, 1)
    return out


def fetch_product_details(us_item_id, product_id):
    """Call walmart_product and return parsed product row + reviews summary."""
    # Use product_id if available (faster per docs), else us_item_id
    pid = product_id if product_id else us_item_id
    try:
        data = serpapi_get({
            "engine":     "walmart_product",
            "product_id": pid,
            "device":     "desktop",
        }, label=f"product_{pid}")
    except Exception as e:
        print(f"  [product] FAILED {pid}: {e}")
        return None, None

    save_debug(data, f"product_{pid}")

    pr = data.get("product_result") or {}
    rr = data.get("reviews_results") or {}
    reviews_obj = rr.get("reviews") or {}

    # Specifications
    specs       = parse_specifications(pr.get("specification_highlights"))
    colors, sizes, variant_details = parse_variants(pr.get("variant_swatches"))
    star_breakdown = parse_star_breakdown(rr.get("ratings"))

    # Price
    price_map = pr.get("price_map") or {}
    was_price = price_map.get("was_price") or {}

    # Badges
    badges = " | ".join(b.get("name", "") for b in (pr.get("badges") or []) if b.get("name"))

    # Top mentions
    top_mentions = reviews_obj.get("top_mentions") or []
    top_mentions_str = " | ".join(
        f"{m.get('name')}({m.get('count')})" for m in top_mentions if m.get("name")
    ) if top_mentions else None

    # Directions / care
    directions = " | ".join(
        f"{d.get('name')}: {d.get('value')}" for d in (pr.get("directions") or []) if d.get("name")
    ) or None

    product_row = {
        # Identity
        "us_item_id":           pr.get("us_item_id") or us_item_id,
        "product_id":           pr.get("product_id") or product_id,
        "seller_name":          pr.get("seller_name"),
        "manufacturer":         pr.get("manufacturer"),
        "product_type":         pr.get("product_type"),
        "title":                pr.get("title"),
        "badges":               badges or None,

        # Pricing
        "current_price":        price_map.get("price"),
        "was_price":            was_price.get("price"),
        "currency":             price_map.get("currency"),
        "in_stock":             pr.get("in_stock"),
        "offer_type":           pr.get("offer_type"),

        # Variants
        "available_colors":     colors,
        "available_sizes":      sizes,
        "variant_details_json": json.dumps(variant_details, ensure_ascii=False) if variant_details else None,

        # Specifications — brand only as column, full specs as JSON
        "spec_brand":           specs.get("Brand"),
        "all_specs_json":       json.dumps(specs, ensure_ascii=False) if specs else None,

        # Descriptions
        "short_description":    _strip_html(pr.get("short_description_html")),
        "detailed_description": _strip_html(pr.get("detailed_description_html")),
        "directions":           directions,

        # Review summary
        "rating":               reviews_obj.get("rating") or pr.get("rating"),
        "review_count":         reviews_obj.get("count") or pr.get("reviews"),
        "recommended_pct":      reviews_obj.get("recommended_percentage"),
        "top_mentions":         top_mentions_str,
        "star_5_pct":           star_breakdown.get("5_star"),
        "star_4_pct":           star_breakdown.get("4_star"),
        "star_3_pct":           star_breakdown.get("3_star"),
        "star_2_pct":           star_breakdown.get("2_star"),
        "star_1_pct":           star_breakdown.get("1_star"),

        # URLs / images
        "product_url":          pr.get("product_page_url"),
        "thumbnail":            (pr.get("images") or [None])[0],
        "all_images_json":      json.dumps(pr.get("images") or [], ensure_ascii=False),
    }

    # Summary-level info for reviews CSV
    review_summary = {
        "us_item_id":       product_row["us_item_id"],
        "title":            product_row["title"],
        "rating":           product_row["rating"],
        "review_count":     product_row["review_count"],
        "recommended_pct":  product_row["recommended_pct"],
        "top_mentions":     product_row["top_mentions"],
        "star_5_pct":       product_row["star_5_pct"],
        "star_4_pct":       product_row["star_4_pct"],
        "star_3_pct":       product_row["star_3_pct"],
        "star_2_pct":       product_row["star_2_pct"],
        "star_1_pct":       product_row["star_1_pct"],
        "top_positive_title": (reviews_obj.get("top_positive") or {}).get("title"),
        "top_positive_text":  (reviews_obj.get("top_positive") or {}).get("text"),
        "top_negative_title": (reviews_obj.get("top_negative") or {}).get("title"),
        "top_negative_text":  (reviews_obj.get("top_negative") or {}).get("text"),
    }

    return product_row, review_summary


def _strip_html(html):
    """Remove HTML tags from description strings."""
    if not html:
        return None
    return re.sub(r"<[^>]+>", " ", html).strip()


# ======================================
# PHASE 3 — PAGINATE ALL REVIEWS
# ======================================

def fetch_all_reviews(us_item_id, product_id, review_summary):
    """Paginate walmart_product_reviews and return list of review rows.
    IMPORTANT: walmart_product_reviews requires us_item_id, NOT product_id.
    """
    rows = []

    for page in range(1, MAX_REVIEW_PAGES + 1):
        print(f"  [reviews] page {page}...")
        try:
            data = serpapi_get({
                "engine":     "walmart_product_reviews",
                "product_id": us_item_id,  # must be us_item_id per docs
                "page":       page,
            }, label=f"reviews_{us_item_id}_p{page}")
        except Exception as e:
            print(f"  [reviews] page {page} failed: {e} — stopping.")
            break

        save_debug(data, f"reviews_{us_item_id}_p{page}")

        # walmart_product_reviews returns reviews directly at top level
        customer_reviews = data.get("reviews") or []

        # On first page, update review_summary with accurate star breakdown from this API
        if page == 1:
            ratings_list = data.get("ratings") or []
            total_count  = data.get("total_count") or 0
            overall_rating = data.get("overall_rating")

            if overall_rating:
                review_summary["rating"] = overall_rating
            if total_count:
                review_summary["review_count"] = total_count

            if ratings_list and total_count and total_count > 0:
                for r in ratings_list:
                    stars = r.get("stars")
                    count = r.get("count") or 0
                    pct   = round(count / total_count * 100, 1)
                    if stars == 5:
                        review_summary["star_5_pct"] = pct
                    elif stars == 4:
                        review_summary["star_4_pct"] = pct
                    elif stars == 3:
                        review_summary["star_3_pct"] = pct
                    elif stars == 2:
                        review_summary["star_2_pct"] = pct
                    elif stars == 1:
                        review_summary["star_1_pct"] = pct

            # Also update recommended_pct if available
            rec_pct = data.get("reviews", {})
            if isinstance(rec_pct, dict):
                review_summary["recommended_pct"] = rec_pct.get("recommended_percentage")

        if not customer_reviews:
            print(f"  [reviews] no reviews on page {page} — done.")
            break

        for rev in customer_reviews:
            customer_types = rev.get("customer_type") or []
            verified = "VerifiedPurchaser" in customer_types

            rows.append({
                # Product identity + summary (repeated per review)
                "us_item_id":         review_summary["us_item_id"],
                "product_title":      review_summary["title"],
                "product_rating":     review_summary["rating"],
                "review_count":       review_summary["review_count"],
                "recommended_pct":    review_summary["recommended_pct"],
                "top_mentions":       review_summary["top_mentions"],
                "star_5_pct":         review_summary["star_5_pct"],
                "star_4_pct":         review_summary["star_4_pct"],
                "star_3_pct":         review_summary["star_3_pct"],
                "star_2_pct":         review_summary["star_2_pct"],
                "star_1_pct":         review_summary["star_1_pct"],
                "top_positive_title": review_summary["top_positive_title"],
                "top_positive_text":  review_summary["top_positive_text"],
                "top_negative_title": review_summary["top_negative_title"],
                "top_negative_text":  review_summary["top_negative_text"],

                # Individual review fields
                "review_title":       rev.get("title"),
                "review_text":        rev.get("text"),
                "review_rating":      rev.get("rating"),
                "review_date":        rev.get("review_submission_time"),
                "reviewer_nickname":  rev.get("user_nickname"),
                "verified_purchase":  verified,
                "positive_feedback":  rev.get("positive_feedback"),
                "negative_feedback":  rev.get("negative_feedback"),
                "customer_type":      " | ".join(customer_types) if customer_types else None,
            })

        print(f"  [reviews] page {page}: +{len(customer_reviews)} reviews (total {len(rows)})")

        # Stop if fewer results than expected (last page) or no serpapi next link
        serpapi_pagination = data.get("serpapi_pagination") or {}
        if len(customer_reviews) < 20 and page > 1:
            print(f"  [reviews] fewer than 20 reviews on page {page} — likely last page.")
            break
        if not serpapi_pagination.get("next_page_url"):
            print(f"  [reviews] no next page — done.")
            break

        _jitter()

    return rows


# ======================================
# MAIN
# ======================================

def main():
    ensure_dir(DEBUG_DIR)

    product_rows = []
    review_rows  = []

    # ── Phase 1: Discover products ─────────────────────────────────────────
    products = discover_products()
    if not products:
        print("No products found. Check your brand name / facet param.")
        return

    print(f"\n{'='*60}")
    print(f"PHASE 2+3 — Product Details & Reviews ({len(products)} products)")
    print(f"{'='*60}\n")

    for idx, prod in enumerate(products, 1):
        us_item_id = prod["us_item_id"]
        product_id = prod.get("product_id") or ""
        print(f"\n[{idx}/{len(products)}] {us_item_id} — {str(prod.get('title', ''))[:70]}")

        # ── Phase 2: Product details ───────────────────────────────────────
        product_row, review_summary = fetch_product_details(us_item_id, product_id)

        if product_row:
            product_rows.append(product_row)
        else:
            # Fallback — use search-level data only
            product_rows.append({
                "us_item_id":    us_item_id,
                "product_id":    product_id,
                "title":         prod.get("title"),
                "current_price": prod.get("price"),
                "rating":        prod.get("rating"),
                "review_count":  prod.get("reviews"),
                "product_url":   prod.get("product_url"),
                "thumbnail":     prod.get("thumbnail"),
            })
            review_summary = {
                "us_item_id": us_item_id,
                "title": prod.get("title"),
                "rating": prod.get("rating"),
                "review_count": prod.get("reviews"),
                "recommended_pct": None, "top_mentions": None,
                "star_5_pct": None, "star_4_pct": None, "star_3_pct": None,
                "star_2_pct": None, "star_1_pct": None,
                "top_positive_title": None, "top_positive_text": None,
                "top_negative_title": None, "top_negative_text": None,
            }

        _jitter()

        # ── Phase 3: All reviews ───────────────────────────────────────────
        if review_summary:
            rev_rows = fetch_all_reviews(us_item_id, product_id, review_summary)
            review_rows.extend(rev_rows)
            print(f"  [done] {len(rev_rows)} reviews scraped")

        _jitter()

    # ── Write outputs ──────────────────────────────────────────────────────
    df_products = pd.DataFrame(product_rows)
    df_reviews  = pd.DataFrame(review_rows)

    df_products.to_csv(PRODUCTS_CSV, index=False, encoding="utf-8-sig")
    df_reviews.to_csv(REVIEWS_CSV,   index=False, encoding="utf-8-sig")

    print(f"\n{'='*60}")
    print(f"Done")
    print(f"Products : {len(df_products)}  -> {PRODUCTS_CSV}")
    print(f"Reviews  : {len(df_reviews)}   -> {REVIEWS_CSV}")
    print(f"{'='*60}")


if __name__ == "__main__":
    main()