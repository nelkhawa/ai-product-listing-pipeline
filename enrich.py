#!/usr/bin/env python3
"""
enrich.py — Pass 0 of the Transcend pipeline.
─────────────────────────────────────────────
Turns the raw drop intake (from the Google intake sheet) into a Shopify-import-ready
PRICED.csv, filling the columns you used to fill by hand in a separate Cowork chat:
  • Title            — SEO/sales-optimized (keyword-first, brand + attributes)
  • Variant Price    — anchored to your real past Shopify sales (CAD), priced to sell
  • SEO Description  — ≤160-char meta, one keyword, customer-facing
  • Body (HTML)      — your REAL generated listing, normalized to HTML
                       (no more [DRY RUN] placeholders — that bug is gone)

It pulls comparable past products straight from your Shopify store (Admin GraphQL),
so pricing reflects what actually sold, per category.

Input: an intake CSV with columns: raw_input, body_html, tags, type, collection
       (produced from the intake sheet — see README).
Output: <drop> - PRICED.csv  +  _enrich_notes.json

Usage:
  python3 enrich.py --intake "/path/intake.csv" --drop-name "eternal 90s summer"
  python3 enrich.py --intake intake.csv --out out.csv --no-shopify   # offline test
"""

import os
import re
import csv
import json
import logging
import argparse
import statistics
from pathlib import Path

import anthropic

from config import ANTHROPIC_API_KEY, drop_dir
import shopify

logging.basicConfig(level=logging.INFO, format='%(asctime)s  %(levelname)-7s  %(message)s', datefmt='%H:%M:%S')
log = logging.getLogger('enrich')

TEXT_MODEL = 'claude-sonnet-4-6'
MIN_PRICE  = 30   # absolute safety floor (CAD)

# Per-category price floors (CAD). The model optimizes UPWARD from these using comps,
# brand, material and appeal — it just may never go below. Edit these to taste.
CATEGORY_FLOORS = {
    'Tops': 38, 'Skirts': 37, 'Bottoms': 40, 'Dresses': 50,
    'Jackets': 50, 'Outerwear': 50, 'Bags': 45, 'Accessories': 32,
    'Belts': 40, 'Shoes': 42,
}
DEFAULT_FLOOR = 38

def price_floor(item: dict) -> int:
    """Category-aware hard price floor, with jeans and wool/leather-jacket bumps."""
    t = (item.get('type') or '').strip()
    text = ((item.get('raw_input') or '') + ' ' + (item.get('body_plain') or '')).lower()
    floor = CATEGORY_FLOORS.get(t, DEFAULT_FLOOR)
    if t == 'Bottoms' and ('jean' in text or 'denim' in text):
        floor = max(floor, 45)                                    # most jeans ~$45
    if t in ('Jackets', 'Outerwear') and ('wool' in text or ('leather' in text and 'faux' not in text)):
        floor = max(floor, 90)                                    # wool / genuine-leather jackets $90+
    return max(floor, MIN_PRICE)

# Static Shopify-template defaults (from your bulk-import template sheet).
STATIC_DEFAULTS = {
    'Vendor': 'Transcend Vintage',
    'Product Category': 'Apparel & Accessories > Clothing',
    'Published': 'true',
    'Option1 Name': 'Title',
    'Option1 Value': 'Default Title',
    'Variant SKU': '',
    'Variant Grams': '150',
    'Variant Inventory Tracker': 'shopify',
    'Variant Inventory Qty': '1',
    'Variant Inventory Policy': 'deny',
    'Variant Fulfillment Service': 'manual',
    'Variant Requires Shipping': 'TRUE',
    'Variant Taxable': 'FALSE',
    'Image Src': '',          # filled by Pass 2 (assign_listings.py)
    'Image Position': '',
    'Variant Weight Unit': 'g',
    'Status': 'Draft',
}

TEMPLATE_COLUMNS = [
    'Handle', 'Title', 'Body (HTML)', 'Tags', 'Variant Price', 'Type', 'Image Alt Text',
    'Vendor', 'Product Category', 'Published', 'Option1 Name', 'Option1 Value', 'Variant SKU',
    'Variant Grams', 'Variant Inventory Tracker', 'Variant Inventory Qty', 'Variant Inventory Policy',
    'Variant Fulfillment Service', 'Variant Requires Shipping', 'Variant Taxable', 'Image Src',
    'Image Position', 'SEO Description', 'Variant Weight Unit', 'Status',
]

