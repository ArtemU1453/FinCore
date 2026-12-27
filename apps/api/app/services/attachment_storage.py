import os
from pathlib import Path
from typing import Protocol

import boto3


class AttachmentStorage(Protocol):
    def put(self, key: str, content: bytes, content_type: str) -> None: ...
    def get(self, key: str) -> bytes: ...


class LocalAttachmentStorage:
    def __init__(self, root: str) -> None:
        self.root = Path(root).expanduser().resolve()
        self.root.mkdir(parents=True, exist_ok=True)

    def put(self, key: str, content: bytes, content_type: str) -> None:
        path = (self.root / key).resolve()
        if self.root not in path.parents:
            raise ValueError("Invalid storage key.")
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(content)

    def get(self, key: str) -> bytes:
        path = (self.root / key).resolve()
        if self.root not in path.parents or not path.is_file():
            raise FileNotFoundError(key)
        return path.read_bytes()


class S3AttachmentStorage:
    def __init__(self) -> None:
        bucket = os.getenv("FINCORE_S3_BUCKET")
        if not bucket:
            raise RuntimeError("FINCORE_S3_BUCKET is required for S3 storage.")
        self.bucket = bucket
        self.client = boto3.client(
            "s3",
            endpoint_url=os.getenv("FINCORE_S3_ENDPOINT_URL") or None,
            region_name=os.getenv("FINCORE_S3_REGION", "eu-central-1"),
            aws_access_key_id=os.getenv("FINCORE_S3_ACCESS_KEY") or None,
            aws_secret_access_key=os.getenv("FINCORE_S3_SECRET_KEY") or None,
        )

    def put(self, key: str, content: bytes, content_type: str) -> None:
        self.client.put_object(
            Bucket=self.bucket,
            Key=key,
            Body=content,
            ContentType=content_type,
            ServerSideEncryption="AES256",
        )

    def get(self, key: str) -> bytes:
        response = self.client.get_object(Bucket=self.bucket, Key=key)
        return response["Body"].read()


def get_attachment_storage() -> AttachmentStorage:
    backend = os.getenv("FINCORE_STORAGE_BACKEND", "local").lower()
    if backend == "s3":
        return S3AttachmentStorage()
    if backend != "local":
        raise RuntimeError("FINCORE_STORAGE_BACKEND must be 'local' or 's3'.")
    return LocalAttachmentStorage(os.getenv("FINCORE_STORAGE_ROOT", "./var/attachments"))
