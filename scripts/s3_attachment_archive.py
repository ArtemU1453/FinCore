#!/usr/bin/env python3
"""Export and restore FinCore receipt objects from an S3-compatible bucket."""

from __future__ import annotations

import argparse
import hashlib
import os
import re
import sys
from pathlib import Path
from typing import BinaryIO

import boto3

STORAGE_KEY_PATTERN = re.compile(r"[0-9a-f]{32}\.(pdf|jpg|png|webp|heic)\Z")
CONTENT_TYPES = {
    ".pdf": "application/pdf",
    ".jpg": "image/jpeg",
    ".png": "image/png",
    ".webp": "image/webp",
    ".heic": "image/heic",
}


def create_s3_client():
    bucket = os.getenv("FINCORE_S3_BUCKET", "").strip()
    if not bucket:
        raise RuntimeError("FINCORE_S3_BUCKET is required for S3 receipt backup.")
    client = boto3.client(
        "s3",
        endpoint_url=os.getenv("FINCORE_S3_ENDPOINT_URL") or None,
        region_name=os.getenv("FINCORE_S3_REGION", "eu-central-1"),
        aws_access_key_id=os.getenv("FINCORE_S3_ACCESS_KEY") or None,
        aws_secret_access_key=os.getenv("FINCORE_S3_SECRET_KEY") or None,
    )
    return bucket, client


def _copy_and_hash(source: BinaryIO, destination: BinaryIO) -> tuple[int, str]:
    digest = hashlib.sha256()
    size = 0
    while chunk := source.read(1024 * 1024):
        destination.write(chunk)
        digest.update(chunk)
        size += len(chunk)
    return size, digest.hexdigest()


def export_s3_attachments(client, bucket: str, directory: Path) -> int:
    """Download all FinCore receipt objects, validating any stored metadata."""
    directory.mkdir(mode=0o700, parents=True, exist_ok=True)
    paginator = client.get_paginator("list_objects_v2")
    count = 0

    for page in paginator.paginate(Bucket=bucket):
        for item in page.get("Contents", []):
            key = item.get("Key", "")
            if not STORAGE_KEY_PATTERN.fullmatch(key):
                continue

            response = client.get_object(Bucket=bucket, Key=key)
            body = response["Body"]
            target = directory / key
            try:
                with target.open("xb") as output:
                    size, digest = _copy_and_hash(body, output)
            finally:
                body.close()

            expected_size = response.get("ContentLength")
            metadata = response.get("Metadata") or {}
            expected_digest = metadata.get("sha256")
            if expected_size is not None and size != expected_size:
                target.unlink(missing_ok=True)
                raise RuntimeError(f"S3 object size mismatch for {key}.")
            if expected_digest and digest != expected_digest:
                target.unlink(missing_ok=True)
                raise RuntimeError(f"S3 object SHA-256 mismatch for {key}.")
            count += 1

    return count


def import_s3_attachments(client, bucket: str, directory: Path) -> int:
    """Upload a validated archive directory without deleting existing bucket data."""
    count = 0
    for path in sorted(directory.iterdir()):
        if path.is_symlink() or not path.is_file() or not STORAGE_KEY_PATTERN.fullmatch(path.name):
            raise RuntimeError(f"Unexpected entry in receipt archive: {path.name}")

        digest = hashlib.sha256()
        size = 0
        with path.open("rb") as source:
            while chunk := source.read(1024 * 1024):
                digest.update(chunk)
                size += len(chunk)
        sha256 = digest.hexdigest()

        with path.open("rb") as body:
            client.put_object(
                Bucket=bucket,
                Key=path.name,
                Body=body,
                ContentLength=size,
                ContentType=CONTENT_TYPES[path.suffix],
                ServerSideEncryption="AES256",
                Metadata={"sha256": sha256},
            )

        head = client.head_object(Bucket=bucket, Key=path.name)
        if head.get("ContentLength") != size:
            raise RuntimeError(f"Restored S3 object size mismatch for {path.name}.")
        restored_digest = (head.get("Metadata") or {}).get("sha256")
        if restored_digest != sha256:
            raise RuntimeError(f"Restored S3 object checksum mismatch for {path.name}.")
        count += 1

    return count


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action", choices=("export", "import"))
    parser.add_argument("--directory", required=True, type=Path)
    args = parser.parse_args()

    try:
        bucket, client = create_s3_client()
        if args.action == "export":
            count = export_s3_attachments(client, bucket, args.directory)
            print(f"Downloaded {count} FinCore receipt object(s) from S3.")
        else:
            count = import_s3_attachments(client, bucket, args.directory)
            print(f"Restored {count} FinCore receipt object(s) to S3.")
    except Exception as exc:
        print(f"S3 receipt archive {args.action} failed: {exc}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
