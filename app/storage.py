"""The project folder's actual file bytes live in Railway's S3-compatible object
storage, never in Postgres — team_files (migrations/0014) holds only metadata (filename,
content type, size, the storage key). Keeps the database free of binary blobs and gives
file access its own, independent scaling/retention path.

Storage keys are opaque (a fresh uuid4, not the student's filename) so a predictable or
guessable key can never be used to fetch another team's file — access control lives
entirely in the app layer (ownership-checked against team_files before ever touching the
bucket), not in the bucket's own naming.
"""

from __future__ import annotations

import asyncio
import uuid

import boto3

from app.config import get_settings

_client = None


def get_client():
    global _client
    if _client is None:
        settings = get_settings()
        _client = boto3.client(
            "s3",
            endpoint_url=settings.aws_endpoint_url,
            aws_access_key_id=settings.aws_access_key_id,
            aws_secret_access_key=settings.aws_secret_access_key,
            region_name=settings.aws_default_region,
        )
    return _client


def new_storage_key() -> str:
    return str(uuid.uuid4())


def _upload_bytes_sync(storage_key: str, data: bytes, content_type: str) -> None:
    settings = get_settings()
    get_client().put_object(
        Bucket=settings.aws_s3_bucket_name,
        Key=storage_key,
        Body=data,
        ContentType=content_type,
    )


def _download_bytes_sync(storage_key: str) -> bytes:
    settings = get_settings()
    response = get_client().get_object(Bucket=settings.aws_s3_bucket_name, Key=storage_key)
    return response["Body"].read()


def _delete_object_sync(storage_key: str) -> None:
    settings = get_settings()
    get_client().delete_object(Bucket=settings.aws_s3_bucket_name, Key=storage_key)


# boto3 is synchronous — every call is offloaded via asyncio.to_thread so a bucket round
# trip never blocks the event loop for every other team's concurrent request, same
# reasoning as app/notifications.py's SMTP send.
async def upload_bytes(storage_key: str, data: bytes, content_type: str) -> None:
    await asyncio.to_thread(_upload_bytes_sync, storage_key, data, content_type)


async def download_bytes(storage_key: str) -> bytes:
    return await asyncio.to_thread(_download_bytes_sync, storage_key)


async def delete_object(storage_key: str) -> None:
    await asyncio.to_thread(_delete_object_sync, storage_key)
