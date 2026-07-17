"""
Configuration — copy this file to `config.py` and fill in your own values.
`config.py` is git-ignored so secrets never get committed.

    cp config.example.py config.py

All values can also be supplied via environment variables (which take priority),
so you can keep secrets out of the file entirely in production.
"""

import os

# ─── CREDENTIALS ─────────────────────────────────────────────────────────────
# Anthropic (Claude) — used for listing copy generation + vision matching.
ANTHROPIC_API_KEY     = os.getenv('ANTHROPIC_API_KEY',        'sk-ant-...')

# Shopify custom app (client_credentials grant) — used to pull sales comps and
# upload images to the Shopify CDN.
SHOPIFY_STORE_URL     = os.getenv('SHOPIFY_STORE_URL',        'your-store.myshopify.com')
SHOPIFY_CLIENT_ID     = os.getenv('SHOPIFY_CLIENT_ID',        'your-client-id')
SHOPIFY_CLIENT_SECRET = os.getenv('SHOPIFY_CLIENT_SECRET',    'your-client-secret')

# ─── SHOPIFY API ─────────────────────────────────────────────────────────────
SHOPIFY_API_VERSION = '2026-04'
SHOPIFY_GRAPHQL_URL = f'https://{SHOPIFY_STORE_URL}/admin/api/{SHOPIFY_API_VERSION}/graphql.json'

# ─── PATHS ───────────────────────────────────────────────────────────────────
# Where drop folders live. Each drop is  <WORKDIR>/<drop name>/  with an
# `images/` subfolder of the shoot photos.
WORKDIR = os.path.expanduser(os.getenv('APLP_WORKDIR', '~/Desktop'))

def drop_dir(drop_name: str) -> str:
    return os.path.join(WORKDIR, drop_name)

# ─── MODELS ──────────────────────────────────────────────────────────────────
VISION_MODEL = 'claude-sonnet-4-6'   # photo grouping + listing assignment

# ─── IMAGE CONSTANTS ─────────────────────────────────────────────────────────
IMAGE_EXTS       = {'.jpg', '.jpeg', '.png', '.heic', '.heif'}
THUMBNAIL_MAX_PX = 512   # thumbnails sent to the model — small = fast + cheap
