import os
import re
from pathlib import Path
from typing import Protocol
from uuid import uuid4

import boto3

MAX_RECEIPT_UPLOAD_BYTES = 15 * 1024 * 1024

_CONTENT_TYPES = {
    "application/pdf": ".pdf",
    "image/jpeg": ".jpg",
    "image/png": ".png",
    "image/webp": ".webp",
    "image/heic": ".heic",
}
_STORAGE_KEY_PATTERN = re.compile(r"[0-9a-f]{32}\\.(pdf|jpg|png|webp|heic)")


class ReceiptStorage(Protocol):
    def put(self, key: str, data: bytes, content_type: str) -> None: ...
    def get(self, key: str) -> bytes: ...
    def delete(self, key: str) -> None: ...


class LocalReceiptStorage:
    def __init__(self, root: Path) -> None:
        self.root = root.expanduser().resolve()
        self.root.mkdir(mode=0o700, parents=True, exist_ok=True)
        os.chmod(self.root, 0o700)

    def _path(self, key: str) -> Path:
        if not _STORAGE_KEY_PATTERN.fullmatch(key):
            raise ValueError("Invalid receipt storage key.")
        path = (self.root / key).resolve()
        if path.parent != self.root:
            raise ValueError("Invalid receipt storage path.")
        return path

    def put(self, key: str, data: bytes, content_type: str) -> None:
        path = self._path(key)
        path.write_bytes(data)
        os.chmod(path, 0o600)

    def get(self, key: str) -> bytes:
        path = self._path(key)
        if not path.is_file():
            raise FileNotFoundError(key)
        return path.read_bytes()

    def delete(self, key: str) -> None:
        self._path(key).unlink(missing_ok=True)


class S3ReceiptStorage:
    def __init__(self) -> None:
        bucket = os.getenv("FINCORE_S3_BUCKET", "").strip()
        if not bucket:
            raise RuntimeError("FINCORE_S3_BUCKET is required when S3 storage is enabled.")
        self.bucket = bucket
        self.client = boto3.client(
            "s3",
            endpoint_url=os.getenv("FINCORE_S3_ENDPOINT_URL") or None,
            region_name=os.getenv("FINCORE_S3_REGION", "eu-central-1"),
            aws_access_key_id=os.getenv("FINCORE_S3_ACCESS_KEY") or None,
            aws_secret_access_key=os.getenv("FINCORE_S3_SECRET_KEY") or None,
        )

    def put(self, key: str, data: bytes, content_type: str) -> None:
        if not _STORAGE_KEY_PATTERN.fullmatch(key):
            raise ValueError("Invalid receipt storage key.")
        try:
            self.client.put_object(
                Bucket=self.bucket,
                Key=key,
                Body=data,
                ContentType=content_type,
                ServerSideEncryption="AES256",
            )
        except Exception as exc:
            raise OSError("Could not store receipt in S3.") from exc

    def get(self, key: str) -> bytes:
        if not _STORAGE_KEY_PATTERN.fullmatch(key):
            raise ValueError("Invalid receipt storage key.")
        try:
            response = self.client.get_object(Bucket=self.bucket, Key=key)
            body = response["Body"]
            try:
                return body.read()
            finally:
                body.close()
        except Exception as exc:
            raise OSError("Could not read receipt from S3.") from exc

    def delete(self, key: str) -> None:
        if not _STORAGE_KEY_PATTERN.fullmatch(key):
            raise ValueError("Invalid receipt storage key.")
        try:
            self.client.delete_object(Bucket=self.bucket, Key=key)
        except Exception as exc:
            raise OSError("Could not delete receipt from S3.") from exc


def _storage() -> ReceiptStorage:
    backend = os.getenv("FINCORE_STORAGE_BACKEND", "local").strip().lower()
    if backend == "local":
        return LocalReceiptStorage(Path(os.getenv("FINCORE_STORAGE_PATH", "./var/fincore-files")))
    if backend == "s3":
        return S3ReceiptStorage()
    raise RuntimeError("FINCORE_STORAGE_BACKEND must be 'local' or 's3'.")


def detect_receipt_content_type(data: bytes) -> str | None:
    if data.startswith(b"%PDF-"):
        return "application/pdf"
    if data.startswith(b"\\xff\\xd8\\xff"):
        return "image/jpeg"
    if data.startswith(b"\\x89PNG\\r\\n\\x1a\\n"):
        return "image/png"
    if len(data) >= 12 and data[:4] == b"RIFF" and data[8:12] == b"WEBP":
        return "image/webp"
    if len(data) >= 12 and data[4:8] == b"ftyp":
        brand = data[8:12]
        if brand in {b"heic", b"heix", b"hevc", b"hevx", b"mif1", b"msf1"}:
            return "image/heic"
    return None


def normalize_original_filename(filename: str | None) -> str:
    candidate = (filename or "receipt").replace("\\\\", "/").split("/")[-1]
    candidate = re.sub(r"[\\x00-\\x1f\\x7f]", "", candidate).strip()
    if candidate in {".", ".."}:
        candidate = "receipt"
    return candidate[:255] or "receipt"


def store_receipt_file(data: bytes, content_type: str) -> str:
    extension = _CONTENT_TYPES.get(content_type)
    if extension is None:
        raise ValueError("Unsupported receipt content type.")
    storage_key = f"{uuid4().hex}{extension}"
    _storage().put(storage_key, data, content_type)
    return storage_key


def read_receipt_file(storage_key: str) -> bytes:
    return _storage().get(storage_key)


def delete_receipt_file(storage_key: str) -> None:
    try:
        _storage().delete(storage_key)
    except (FileNotFoundError, OSError, RuntimeError, ValueError):
        return


def receipt_storage_root() -> Path:
    return Path(os.getenv("FINCORE_STORAGE_PATH", "./var/fincore-files")).resolve()


def resolve_receipt_file(storage_key: str) -> Path:
    if os.getenv("FINCORE_STORAGE_BACKEND", "local").strip().lower() != "local":
        raise ValueError("Filesystem paths are unavailable for remote receipt storage.")
    if not _STORAGE_KEY_PATTERN.fullmatch(storage_key):
        raise ValueError("Invalid receipt storage key.")
    root = receipt_storage_root()
    path = (root / storage_key).resolve()
    if path.parent != root:
        raise ValueError("Invalid receipt storage path.")
    return path
