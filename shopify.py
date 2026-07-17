"""
Shopify Admin API helpers — auth, GraphQL, and CDN image upload.
Shared by Pass 2 (assign) and (later) enrich. This is the upload logic that
already worked in the old pipeline, cleaned up and centralized.
"""

import time
import logging
import requests
from pathlib import Path

from config import (
    SHOPIFY_STORE_URL, SHOPIFY_CLIENT_ID, SHOPIFY_CLIENT_SECRET,
    SHOPIFY_GRAPHQL_URL,
)
import imgutil

log = logging.getLogger('shopify')

FILE_POLL_TIMEOUT_S  = 60
FILE_POLL_INTERVAL_S = 3


def get_token() -> str:
    """Exchange client credentials for a short-lived Shopify access token."""
    resp = requests.post(
        f'https://{SHOPIFY_STORE_URL}/admin/oauth/access_token',
        json={'client_id': SHOPIFY_CLIENT_ID, 'client_secret': SHOPIFY_CLIENT_SECRET,
              'grant_type': 'client_credentials'},
        timeout=30,
    )
    if not resp.ok:
        raise RuntimeError(f"Shopify auth failed ({resp.status_code}): {resp.text[:300]}")
    token = resp.json().get('access_token')
    if not token:
        raise RuntimeError(f"No access_token in response: {resp.json()}")
    return token


def gql(query: str, variables: dict, token: str) -> dict:
    """Run a Shopify Admin GraphQL request; return the `data` dict."""
    resp = requests.post(
        SHOPIFY_GRAPHQL_URL,
        json={'query': query, 'variables': variables},
        headers={'X-Shopify-Access-Token': token, 'Content-Type': 'application/json'},
        timeout=90,
    )
    resp.raise_for_status()
    body = resp.json()
    if 'errors' in body:
        raise RuntimeError(f"GraphQL errors: {body['errors']}")
    return body.get('data', {})


# ─── Image upload: staged upload → fileCreate → poll for CDN URL ──────────────

_STAGED = """
mutation stagedUploadsCreate($input: [StagedUploadInput!]!) {
  stagedUploadsCreate(input: $input) {
    stagedTargets { url resourceUrl parameters { name value } }
    userErrors { field message }
  }
}"""

_FILE_CREATE = """
mutation fileCreate($files: [FileCreateInput!]!) {
  fileCreate(files: $files) {
    files { id fileStatus ... on MediaImage { image { url } } ... on GenericFile { url } }
    userErrors { field message }
  }
}"""

_FILES = """
query getFiles($ids: [ID!]!) {
  nodes(ids: $ids) {
    ... on MediaImage { id fileStatus image { url } }
    ... on GenericFile { id fileStatus url }
  }
}"""


def _staged_upload(path: Path, token: str) -> str:
    """Upload bytes to a staged target; return the resourceUrl. HEIC → JPEG."""
    suffix = path.suffix.lower()
    if suffix in ('.heic', '.heif'):
        img = imgutil.open_rgb(path)
        from io import BytesIO
        buf = BytesIO(); img.save(buf, format='JPEG', quality=95)
        file_bytes, mime, name = buf.getvalue(), 'image/jpeg', path.stem + '.jpg'
    elif suffix == '.png':
        file_bytes, mime, name = path.read_bytes(), 'image/png', path.name
    else:
        file_bytes, mime, name = path.read_bytes(), 'image/jpeg', path.name

    data = gql(_STAGED, {"input": [{
        "resource": "FILE", "filename": name, "mimeType": mime,
        "fileSize": str(len(file_bytes)), "httpMethod": "POST",
    }]}, token)
    errs = data.get('stagedUploadsCreate', {}).get('userErrors', [])
    if errs:
        raise RuntimeError(f"stagedUploadsCreate errors: {errs}")

    target = data['stagedUploadsCreate']['stagedTargets'][0]
    parts = [(p['name'], (None, p['value'])) for p in target['parameters']]
    parts.append(('file', (name, file_bytes, mime)))
    up = requests.post(target['url'], files=parts, timeout=120)
    if up.status_code not in (200, 201, 204):
        raise RuntimeError(f"Staged POST failed [{up.status_code}]: {up.text[:200]}")
    return target['resourceUrl']


def _poll_url(file_id: str, token: str):
    deadline = time.time() + FILE_POLL_TIMEOUT_S
    while time.time() < deadline:
        nodes = gql(_FILES, {"ids": [file_id]}, token).get('nodes', [])
        if nodes:
            node = nodes[0]
            st = node.get('fileStatus', '')
            if st == 'READY':
                if node.get('image'):
                    return node['image']['url']
                return node.get('url')
            if st == 'FAILED':
                return None
        time.sleep(FILE_POLL_INTERVAL_S)
    return None


def upload_image(path: Path, token: str, alt: str = '') -> str | None:
    """Full upload pipeline → CDN URL, or None on failure (logs, never raises)."""
    try:
        resource_url = _staged_upload(path, token)
        data = gql(_FILE_CREATE, {"files": [{
            "alt": alt or path.stem, "contentType": "IMAGE", "originalSource": resource_url,
        }]}, token)
        errs = data.get('fileCreate', {}).get('userErrors', [])
        if errs:
            raise RuntimeError(f"fileCreate userErrors: {errs}")
        files = data.get('fileCreate', {}).get('files', [])
        if not files:
            raise RuntimeError("fileCreate returned no files")
        f = files[0]
        if f.get('fileStatus') == 'READY':
            return (f.get('image') or {}).get('url') or f.get('url')
        return _poll_url(f.get('id'), token) if f.get('id') else None
    except Exception as e:
        log.error(f"    ❌  upload failed for {path.name}: {e}")
        return None
