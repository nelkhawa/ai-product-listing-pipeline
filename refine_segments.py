#!/usr/bin/env python3
"""
refine_segments.py — split oversized photo groups from Pass 1.
──────────────────────────────────────────────────────────────
The first segmentation pass sometimes MERGES two adjacent items into one group
(it errs toward "same item"). This pass re-examines only the oversized groups with
an aggressive "these are probably multiple items — find the splits" prompt, then
rewrites the item folders + manifest + review card in place.

Runs automatically inside run_drop.sh after segment_photos.py.

Usage:
  python3 refine_segments.py --drop-name "eternal 90s summer collection"
"""

import re
import json
import logging
import argparse
from pathlib import Path
from concurrent.futures import ThreadPoolExecutor, as_completed

import anthropic

from config import ANTHROPIC_API_KEY, VISION_MODEL, drop_dir
import imgutil
import segment_photos as seg

logging.basicConfig(level=logging.INFO, format='%(asctime)s  %(levelname)-7s  %(message)s', datefmt='%H:%M:%S')
log = logging.getLogger('refine')

REFINE_MIN = 13   # groups this size or larger get re-examined for hidden item changes

SPLIT_SYSTEM = """You are shown all photos of what was GUESSED to be a single vintage clothing item,
in shoot order. But this group is unusually large, so it likely actually contains 2 OR MORE
different physical items photographed back to back.

Find every point where the garment changes to a DIFFERENT physical piece (different garment —
e.g. a black top → a denim skirt). A different angle, a zoom on a detail/tag, or a flat-lay of
the SAME piece is NOT a new item. Look closely at colour, garment type, and print.

Return ONLY JSON, no prose:
{"new_item_starts": [<local indices > 0 where a different physical item begins>]}
If after careful inspection it really is all one item, return {"new_item_starts": []}."""


def ask_split(client, paths):
    content = [{"type": "text", "text":
        f"{len(paths)} photos (indices 0..{len(paths)-1}), shoot order. Where do new items begin?"}]
    for i, p in enumerate(paths):
        b64, mt = imgutil.b64_thumbnail(p)
        content.append({"type": "text", "text": f"Index {i}"})
        content.append({"type": "image", "source": {"type": "base64", "media_type": mt, "data": b64}})
    resp = client.messages.create(model=VISION_MODEL, max_tokens=400,
                                  system=SPLIT_SYSTEM, messages=[{"role": "user", "content": content}])
    raw = resp.content[0].text.strip()
    clean = re.sub(r'^```(?:json)?\s*|\s*```$', '', raw, flags=re.IGNORECASE)
    try:
        d = json.loads(clean)
    except json.JSONDecodeError:
        m = re.search(r'\{.*\}', clean, re.DOTALL); d = json.loads(m.group()) if m else {}
    return [int(x) for x in (d.get('new_item_starts') or []) if int(x) > 0]


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('--drop-name', required=True)
    args = ap.parse_args()
    out_dir = Path(drop_dir(args.drop_name))

    manifest = json.loads((out_dir / '_segments.json').read_text())
    images = imgutil.list_images(out_dir / 'images')
    idx_of = {p.name: i for i, p in enumerate(images)}

    # Reconstruct boundaries + shot_types from the existing manifest.
    boundaries = set()
    shot_types = {}
    for m in manifest:
        names = [n for n in m['images'] if n in idx_of]
        if not names:
            continue
        boundaries.add(min(idx_of[n] for n in names))
        for n in names:
            st = m.get('shot_types', {}).get(n, '')
            if st:
                shot_types[idx_of[n]] = st

    oversized = [m for m in manifest if m['count'] >= REFINE_MIN]
    log.info(f"🔁  {len(oversized)} oversized group(s) to re-examine (≥{REFINE_MIN} photos)")

    def work(m):
        paths = [images[idx_of[n]] for n in m['images'] if n in idx_of]
        base = idx_of[paths[0].name]
        starts = ask_split(client, paths)
        return m['item'], base, starts

    client = anthropic.Anthropic(api_key=ANTHROPIC_API_KEY)
    added = 0
    with ThreadPoolExecutor(max_workers=6) as ex:
        for fut in as_completed([ex.submit(work, m) for m in oversized]):
            item, base, starts = fut.result()
            if starts:
                for li in starts:
                    boundaries.add(base + li)
                added += len(starts)
                log.info(f"  item {item:02d}: split into {len(starts)+1} at local {starts}")
            else:
                log.info(f"  item {item:02d}: confirmed single item")

    if not added:
        log.info("✅  no splits needed — groups unchanged."); return

    # Rebuild everything through the existing writer (folders + manifest + review card).
    tg_bset, gaps, _ = seg.timegap_boundaries(images)
    groups = seg.build_groups(len(images), boundaries)
    seg.write_outputs(out_dir, images, groups, shot_types, gaps, boundaries, tg_bset, True)
    log.info(f"✅  refined → {len(groups)} groups (was {len(manifest)}); +{added} splits")
    log.info(f"👀  review → {out_dir/'_segment_review.html'}")


if __name__ == '__main__':
    main()
