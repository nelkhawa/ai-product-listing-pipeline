# AI Product Listing Pipeline

**An AI automation that turns raw measurement notes and ~600 unlabeled shoot photos into import-ready e-commerce product listings — built for and running in production at [Transcend Vintage](https://transcendvintage.com), a Shopify vintage store with biweekly drops.**

Two LLM stages and a computer-vision stage take raw measurement notes + a folder of shoot
photos and produce finished, priced, photographed, SEO-optimized listings — with a
**human-in-the-loop** review gate before anything goes live.

`Python` · `Claude API (LLM + Vision)` · `Shopify Admin GraphQL` · `Computer Vision` · `Human-in-the-Loop`

---

## The problem

Each drop is ~40–70 one-of-a-kind items. By hand, prepping one drop took **~3–4 hours**:
writing and pricing every listing (1–2 hrs), then matching ~600 shoot photos to the right
items and uploading them one listing at a time in Shopify (~2 hrs).

## The result

| | Before (manual) | After (this pipeline) |
|---|---|---|
| **Your hands-on time** | ~3–4 hours per drop | **a few minutes of review** |
| **Machine runtime** | — | **~20–25 min, unattended** |
| **Photo → listing match accuracy** | manual | **~93%** auto-matched (72-item / ~600-photo live run) |

The human writes nothing and matches nothing — the AI does the labor; the human **reviews and
approves** at two checkpoints.

The bigger win is **capacity**: listing volume no longer limits how often the store can drop.
The same person can run more drops, without hiring.

---

## How it works

```mermaid
flowchart LR
    A[Raw notes<br/>measurements, brand] -->|Stage 0 · LLM| B[Structured<br/>listing copy]
    B -->|Stage 1 · LLM| C[Title · Price · SEO<br/>from real sales data]
    P[Phone photos<br/>one flat folder] -->|Stage 2 · Vision| G[Photos grouped<br/>into items]
    G -->|Stage 2b · Vision| G2[Oversized groups<br/>re-split]
    C --> M
    G2 -->|Stage 3 · Vision| M[Match groups → listings<br/>+ upload to Shopify CDN]
    M --> R{Human-in-the-loop<br/>review gates}
    R -->|approve| Z[Import-ready CSV<br/>→ Shopify]
```

### The AI, stage by stage

- **Stage 0 — Intake copy (LLM).** A Claude-powered Google Apps Script turns raw notes
  (“vintage black slip dress, 100% silk, fits small…”) into clean, on-brand, strictly-formatted
  listing copy + tags + category. *(`app_script_generateListings.js`)*
- **Stage 1 — Enrich (LLM).** Generates a **sales/SEO-optimized title**, a **price anchored to the
  store’s real past sales** (pulled live from Shopify, sale items excluded), and an SEO meta
  description. *(`enrich.py`)*
- **Stage 2 — Segment (Vision).** Splits a flat, shoot-order photo folder into one group per item,
  using two signals — Claude vision boundaries **and** EXIF capture-time gaps — then re-splits any
  oversized groups. *(`segment_photos.py`, `refine_segments.py`)*
- **Stage 3 — Assign + upload (Vision + API).** Matches each photo group to the right listing by
  solving the whole board as a **global 1:1 assignment** (photo groups ↔ listings are ~equal in
  number), so no listing gets stranded just because two groups liked it — plus a recovery pass that
  re-solves leftover groups against only the still-empty listings. Orders hero-shot-first /
  flat-lays-last, uploads to the Shopify CDN, and writes the final import CSV. *(`assign_listings.py`)*

### Human-in-the-loop by design

The pipeline is deliberately **not** fully autonomous. It pauses at two review gates so a person
stays in control of what goes live:

1. **After pricing** — review the generated titles/prices + flagged outliers.
2. **After matching** — eyeball a visual match card (each listing with its assigned photos, low-confidence
   matches flagged) before anything uploads.

The heavy, repetitive labor is automated; judgment stays human.

---

## Reliability notes

- **Two-pass matching** (group photos first, *then* assign to listings) so a single bad guess can’t
  cascade and strand half a drop.
- **Global optimal assignment** (Hungarian solve over a group×listing score matrix) instead of greedy
  first-come matching — every group lands where it makes the *whole* set fit best, and uncertain
  placements are flagged for a quick human eyeball rather than dumped back as manual work.
- **Recovery pass** re-solves the leftover photo groups against only the still-empty listings.
- **Auto-review artifacts:** every run writes visual HTML review cards + a JSON notes file, and copies
  any unused photos to a browsable folder.
- **Safe modes:** `--no-upload` (do everything without touching the store) and `--no-ai` (offline).

---

## Run it

```bash
pip install anthropic requests Pillow pillow-heif
cp config.example.py config.py        # then fill in your keys (git-ignored)

# one command runs the whole pipeline with review pauses:
./run_drop.sh "<drop name>" "<collection name>"

# or stage by stage:
python3 enrich.py --intake sample/intake.csv --collection sampledrop --out priced.csv --no-shopify
python3 segment_photos.py   --drop-name "<drop>"          # add --no-ai for a free, offline pass
python3 assign_listings.py  --drop-name "<drop>" --no-upload
```

A tiny sample intake lives in [`sample/intake.csv`](sample/intake.csv).

## Repo structure

```
enrich.py                     Stage 1 — LLM: title / price / SEO from sales data
segment_photos.py             Stage 2 — Vision: group photos into items
refine_segments.py            Stage 2b — Vision: re-split merged groups
assign_listings.py            Stage 3 — Vision + API: match, order, upload, CSV
shopify.py                    Shopify Admin auth / GraphQL / CDN upload
imgutil.py                    HEIC-aware image + EXIF helpers
run_drop.sh                   one-command runner with human review gates
app_script_generateListings.js  Stage 0 — LLM intake-copy generator (Google Apps Script)
config.example.py             config template (copy → config.py)
```

## Tech stack

**Python** · **Anthropic Claude API** (LLM copy/pricing + vision matching) · **Shopify Admin
GraphQL API** (sales data + CDN image upload) · **Pillow / pillow-heif / EXIF** (image + metadata
handling) · parallelized API calls for throughput.

---

*Built for [Transcend Vintage](https://transcendvintage.com). Secrets and store data are excluded;
this repo is a sanitized reference version with sample data.*
