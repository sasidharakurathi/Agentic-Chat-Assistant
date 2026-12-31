"""Object storage (MinIO in dev, any S3-compatible store in prod).

``boto3`` is sync-only; every call here runs it in a worker thread via
``asyncio.to_thread`` rather than pulling in a separate async S3 client
library just for this. Uploads aren't hot-path (occasional user actions, not
per-request), so the thread-hop cost doesn't matter.
"""

from __future__ import annotations

import asyncio
from functools import lru_cache
from typing import Any

import boto3
from botocore.client import Config

from app.config import settings


def _client(endpoint: str) -> Any:
    return boto3.client(
        "s3",
        endpoint_url=endpoint,
        aws_access_key_id=settings.s3_access_key,
        aws_secret_access_key=settings.s3_secret_key,
        region_name=settings.s3_region,
        # Pinned because botocore presigns with the legacy SigV2 querystring
        # signer by default for a custom endpoint (verified: the URL comes
        # back as ?AWSAccessKeyId=...&Signature=..., not ?X-Amz-Algorithm=...).
        # MinIO happens to accept SigV2, so dev never notices — but AWS S3 has
        # retired it outside a few legacy regions, so the default would break
        # the moment this pointed at real S3. Only presigning is affected;
        # put/get/delete sign per request.
        config=Config(signature_version="s3v4", s3={"addressing_style": "path"}),
    )


@lru_cache
def get_s3_client() -> Any:
    return _client(settings.s3_endpoint)


@lru_cache
def get_s3_presign_client() -> Any:
    """A second client pinned to the *browser-reachable* endpoint.

    Inside Docker the API talks to MinIO at ``http://minio:9000``, a hostname
    only resolvable on the compose network. A presigned URL minted against it
    is handed to the user's browser, which cannot resolve ``minio`` at all.
    The host is part of the SigV4 signature, so it can't be string-rewritten
    afterwards — it has to be signed against the public endpoint from the
    start.
    """
    return _client(settings.s3_public_endpoint or settings.s3_endpoint)


async def put_object(key: str, body: bytes, content_type: str) -> None:
    await asyncio.to_thread(
        get_s3_client().put_object,
        Bucket=settings.s3_bucket,
        Key=key,
        Body=body,
        ContentType=content_type,
    )


async def delete_object(key: str) -> None:
    await asyncio.to_thread(get_s3_client().delete_object, Bucket=settings.s3_bucket, Key=key)


def _get_object_body(key: str) -> bytes:
    resp = get_s3_client().get_object(Bucket=settings.s3_bucket, Key=key)
    body: bytes = resp["Body"].read()
    return body


async def get_object(key: str) -> bytes:
    return await asyncio.to_thread(_get_object_body, key)


def _presign(key: str, expires_in: int, content_type: str, disposition: str) -> str:
    url: str = get_s3_presign_client().generate_presigned_url(
        "get_object",
        Params={
            "Bucket": settings.s3_bucket,
            "Key": key,
            # Signed into the URL, so the store answers with OUR type and
            # disposition, never the one stored with the object
            # (storage/file_types.py).
            "ResponseContentType": content_type,
            "ResponseContentDisposition": disposition,
        },
        ExpiresIn=expires_in,
    )
    return url


async def presigned_get_url(
    key: str, *, content_type: str, disposition: str, expires_in: int = 300
) -> str:
    """A short-lived URL the browser can open directly.

    Citation deep links are plain link clicks, and the SPA keeps its token in
    localStorage — a click carries no ``Authorization`` header, so an
    authenticated API route can't serve the file to a new tab. Minting a
    time-boxed presigned URL from an authenticated call is the way round that.
    Purely local HMAC signing; it never contacts the server.

    ``content_type`` and ``disposition`` are required: the link is served on
    the app's own origin, so how it is served must be the server's choice.
    """
    return await asyncio.to_thread(_presign, key, expires_in, content_type, disposition)


@lru_cache
def _probe_client() -> Any:
    """A client that gives up fast: for readiness, a slow answer is a no.
    The default one retries for over a minute, and a probe polled every few
    seconds would pile up threads doing that while storage was down."""
    return boto3.client(
        "s3",
        endpoint_url=settings.s3_endpoint,
        aws_access_key_id=settings.s3_access_key,
        aws_secret_access_key=settings.s3_secret_key,
        region_name=settings.s3_region,
        config=Config(
            signature_version="s3v4",
            s3={"addressing_style": "path"},
            connect_timeout=2,
            read_timeout=2,
            retries={"max_attempts": 1},
        ),
    )


async def probe_bucket() -> None:
    """Raise unless the configured bucket is reachable (readiness)."""
    await asyncio.to_thread(_probe_client().head_bucket, Bucket=settings.s3_bucket)


__all__ = [
    "delete_object",
    "get_object",
    "get_s3_client",
    "get_s3_presign_client",
    "presigned_get_url",
    "probe_bucket",
    "put_object",
]
