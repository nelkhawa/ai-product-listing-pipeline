#!/usr/bin/env python3
"""
segment_photos.py — Pass 1 of the Transcend image pipeline.
────────────────────────────────────────────────────────────
Takes a FLAT folder of shoot-order photos and splits it into one subfolder
per physical clothing item. This is the step that makes matching reliable:
we decide "where does one item's photos end and the next begin?" as its OWN
job — locally and reviewably — before anything is assigned to a listing.

Two independent boundary signals:
  1. Claude Vision — "is this a different garment than the previous photo?"
  2. EXIF capture-time gaps — the pause while you re-dress the mannequin / reset.
They are reconciled so disagreements get flagged instead of silently swallowing
half the drop (the failure mode of the old single-pass matcher).

Outputs (inside the drop folder):
  items/01/, items/02/, ...   copies of each item's photos (originals untouched)
  _segments.json              machine-readable manifest for Pass 2
  _segment_review.html        open this to eyeball the grouping

Usage:
  python3 segment_photos.py --drop-name "summer in paris"
  python3 segment_photos.py --images-folder "/path/to/images" --no-ai   # free dry run
  python3 segment_photos.py --drop-name "summer in paris" --limit 24     # small AI test
"""

import os
import re
import json
import time
import shutil
import logging
import argparse
from pathlib import Path

import anthropic

from config import ANTHROPIC_API_KEY, VISION_MODEL, drop_dir
import imgutil

logging.basicConfig(level=logging.INFO, format='%(asctime)s  %(levelname)-7s  %(message)s', datefmt='%H:%M:%S')
log = logging.getLogger('segment')

# ─── Boundary-detection tuning ───────────────────────────────────────────────
WINDOW  = 16    # photos shown to Claude per call
OVERLAP = 4     # frames of context shared with the next window
# Time-gap boundary: a pause longer than this (and well above the typical gap)
# between consecutive shots suggests a new item was set up.
GAP_ABS_SECONDS = 30
GAP_MULTIPLE    = 4     # ...or > this many times the median gap


SYSTEM_PROMPT = """You segment a vintage-clothing photo shoot into individual product items.

You are shown a numbered window of CONSECUTIVE photos in shoot order. Your only job
is to decide where a NEW physical clothing item begins.

Definitions:
- A "new item" begins when the garment being photographed changes to a DIFFERENT
  physical piece (e.g. a red top → a pair of jeans). A different angle, a zoom on a
  detail/tag, or a flat-lay of the SAME piece is NOT a new item.
- shot_type for each photo:
    "mannequin" = the garment worn on a mannequin/body form, front-facing, clean.
    "flatlay"   = the garment laid flat on a surface, no mannequin.
    "detail"    = close-up of fabric, tag, hardware, or a defect.
    "other"     = anything else (props, styling, full outfit context).

Return ONLY a JSON object, no prose, no markdown fences:
{"new_item_starts": [<local indices > 0 where a different item's photos begin>],
 "shot_types": {"0":"mannequin","1":"detail", ...}}

Index 0 is always the start of an item — do NOT list it. List every later index
where the physical item changes. If the whole window is one item, return [].
"""


def _ask_claude_boundaries(client, window_paths):
    """Return (new_item_starts:list[int], shot_types:dict[int->str]) for one window."""
    content = [{"type": "text", "text":
        f"Here are {len(window_paths)} consecutive photos (indices 0..{len(window_paths)-1}). "
        "Mark where each new physical clothing item begins."}]
    for i, p in enumerate(window_paths):
        b64, mt = imgutil.b64_thumbnail(p)
        content.append({"type": "text", "text": f"Index {i}: {p.name}"})
        content.append({"type": "image", "source": {"type": "base64", "media_type": mt, "data": b64}})

    resp = client.messages.create(
        model=VISION_MODEL, max_tokens=1024, system=SYSTEM_PROMPT,
        messages=[{"role": "user", "content": content}],
    )
    raw = resp.content[0].text.strip()
    clean = re.sub(r'^```(?:json)?\s*|\s*```$', '', raw, flags=re.IGNORECASE)
    try:
        data = json.loads(clean)
    except json.JSONDecodeError:
        m = re.search(r'\{.*\}', clean, re.DOTALL)
        data = json.loads(m.group()) if m else {"new_item_starts": [], "shot_types": {}}
    starts = [int(x) for x in data.get('new_item_starts', []) if int(x) > 0]
    shot_types = {int(k): str(v) for k, v in (data.get('shot_types') or {}).items()}
    return starts, shot_types


