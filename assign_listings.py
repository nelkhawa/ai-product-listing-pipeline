#!/usr/bin/env python3
"""
assign_listings.py — Pass 2 of the Transcend image pipeline.
────────────────────────────────────────────────────────────
Takes the per-item photo groups from Pass 1 (segment/refine) and:
  1. matches each group to the correct listing (Claude Vision),
  2. FALLBACK: leftover photos (from groups that didn't win a listing) become a
     loose pool, and any listing still without photos is matched against that pool
     photo-by-photo — so imperfect segmentation can't strand a listing,
  3. orders each listing's photos — hero (on mannequin) first, flat-lays last,
  4. uploads to the Shopify CDN,
  5. writes the final import CSV + review card, flagging anything low-confidence.

Usage:
  python3 assign_listings.py --drop-name "eternal 90s summer collection"
  python3 assign_listings.py --drop-name "..." --no-upload   # safe test, no CDN writes
  python3 assign_listings.py --drop-name "..." --no-ai       # positional, no API
"""

import re
import csv
import json
import shutil
import logging
import argparse
from pathlib import Path

import anthropic

from config import ANTHROPIC_API_KEY, VISION_MODEL, drop_dir
import imgutil
import shopify

logging.basicConfig(level=logging.INFO, format='%(asctime)s  %(levelname)-7s  %(message)s', datefmt='%H:%M:%S')
log = logging.getLogger('assign')

MIN_CONFIDENCE   = 0.40
MAX_MATCH_IMAGES = 4      # photos per group sent when matching a group
POOL_CAP         = 24     # loose photos shown per fallback call
PLACEHOLDER_URL  = 'https://placehold.co/800x800/eeeeee/999999?text=NO+PHOTO'
SHOT_ORDER = {'mannequin': 0, 'detail': 1, 'other': 2, '': 2, 'flatlay': 3}


# ═══════════════════════════════════════════════════════════════════════════════
#  LOAD
# ═══════════════════════════════════════════════════════════════════════════════

def load_segments(out_dir: Path) -> list:
    path = out_dir / '_segments.json'
    if not path.exists():
        raise FileNotFoundError(f"No _segments.json — run segment_photos.py first ({path})")
    return json.loads(path.read_text())


def load_listings(csv_path: Path) -> tuple:
    with open(csv_path, newline='', encoding='utf-8-sig') as f:
        reader = csv.DictReader(f)
        fields = reader.fieldnames or []
        rows = list(reader)
    seen = {}
    for r in rows:
        t = (r.get('Title') or '').strip()
        if t and t not in seen:
            seen[t] = r
    return fields, list(seen.values())


def title_to_handle(title: str) -> str:
    h = re.sub(r'[^a-z0-9\s-]', '', title.lower().strip())
    return re.sub(r'-{2,}', '-', re.sub(r'\s+', '-', h)).strip('-')


def ordered_group_paths(out_dir: Path, seg: dict) -> list:
    folder = out_dir / seg['folder']
    shot_types = seg.get('shot_types', {})
    paths = [folder / name for name in seg['images'] if (folder / name).exists()]
    paths.sort(key=lambda p: (SHOT_ORDER.get(shot_types.get(p.name, ''), 2), p.name.lower()))
    return paths


# ═══════════════════════════════════════════════════════════════════════════════
#  MATCHING
# ═══════════════════════════════════════════════════════════════════════════════

MATCH_SYSTEM = """You match a set of photos of ONE vintage clothing item to the correct
product listing from a numbered candidate list.

You are given several photos that all show the SAME single item, plus a numbered list of
candidate listings (title + short description). Pick the listing that describes the item in
the photos — match on garment type, colour, and distinctive features.

Return ONLY JSON, no prose, no fences:
{"best": <listing number>, "confidence": <0.0-1.0>, "alternates": [<other plausible numbers>], "reason": "<short>"}

confidence = how sure you are (1.0 = certain, 0.5 = plausible, <0.3 = guess).
List up to 3 alternates in case your best pick is already taken by another item."""

POOL_SYSTEM = """You are given ONE product listing and a pool of loose photos that the automatic
grouping could not confidently place. Return the filenames of the photos that show THIS EXACT
product (the garment in the title/description). Match on garment type, colour, print, and
distinctive features. Be strict — if a photo clearly shows a different item, do NOT include it.

Return ONLY JSON: {"filenames": ["IMG_1234.heic", ...]}  (empty list if none match)."""