# Brands that command a resale premium (informs pricing).
PREMIUM_BRANDS = {
    'calvin klein', 'ralph lauren', 'lauren ralph lauren', 'polo', 'tommy hilfiger', 'guess',
    'diesel', 'true religion', 'evisu', 'bdg', 'dkny', 'vivienne westwood', 'danier',
    'harley davidson', 'via spiga', 'joseph ribkoff', 'mango', 'aritzia',
}


# ═══════════════════════════════════════════════════════════════════════════════
#  INTAKE + BODY NORMALIZATION
# ═══════════════════════════════════════════════════════════════════════════════

# Header aliases → normalized keys. Lets enrich read EITHER a pre-normalized
# intake.csv OR the raw ChatGPT intake sheet exactly as Google downloads it.
_HEADER_ALIASES = {
    'raw input': 'raw_input', 'raw_input': 'raw_input',
    'generated listing': 'body_html', 'body_html': 'body_html', 'body (html)': 'body_html',
    'tags': 'tags',
    'type': 'type',
    'collection name (manual)': 'collection', 'collection name': 'collection', 'collection': 'collection',
}


def load_intake(path: Path, collection: str | None) -> list:
    """
    Read the intake. Accepts the raw Google-Sheets download (Raw Input / Generated
    Listing / Tags / Type / Collection Name) OR a normalized intake.csv.
    Filters to `collection` if given (space-insensitive substring match).
    """
    with open(path, newline='', encoding='utf-8-sig') as f:
        reader = csv.DictReader(f)
        raw_rows = list(reader)
        colmap = {fn: _HEADER_ALIASES.get((fn or '').strip().lower()) for fn in (reader.fieldnames or [])}

    rows = []
    for r in raw_rows:
        norm = {}
        for fn, val in r.items():
            key = colmap.get(fn)
            if key:
                norm[key] = (val or '').strip()
        rows.append(norm)

    if collection:
        key = collection.lower().replace(' ', '')
        rows = [r for r in rows if key in (r.get('collection') or '').lower().replace(' ', '')]
    # Skip rows with no generated listing yet.
    rows = [r for r in rows if (r.get('body_html') or '').strip()]
    return rows


def normalize_body(text: str) -> str:
    """
    Turn the generated listing (which may arrive flattened, with the labels run
    together) into clean HTML with line breaks at each section + bullet.
    The listing format is fixed, so this is deterministic.
    """
    t = (text or '').strip()
    t = t.replace('\\-', '-').replace('\\&', '&').replace('\\"', '"')
    # Ensure a break before each known section label and before each bullet.
    for label in ['Measurements:', 'Material:', 'Brand:', 'Condition:']:
        t = re.sub(rf'\s*{re.escape(label)}', f'\n\n{label}', t)
    t = re.sub(r'\s*-\s+(?=[A-Z0-9])', '\n- ', t)          # bullets
    t = re.sub(r'\n{3,}', '\n\n', t).strip()
    # Convert to HTML line breaks.
    return t.replace('\n', '<br>\n')


# ═══════════════════════════════════════════════════════════════════════════════
#  SHOPIFY COMPARABLES (for pricing)
# ═══════════════════════════════════════════════════════════════════════════════

COMPARABLES_QUERY = """
query comparables($q: String!, $n: Int!) {
  products(first: $n, query: $q, sortKey: UPDATED_AT, reverse: true) {
    nodes {
      title productType status totalInventory
      variants(first: 1) { nodes { price } }
    }
  }
}"""


def fetch_comparables(token: str, product_type: str, n: int = 50) -> list:
    """Past products of a given type: [{title, price, sold}]. Empty if none."""
    if not product_type:
        return []
    try:
        # Exclude SALE/clearance items — marked-down prices would drag new prices down.
        query = f'product_type:{product_type} AND -tag:sale AND -tag:clearance'
        data = shopify.gql(COMPARABLES_QUERY, {'q': query, 'n': n}, token)
    except Exception as e:
        log.warning(f"comparables query failed for {product_type!r}: {e}")
        return []
    out = []
    for node in data.get('products', {}).get('nodes', []):
        variants = node.get('variants', {}).get('nodes', [])
        if not variants:
            continue
        try:
            price = float(variants[0]['price'])
        except (TypeError, ValueError):
            continue
        sold = (node.get('status') == 'ARCHIVED') or ((node.get('totalInventory') or 0) <= 0)
        out.append({'title': node['title'], 'price': price, 'sold': sold})
    return out


