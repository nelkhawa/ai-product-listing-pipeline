#!/bin/bash
# ─────────────────────────────────────────────────────────────────────────────
# Transcend Vintage — run a full drop from the terminal, no Claude needed.
#
# BEFORE running:
#   1. In the intake sheet, generate the listings for this drop.
#   2. File > Download > Comma-separated values (.csv), save it as:
#         ~/Desktop/<drop name>/intake.csv
#   3. Put the drop's photos in:
#         ~/Desktop/<drop name>/images/
#
# THEN run:
#   ./run_drop.sh "<drop name>" "<collection name>"
#   e.g.  ./run_drop.sh "eternal 90s summer collection" "eternal90ssummer"
#
# It pauses at each checkpoint so you can review before continuing.
# ─────────────────────────────────────────────────────────────────────────────
set -e
cd "$(dirname "$0")"

DROP="$1"
COLLECTION="$2"
AUTO=0
[ "$3" = "-y" ] && AUTO=1   # -y = skip the review pauses and run straight through
if [ -z "$DROP" ] || [ -z "$COLLECTION" ]; then
  echo "Usage: ./run_drop.sh \"<drop name>\" \"<collection name>\" [-y]"
  echo "       add -y to skip the checkpoint pauses and run hands-off"
  exit 1
fi

DIR="$HOME/Desktop/$DROP"
INTAKE="$DIR/intake.csv"
[ -f "$INTAKE" ] || { echo "❌ Missing $INTAKE  (download the intake sheet as CSV there)"; exit 1; }
[ -d "$DIR/images" ] || { echo "❌ Missing $DIR/images/  (put the drop photos there)"; exit 1; }

pause () { [ "$AUTO" = 1 ] && return; echo; read -rp "▶︎  $1 — press Enter to continue (Ctrl-C to stop)… "; echo; }

echo "═══ STEP 1/3 · Enrich (titles, prices, SEO) ═══"
python3 enrich.py --intake "$INTAKE" --drop-name "$DROP" --collection "$COLLECTION"
echo "Review:  $DIR/$DROP - PRICED.csv   (and _enrich_notes.json for flags)"
pause "Reviewed prices?"

echo "═══ STEP 2/3 · Segment photos into per-item groups ═══"
python3 segment_photos.py --drop-name "$DROP"
python3 refine_segments.py --drop-name "$DROP"   # split any merged groups
# No pause here — grouping is non-blocking. Any real problem shows up at the matching
# checkpoint below (as misses/mismatches), and the review card is always available:
echo "ℹ︎  Grouping done — review anytime at \"$DIR/_segment_review.html\". Continuing…"

echo "═══ STEP 3/3a · Match photos → listings (DRY RUN, no upload) ═══"
python3 assign_listings.py --drop-name "$DROP" --no-upload
echo "Review:  open  \"$DIR/_assign_review.html\""
pause "Matches look right? Next step UPLOADS to Shopify"

echo "═══ STEP 3/3b · Upload to Shopify CDN + build FINAL csv ═══"
python3 assign_listings.py --drop-name "$DROP"
echo
echo "✅  Done.  Import into Shopify:  $DIR/$DROP - FINAL.csv"