def build_candidate_text(products: list, indices=None) -> str:
    lines = []
    for i in (indices if indices is not None else range(len(products))):
        p = products[i]
        title = (p.get('Title') or '').strip()
        body = re.sub(r'\s+', ' ', re.sub(r'<[^>]+>', ' ', p.get('Body (HTML)') or '')).strip()[:120]
        lines.append(f"{i}: {title} — {body}")
    return "\n".join(lines)


def _parse_json(text: str) -> dict:
    clean = re.sub(r'^```(?:json)?\s*|\s*```$', '', text.strip(), flags=re.IGNORECASE)
    try:
        return json.loads(clean)
    except json.JSONDecodeError:
        m = re.search(r'\{.*\}', clean, re.DOTALL)
        return json.loads(m.group()) if m else {}


def match_group(client, group_paths: list, candidate_text: str) -> dict:
    content = [{"type": "text", "text":
        "Candidate listings:\n" + candidate_text + "\n\nPhotos of ONE item (hero first):"}]
    for p in group_paths[:MAX_MATCH_IMAGES]:
        b64, mt = imgutil.b64_thumbnail(p)
        content.append({"type": "image", "source": {"type": "base64", "media_type": mt, "data": b64}})
    resp = client.messages.create(model=VISION_MODEL, max_tokens=400, system=MATCH_SYSTEM,
                                  messages=[{"role": "user", "content": content}])
    d = _parse_json(resp.content[0].text)
    return {
        'best': d.get('best'),
        'confidence': float(d.get('confidence', 0) or 0),
        'alternates': [int(a) for a in (d.get('alternates') or []) if str(a).lstrip('-').isdigit()],
    }


def match_pool_to_listing(client, product: dict, pool_paths: list) -> list:
    """Which loose-pool photos belong to this one listing? Returns filenames."""
    title = (product.get('Title') or '').strip()
    body = re.sub(r'\s+', ' ', re.sub(r'<[^>]+>', ' ', product.get('Body (HTML)') or '')).strip()[:300]
    content = [{"type": "text", "text": f"Listing: {title}\n{body}\n\nLoose photo pool:"}]
    for p in pool_paths[:POOL_CAP]:
        b64, mt = imgutil.b64_thumbnail(p)
        content.append({"type": "text", "text": f"Filename: {p.name}"})
        content.append({"type": "image", "source": {"type": "base64", "media_type": mt, "data": b64}})
    resp = client.messages.create(model=VISION_MODEL, max_tokens=400, system=POOL_SYSTEM,
                                  messages=[{"role": "user", "content": content}])
    d = _parse_json(resp.content[0].text)
    return [str(x) for x in (d.get('filenames') or [])]


def resolve_assignments(scored: list, n_products: int) -> dict:
    """Greedy, collision-free: each listing gets at most one group. Returns {product_idx: group_idx}."""
    order = sorted(range(len(scored)), key=lambda g: scored[g]['confidence'], reverse=True)
    taken = {}
    for g in order:
        s = scored[g]
        if s['confidence'] < MIN_CONFIDENCE:
            continue
        for cand in [s['best']] + s['alternates']:
            if cand is None:
                continue
            cand = int(cand)
            if 0 <= cand < n_products and cand not in taken:
                taken[cand] = g
                break
    return taken


# ═══════════════════════════════════════════════════════════════════════════════
#  OUTPUT
# ═══════════════════════════════════════════════════════════════════════════════