def ai_boundaries(client, images):
    """Slide overlapping windows across the shoot; return (boundary_set, shot_types).

    Windows are independent (overlap gives each one left-context), so the Claude
    calls run in parallel — then results are stitched back in shoot order.
    """
    from concurrent.futures import ThreadPoolExecutor, as_completed
    n = len(images)
    step = max(1, WINDOW - OVERLAP)

    # Build the exact same window set as a sequential slide would.
    win_starts, ws = [], 0
    while True:
        win_starts.append(ws)
        if ws + WINDOW >= n:
            break
        ws += step
    last = win_starts[-1]

    def work(ws):
        return ws, _ask_claude_boundaries(client, images[ws:ws + WINDOW])

    results = {}
    with ThreadPoolExecutor(max_workers=6) as ex:
        futs = {ex.submit(work, ws): ws for ws in win_starts}
        for i, fut in enumerate(as_completed(futs), 1):
            ws, (starts, types) = fut.result()
            results[ws] = (starts, types)
            log.info(f"  🤖  window {ws} done ({i}/{len(win_starts)})")

    boundaries, shot_types = set(), {}
    for ws in win_starts:
        starts, types = results[ws]
        commit_end = n if ws == last else ws + step   # commit only this window's tile
        for li in starts:
            g = ws + li
            if g < commit_end:
                boundaries.add(g)
        for li, t in types.items():
            g = ws + li
            if g < commit_end:
                shot_types[g] = t
    return boundaries, shot_types