def comparables_block(comps: list) -> tuple:
    """Return (text_for_prompt, median_price_or_None)."""
    if not comps:
        return "(no past comparables found for this category)", None
    prices = [c['price'] for c in comps]
    med = statistics.median(prices)
    lines = [f"  • {c['title']} — ${c['price']:.0f}{' (SOLD)' if c['sold'] else ''}"
             for c in comps[:15]]
    txt = (f"Median price in this category: ${med:.0f} CAD "
           f"(range ${min(prices):.0f}–${max(prices):.0f}, n={len(comps)}).\n"
           "Recent comparable listings:\n" + "\n".join(lines))
    return txt, med


# ═══════════════════════════════════════════════════════════════════════════════
#  GENERATION (title + price + SEO)
# ═══════════════════════════════════════════════════════════════════════════════

GEN_SYSTEM = """You are a merchandiser for Transcend Vintage, a vintage/Y2K resale shop (prices in CAD).
Given one item's raw notes, its finished description, its category, and comparable PAST listings
(with prices and which SOLD), produce sales- and SEO-optimized fields.

Return ONLY JSON, no prose, no fences:
{"title": "...", "price": <integer CAD>, "seo_description": "...", "notes": [{"severity":"high|medium|info","msg":"..."}]}

TITLE rules (this is what buyers and AI shopping tools read first):
- Keyword-first, natural phrasing a shopper would search. Structure: [Vintage/Y2K/90s if apt] [Brand if notable] [Color] [key attributes] [Garment type].
  e.g. "Calvin Klein Dark Wash Flared Jeans", "Vintage Red Silk Midi Slip Dress", "90s Black Ruched Off Shoulder Top".
- Title Case. ~40–70 characters. Include the brand ONLY if recognizable/premium (else omit; do not write "Unidentified").
- Strictly factual — NO fluff adjectives (stunning, elegant, chic, gorgeous, etc.).

PRICE rules (CAD, whole dollars):
- A per-item CATEGORY BASELINE is given in the prompt — treat it as a HARD FLOOR. NEVER price below it.
- Optimize UPWARD from the baseline. These are curated vintage pieces; do not undercut. Lean toward the
  HIGHER end of what comparable FULL-PRICE items sold for, not the cheapest.
- Rough target ranges: tops ~$38+, bottoms ~$40–45 (jeans ~$45), dresses ~$50–60, light jackets ~$50–60,
  wool/leather jackets ~$90–150, designer/premium brands higher.
- Premium (+) for recognizable designer brands, silk/leather/linen, strong Y2K/90s appeal, mint condition.
- Comparables inform where you land ABOVE the baseline — they never pull you below it.
- Discount only slightly for stated flaws, and never below the baseline.

SEO_DESCRIPTION rules:
- ≤160 characters. One natural keyword phrase. Appealing and customer-facing, not keyword soup. No brand if "Unidentified".

NOTES: flag anything the seller should verify — price well outside the comparable range, thin data, possible mispricing, etc."""


def generate_fields(client, item: dict, comp_text: str, floor: int) -> dict:
    user = (f"Category (Type): {item.get('type','')}\n"
            f"Category price baseline (HARD FLOOR — never price below this): ${floor} CAD\n\n"
            f"Raw notes:\n{item.get('raw_input','')}\n\n"
            f"Finished description:\n{item.get('body_plain','')}\n\n"
            f"Comparable past {item.get('type','')} listings:\n{comp_text}")
    resp = client.messages.create(
        model=TEXT_MODEL, max_tokens=600, system=GEN_SYSTEM,
        messages=[{"role": "user", "content": user}],
    )
    raw = resp.content[0].text.strip()
    clean = re.sub(r'^```(?:json)?\s*|\s*```$', '', raw, flags=re.IGNORECASE)
    try:
        d = json.loads(clean)
    except json.JSONDecodeError:
        m = re.search(r'\{.*\}', clean, re.DOTALL)
        d = json.loads(m.group()) if m else {}
    return d


def title_to_handle(title: str) -> str:
    h = re.sub(r'[^a-z0-9\s-]', '', title.lower().strip())
    return re.sub(r'-{2,}', '-', re.sub(r'\s+', '-', h)).strip('-')


# ═══════════════════════════════════════════════════════════════════════════════
#  MAIN
# ═══════════════════════════════════════════════════════════════════════════════