def build_fieldnames(fields: list) -> list:
    out = list(fields)
    for c in ['Handle', 'Image Src', 'Image Position', 'Image Alt Text']:
        if c not in out:
            out.append(c)
    return out


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('--drop-name', required=True)
    ap.add_argument('--priced-csv', help='override path to the listings CSV')
    ap.add_argument('--no-upload', action='store_true', help='skip Shopify CDN upload (safe test)')
    ap.add_argument('--no-ai', action='store_true', help='positional match, no API')
    args = ap.parse_args()

    out_dir = Path(drop_dir(args.drop_name))
    csv_path = Path(args.priced_csv) if args.priced_csv else out_dir / f'{args.drop_name} - PRICED.csv'
    final_csv = out_dir / f'{args.drop_name} - FINAL.csv'

    segments = load_segments(out_dir)
    fields, products = load_listings(csv_path)
    log.info(f"📄  {len(products)} listings · 📦 {len(segments)} photo groups")

    client = None
    if args.no_ai:
        scored = [{'best': i, 'confidence': 1.0, 'alternates': []} for i in range(len(segments))]
    else:
        client = anthropic.Anthropic(api_key=ANTHROPIC_API_KEY)
        candidate_text = build_candidate_text(products)
        scored = []
        for gi, seg in enumerate(segments):
            r = match_group(client, ordered_group_paths(out_dir, seg), candidate_text)
            bt = products[r['best']]['Title'] if isinstance(r['best'], int) and 0 <= r['best'] < len(products) else '?'
            log.info(f"  group {seg['item']:02d} → [{r['best']}] {bt!r}  conf={r['confidence']:.2f}")
            scored.append(r)

    assignment = resolve_assignments(scored, len(products))   # product_idx -> group_idx
    log.info(f"✅  {len(assignment)}/{len(products)} listings matched to a confident group")

    notes = []
    product_paths, product_conf = {}, {}
    for pidx, gidx in assignment.items():
        product_paths[pidx] = ordered_group_paths(out_dir, segments[gidx])
        product_conf[pidx] = scored[gidx]['confidence']

    # ── Fallback round 2: re-match LEFTOVER groups against only the empty listings ──
    # (the "unknown" bucket — groups that lost a collision get a second chance on a
    # much smaller candidate set; confidence-gated so duplicates aren't force-fit.)
    shot_of = {name: st for seg in segments for name, st in (seg.get('shot_types') or {}).items()}
    fallback_products = set()
    if not args.no_ai:
        leftover_groups = [gi for gi in range(len(segments)) if gi not in set(assignment.values())]
        unmatched = [i for i in range(len(products)) if i not in product_paths]
        if leftover_groups and unmatched:
            log.info(f"🩹  round 2: {len(leftover_groups)} leftover groups vs {len(unmatched)} empty listings")
            cand2 = build_candidate_text(products, unmatched)
            scored2 = {gi: match_group(client, ordered_group_paths(out_dir, segments[gi]), cand2)
                       for gi in leftover_groups}
            for gi in sorted(leftover_groups, key=lambda g: scored2[g]['confidence'], reverse=True):
                r = scored2[gi]
                if r['confidence'] < MIN_CONFIDENCE:
                    continue
                for cand in [r['best']] + r['alternates']:
                    if cand is None:
                        continue
                    cand = int(cand)
                    if cand in unmatched and cand not in product_paths:
                        product_paths[cand] = ordered_group_paths(out_dir, segments[gi])
                        product_conf[cand] = r['confidence']
                        fallback_products.add(cand)
                        log.info(f"  ↳ {products[cand]['Title']!r}: recovered (conf {r['confidence']:.2f})")
                        break

    token = None
    uploaded_cache = {}
    if not args.no_upload:
        from concurrent.futures import ThreadPoolExecutor, as_completed
        token = shopify.get_token()
        all_paths = list({p for paths in product_paths.values() for p in paths})
        log.info(f"⬆️   uploading {len(all_paths)} images to Shopify CDN (parallel)…")
        with ThreadPoolExecutor(max_workers=6) as ex:
            futs = {ex.submit(shopify.upload_image, p, token, p.stem): p for p in all_paths}
            done = 0
            for fut in as_completed(futs):
                uploaded_cache[futs[fut]] = fut.result()
                done += 1
                if done % 25 == 0:
                    log.info(f"    {done}/{len(all_paths)} uploaded")

    # ── Build CSV rows in listing order ─────────────────────────────────────────
    out_fields = build_fieldnames(fields)
    rows = []
    for pidx, product in enumerate(products):
        title = (product.get('Title') or '').strip()
        handle = (product.get('Handle') or '').strip() or title_to_handle(title)
        product['Handle'] = handle
        paths = product_paths.get(pidx)

        if not paths:
            rows.append({**product, 'Image Src': PLACEHOLDER_URL,
                         'Image Position': '1', 'Image Alt Text': 'NO PHOTO — review'})
            notes.append({'severity': 'high', 'listing': title, 'issue': 'no photos matched — placeholder inserted'})
            continue
        if pidx in fallback_products:
            notes.append({'severity': 'medium', 'listing': title, 'issue': 'photos recovered via fallback pool — verify'})
        elif product_conf.get(pidx, 1) < 0.7:
            notes.append({'severity': 'medium', 'listing': title, 'issue': f"low match confidence {product_conf[pidx]:.2f} — verify"})

        for pos, p in enumerate(paths, 1):
            if args.no_upload:
                src = f'LOCAL::{p.parent.name}/{p.name}'
            else:
                src = uploaded_cache.get(p) or PLACEHOLDER_URL
            alt = title if pos == 1 else f'{title} – view {pos}'
            row = {**product} if pos == 1 else {**{k: '' for k in out_fields}, 'Handle': handle}
            row['Image Src'] = src
            row['Image Position'] = str(pos)
            row['Image Alt Text'] = alt
            rows.append(row)

    # Photos still unplaced after the fallback.
    placed = {p.name for paths in product_paths.values() for p in paths}
    leftover = [p.name for seg in segments for p in ordered_group_paths(out_dir, seg) if p.name not in placed]
    if leftover:
        notes.append({'severity': 'info', 'issue': f'{len(leftover)} photos left unassigned'})
        # Copy the unused photos somewhere browsable so they're easy to place by hand.
        ldir = out_dir / '_leftover_photos'
        if ldir.exists():
            shutil.rmtree(ldir)
        ldir.mkdir()
        for name in leftover:
            src = out_dir / 'images' / name
            if src.exists():
                shutil.copy2(src, ldir / name)

    with open(final_csv, 'w', newline='', encoding='utf-8') as f:
        w = csv.DictWriter(f, fieldnames=out_fields, extrasaction='ignore')
        w.writeheader(); w.writerows(rows)
    (out_dir / '_assign_notes.json').write_text(json.dumps(notes, indent=2))
    _write_review(out_dir, products, product_paths, product_conf, fallback_products, shot_of, leftover)

    highs = [n for n in notes if n.get('severity') == 'high']
    print()
    log.info(f"💾  FINAL CSV → {final_csv}  ({len(rows)} rows)")
    log.info(f"👀  review    → {out_dir/'_assign_review.html'}")
    log.info(f"📊  {len(product_paths)}/{len(products)} listings got photos · "
             f"{len(highs)} still empty · {len(fallback_products)} via fallback · {len(leftover)} photos left over")
    if args.no_upload:
        log.info("🧪  --no-upload: Image Src values are LOCAL:: placeholders (nothing sent to Shopify).")


