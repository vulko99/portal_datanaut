"""
Upload and download of backups to S3-compatible object storage
(AWS S3, Backblaze B2, Cloudflare R2, Hetzner, Wasabi, ...), using AWS
Signature Version 4 over plain HTTPS – no extra library needed.

Settings (.env):
    BACKUP_S3_ENDPOINT    e.g. https://s3.eu-central-003.backblazeb2.com
    BACKUP_S3_REGION      e.g. eu-central-003   (Cloudflare R2: auto)
    BACKUP_S3_BUCKET      e.g. datanaut-backups
    BACKUP_S3_ACCESS_KEY
    BACKUP_S3_SECRET_KEY
"""
from __future__ import annotations

import hashlib
import hmac
from datetime import datetime, timezone
from urllib.parse import quote, urlparse

import requests
from django.conf import settings


def configured() -> bool:
    return all(getattr(settings, name, "") for name in (
        "BACKUP_S3_ENDPOINT", "BACKUP_S3_BUCKET", "BACKUP_S3_ACCESS_KEY", "BACKUP_S3_SECRET_KEY",
    ))


def _sign(key: bytes, msg: str) -> bytes:
    return hmac.new(key, msg.encode("utf-8"), hashlib.sha256).digest()


def _request(method: str, key: str, body: bytes = b"") -> requests.Response:
    endpoint = settings.BACKUP_S3_ENDPOINT.rstrip("/")
    region = getattr(settings, "BACKUP_S3_REGION", "") or "us-east-1"
    bucket = settings.BACKUP_S3_BUCKET
    host = urlparse(endpoint).netloc
    now = datetime.now(timezone.utc)
    amz_date = now.strftime("%Y%m%dT%H%M%SZ")
    datestamp = now.strftime("%Y%m%d")
    payload_hash = hashlib.sha256(body).hexdigest()
    canonical_uri = f"/{quote(bucket)}/{quote(key, safe='/-_.~')}"
    canonical_headers = f"host:{host}\nx-amz-content-sha256:{payload_hash}\nx-amz-date:{amz_date}\n"
    signed_headers = "host;x-amz-content-sha256;x-amz-date"
    canonical_request = "\n".join([method, canonical_uri, "", canonical_headers, signed_headers, payload_hash])
    scope = f"{datestamp}/{region}/s3/aws4_request"
    string_to_sign = "\n".join([
        "AWS4-HMAC-SHA256", amz_date, scope, hashlib.sha256(canonical_request.encode()).hexdigest(),
    ])
    k = _sign(("AWS4" + settings.BACKUP_S3_SECRET_KEY).encode(), datestamp)
    k = _sign(k, region)
    k = _sign(k, "s3")
    k = _sign(k, "aws4_request")
    signature = hmac.new(k, string_to_sign.encode(), hashlib.sha256).hexdigest()
    headers = {
        "x-amz-date": amz_date,
        "x-amz-content-sha256": payload_hash,
        "Authorization": (
            f"AWS4-HMAC-SHA256 Credential={settings.BACKUP_S3_ACCESS_KEY}/{scope}, "
            f"SignedHeaders={signed_headers}, Signature={signature}"
        ),
    }
    return requests.request(method, endpoint + canonical_uri, data=body or None, headers=headers, timeout=120)


def upload(key: str, body: bytes) -> None:
    r = _request("PUT", key, body)
    if r.status_code >= 300:
        raise RuntimeError(f"Off-site upload failed: HTTP {r.status_code} {r.text[:300]}")


def download(key: str) -> bytes:
    r = _request("GET", key)
    if r.status_code >= 300:
        raise RuntimeError(f"Off-site download failed: HTTP {r.status_code} {r.text[:300]}")
    return r.content