def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('--intake', required=True, help='intake CSV — raw ChatGPT sheet download OR normalized')
    ap.add_argument('--drop-name', help='name the output file / folder')
    ap.add_argument('--collection', help='filter intake rows to this Collection Name (e.g. eternal90ssummer)')
    ap.add_argument('--out', help='output CSV path (default: <drop>/<drop> - PRICED.csv)')
    ap.add_argument('--limit', type=int, default=0)
    ap.add_argument('--no-shopify', action='store_true', help='skip live comparables (offline test)')
    args = ap.parse_args()

    items = load_intake(Path(args.intake), args.collection)
    if args.limit:
        items = items[:args.limit]
    if not items:
        log.error('No intake rows (check --intake / --drop-name / body_html filled).'); return
    log.info(f"📄  {len(items)} items to enrich")

    if args.out:
        out_csv = Path(args.out)
    elif args.drop_name:
        out_csv = Path(drop_dir(args.drop_name)) / f'{args.drop_name} - PRICED.csv'
    else:
        out_csv = Path(args.intake).with_name('PRICED.csv')

    # ── Comparables (once per distinct Type) ────────────────────────────────────
    comp_cache = {}
    token = None
    if not args.no_shopify:
        token = shopify.get_token()
        for t in {(i.get('type') or '').strip() for i in items}:
            comps = fetch_comparables(token, t)
            comp_cache[t] = comparables_block(comps)
            log.info(f"  💰  {t or '(none)'}: {comp_cache[t][1] and f'median ${comp_cache[t][1]:.0f}' or 'no comps'}")

    client = anthropic.Anthropic(api_key=ANTHROPIC_API_KEY)
    rows, notes = [], []

    for idx, item in enumerate(items, 1):
        item['body_plain'] = re.sub(r'<br>\s*', '\n', normalize_body(item.get('body_html', '')))
        t = (item.get('type') or '').strip()
        comp_text, med = comp_cache.get(t, ("(comparables skipped)", None))
        floor = price_floor(item)

        d = generate_fields(client, item, comp_text, floor)
        title = (d.get('title') or '').strip() or (item.get('raw_input', '')[:60])
        try:
            price = int(round(float(d.get('price'))))
        except (TypeError, ValueError):
            price = floor
            notes.append({'severity': 'high', 'item': title, 'msg': 'no price returned — set to category floor'})
        if price < floor:
            notes.append({'severity': 'info', 'item': title,
                          'msg': f'model priced ${price} — raised to category floor ${floor}'})
        price = max(price, floor)   # enforce the category floor
        seo = (d.get('seo_description') or '').strip()[:160]

        for n in (d.get('notes') or []):
            notes.append({'severity': n.get('severity', 'info'), 'item': title, 'msg': n.get('msg', '')})
        # Sanity flag: price far from comparable median.
        if med and (price > med * 2 or price < med * 0.4):
            notes.append({'severity': 'medium', 'item': title,
                          'msg': f'price ${price} is far from category median ${med:.0f} — verify'})

        log.info(f"  [{idx}/{len(items)}] {title!r}  ${price}")

        row = {c: '' for c in TEMPLATE_COLUMNS}
        row.update(STATIC_DEFAULTS)
        row['Handle'] = title_to_handle(title)
        row['Title'] = title
        row['Body (HTML)'] = normalize_body(item.get('body_html', ''))
        row['Tags'] = item.get('tags', '')
        row['Variant Price'] = str(price)
        row['Type'] = t
        row['SEO Description'] = seo
        rows.append(row)

    with open(out_csv, 'w', newline='', encoding='utf-8') as f:
        w = csv.DictWriter(f, fieldnames=TEMPLATE_COLUMNS, extrasaction='ignore')
        w.writeheader(); w.writerows(rows)
    notes_path = out_csv.with_name('_enrich_notes.json')
    notes_path.write_text(json.dumps(notes, indent=2))

    highs = [n for n in notes if n.get('severity') == 'high']
    meds = [n for n in notes if n.get('severity') == 'medium']
    print()
    log.info(f"💾  PRICED CSV → {out_csv}  ({len(rows)} products)")
    log.info(f"📝  notes → {notes_path}  ({len(highs)} high · {len(meds)} medium)")
    for n in highs + meds:
        log.info(f"    [{n['severity']}] {n['item']}: {n['msg']}")


if __name__ == '__main__':
    main()