def _write_review(out_dir, products, product_paths, product_conf, fallback_products, shot_of, leftover):
    def badge(pidx):
        if pidx in fallback_products:
            return '#8250df', 'fallback'
        c = product_conf.get(pidx, 1)
        if c >= 0.7:
            return '#1a7f37', f'{c:.0%}'
        return '#9a6700', f'{c:.0%}'
    cards = []
    got = 0
    for pidx, product in enumerate(products):
        title = (product.get('Title') or '').strip()
        paths = product_paths.get(pidx)
        if not paths:
            cards.append(f'<section class="miss"><h2>{title}</h2><p class="bad">✕ no photos matched</p></section>')
            continue
        got += 1
        color, label = badge(pidx)
        chips = []
        for p in paths:
            st = shot_of.get(p.name, '')
            chips.append(f'<figure><img src="{imgutil.data_uri_thumbnail(p)}" loading="lazy">'
                         f'<figcaption>{p.name}<br><span class="st">{st}</span></figcaption></figure>')
        cards.append(f'<section><h2>{title} <span class="conf" style="background:{color}">{label}</span>'
                     f'<span class="meta">{len(paths)} photos</span></h2>'
                     f'<div class="grid">{"".join(chips)}</div></section>')
    lo = f'<div class="warn">{len(leftover)} photos left unassigned (not shown).</div>' if leftover else ''
    html = f"""<!doctype html><meta charset=utf-8><title>Assignment review</title>
<style>
 body{{font:15px/1.4 -apple-system,system-ui,sans-serif;margin:24px;color:#1f2328}}
 section{{border:1px solid #d0d7de;border-radius:10px;padding:14px 16px;margin:0 0 14px}}
 section.miss{{border-color:#cf222e;background:#fff5f5}}
 h2{{font-size:15px;margin:0 0 10px;display:flex;gap:10px;align-items:center}}
 .conf{{color:#fff;font-size:11px;padding:2px 8px;border-radius:999px}}
 .meta{{color:#57606a;font-size:13px;font-weight:400}}
 .grid{{display:grid;grid-template-columns:repeat(auto-fill,minmax(140px,1fr));gap:10px}}
 figure{{margin:0}} img{{width:100%;aspect-ratio:1;object-fit:cover;border-radius:8px;background:#f6f8fa}}
 figcaption{{font-size:11px;color:#57606a;margin-top:3px;word-break:break-all}} .st{{color:#0969da}}
 .bad{{color:#cf222e;font-weight:600;margin:0}}
 .warn{{background:#fff8c5;border:1px solid #d4a72c;border-radius:8px;padding:10px 14px;margin:0 0 18px}}
</style>
<h1>Assignment review — {out_dir.name}</h1>
<p>{got}/{len(products)} listings matched. Green ≥70% · yellow = low confidence · purple = fallback pool.</p>
{lo}{''.join(cards)}"""
    (out_dir / '_assign_review.html').write_text(html)


if __name__ == '__main__':
    main()