def timegap_boundaries(images):
    """Boundary indices implied by long pauses; also return per-index gap seconds."""
    times = [imgutil.capture_time(p) for p in images]
    gaps = [None]
    for i in range(1, len(images)):
        if times[i] and times[i-1]:
            gaps.append((times[i] - times[i-1]).total_seconds())
        else:
            gaps.append(None)
    real = sorted(g for g in gaps if g is not None)
    median = real[len(real)//2] if real else 0
    bset = set()
    for i in range(1, len(images)):
        g = gaps[i]
        if g is not None and g > max(GAP_ABS_SECONDS, median * GAP_MULTIPLE):
            bset.add(i)
    return bset, gaps, median


def build_groups(n, boundaries):
    """Boundary start-indices → list of (start, end_exclusive) ranges."""
    starts = sorted({0} | {b for b in boundaries if 0 < b < n})
    groups = []
    for i, s in enumerate(starts):
        e = starts[i+1] if i+1 < len(starts) else n
        groups.append((s, e))
    return groups


def write_outputs(out_dir, images, groups, shot_types, gaps, ai_bset, tg_bset, use_ai):
    items_dir = out_dir / 'items'
    if items_dir.exists():
        shutil.rmtree(items_dir)
    items_dir.mkdir(parents=True)

    manifest = []
    for gi, (s, e) in enumerate(groups, 1):
        sub = items_dir / f'{gi:02d}'
        sub.mkdir()
        names = []
        for idx in range(s, e):
            src = images[idx]
            shutil.copy2(src, sub / src.name)
            names.append(src.name)
        start_gap = gaps[s] if s < len(gaps) else None
        # Boundary confidence: do the two signals agree on this item's start?
        if s == 0:
            conf = 'start'
        elif s in ai_bset and s in tg_bset:
            conf = 'high'          # vision + time-gap agree
        elif s in ai_bset or not use_ai:
            conf = 'medium'        # one signal only
        else:
            conf = 'low'
        manifest.append({
            'item': gi,
            'folder': f'items/{gi:02d}',
            'images': names,
            'count': len(names),
            'shot_types': {images[i].name: shot_types.get(i, '') for i in range(s, e)},
            'boundary_confidence': conf,
            'start_gap_seconds': round(start_gap, 1) if start_gap is not None else None,
        })

    (out_dir / '_segments.json').write_text(json.dumps(manifest, indent=2))

    # Flag time-gap boundaries the AI did NOT split on (possible missed split).
    disagreements = sorted(tg_bset - ai_bset) if use_ai else []

    _write_review_html(out_dir, images, manifest, disagreements)
    return manifest, disagreements


def _write_review_html(out_dir, images, manifest, disagreements):
    by_name = {p.name: p for p in images}
    badge = {'high': '#1a7f37', 'medium': '#9a6700', 'low': '#cf222e', 'start': '#57606a'}
    rows = []
    for m in manifest:
        chips = []
        for name in m['images']:
            uri = imgutil.data_uri_thumbnail(by_name[name])
            st = m['shot_types'].get(name, '')
            chips.append(
                f'<figure><img src="{uri}" loading="lazy">'
                f'<figcaption>{name}<br><span class="st">{st}</span></figcaption></figure>')
        c = m['boundary_confidence']
        gap = m['start_gap_seconds']
        gtxt = f' · {gap:.0f}s pause before' if gap else ''
        rows.append(
            f'<section><h2>Item {m["item"]:02d} '
            f'<span class="conf" style="background:{badge.get(c,"#57606a")}">{c}</span> '
            f'<span class="meta">{m["count"]} photos{gtxt}</span></h2>'
            f'<div class="grid">{"".join(chips)}</div></section>')
    warn = ''
    if disagreements:
        warn = ('<div class="warn"><b>Review these:</b> a long pause was detected but '
                'the AI did not split there (or vice-versa) near photo index '
                + ', '.join(str(d) for d in disagreements) + '. Check the items around them.</div>')
    html = f"""<!doctype html><meta charset=utf-8><title>Segment review</title>
<style>
 body{{font:15px/1.4 -apple-system,system-ui,sans-serif;margin:24px;color:#1f2328;background:#fff}}
 h1{{margin:0 0 4px}} .sub{{color:#57606a;margin:0 0 20px}}
 section{{border:1px solid #d0d7de;border-radius:10px;padding:14px 16px;margin:0 0 16px}}
 h2{{font-size:16px;margin:0 0 12px;display:flex;align-items:center;gap:10px}}
 .conf{{color:#fff;font-size:11px;padding:2px 8px;border-radius:999px;text-transform:uppercase;letter-spacing:.03em}}
 .meta{{color:#57606a;font-weight:400;font-size:13px}}
 .grid{{display:grid;grid-template-columns:repeat(auto-fill,minmax(150px,1fr));gap:10px}}
 figure{{margin:0}} img{{width:100%;aspect-ratio:1;object-fit:cover;border-radius:8px;background:#f6f8fa}}
 figcaption{{font-size:11px;color:#57606a;margin-top:4px;word-break:break-all}}
 .st{{color:#0969da}}
 .warn{{background:#fff8c5;border:1px solid #d4a72c;border-radius:8px;padding:10px 14px;margin:0 0 20px}}
</style>
<h1>Segment review — {out_dir.name}</h1>
<p class="sub">{len(manifest)} items detected from {len(images)} photos. Green = both signals agree · yellow = one signal · red = low confidence.</p>
{warn}{''.join(rows)}"""
    (out_dir / '_segment_review.html').write_text(html)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('--drop-name', help='folder name under ~/Desktop (uses its images/ subfolder)')
    ap.add_argument('--images-folder', help='explicit path to the flat images folder')
    ap.add_argument('--limit', type=int, default=0, help='only process first N photos (cheap test)')
    ap.add_argument('--no-ai', action='store_true', help='time-gap signal only, no API calls (free)')
    args = ap.parse_args()

    if args.images_folder:
        img_folder = Path(args.images_folder)
        out_dir = img_folder.parent
    elif args.drop_name:
        out_dir = Path(drop_dir(args.drop_name))
        img_folder = out_dir / 'images'
    else:
        ap.error('pass --drop-name or --images-folder')

    images = imgutil.list_images(img_folder)
    if args.limit:
        images = images[:args.limit]
    if not images:
        log.error('No images found.'); return
    log.info(f"📁  {len(images)} photos from {img_folder}")

    use_ai = not args.no_ai
    if use_ai:
        client = anthropic.Anthropic(api_key=ANTHROPIC_API_KEY)
        ai_bset, shot_types = ai_boundaries(client, images)
    else:
        ai_bset, shot_types = set(), {}

    tg_bset, gaps, median = timegap_boundaries(images)
    log.info(f"⏱   median gap between shots: {median:.1f}s · "
             f"time-gap boundaries: {sorted(tg_bset)}")
    if use_ai:
        log.info(f"👁   vision boundaries: {sorted(ai_bset)}")

    boundaries = ai_bset if use_ai else tg_bset
    groups = build_groups(len(images), boundaries)
    manifest, disagreements = write_outputs(
        out_dir, images, groups, shot_types, gaps, ai_bset, tg_bset, use_ai)

    print()
    log.info(f"✅  {len(groups)} items → {out_dir/'items'}")
    log.info(f"📝  manifest → {out_dir/'_segments.json'}")
    log.info(f"👀  review   → {out_dir/'_segment_review.html'}")
    if disagreements:
        log.info(f"⚠️   {len(disagreements)} signal disagreement(s) flagged for review")
    sizes = [g[1]-g[0] for g in groups]
    log.info(f"📊  photos/item — min {min(sizes)} · max {max(sizes)} · avg {sum(sizes)/len(sizes):.1f}")


if __name__ == '__main__':
    main()
