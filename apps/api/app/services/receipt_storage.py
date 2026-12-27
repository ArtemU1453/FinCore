import os
import re
from pathlib import Path
from uuid import uuid4


MAX_RECEIPT_UPLOAD_BYTES = 15 * 1024 * 1024

_CONTENT_TYPES = {
    "application/pdf": ".pdf",
    "image/jpeg": ".jpg",
    "image/png": ".png",
    "image/webp": ".webp",
    "image/heic": ".heic",
}


def detect_receipt_content_type(data: bytes) -> str | None:
    if data.startswith(b"%PDF-"):
        return "application/pdf"
    if data.startswith(b"\xff\xd8\xff"):
        return "image/jpeg"
    if data.startswith(b"\x89PNG\r\n\x1a\n"):
        return "image/png"
    if len(data) >= 12 and data[:4] == b"RIFF" and data[8:12] == b"WEBP":
        return "image/webp"
    if len(data) >= 12 and data[4:8] == b"ftyp":
        brand = data[8:12]
        if brand in {b"heic", b"heix", b"hevc", b"hevx", b"mif1", b"msf1"}:
            return "image/heic"
    return None


def normalize_original_filename(filename: str | None) -> str:
    candidate = (filename or "receipt").replace("\\", "/").split("/")[-1]
    candidate = re.sub(r"[\x00-\x1f\x7f]", "", candidate).strip()
    if candidate in {".", ".."}:
        candidate = "receipt"
    return candidate[:255] or "receipt"


def receipt_storage_root() -> Path:
    return Path(os.getenv("FINCORE_STORAGE_PATH", "./var/fincore-files")).resolve()


def store_receipt_file(data: bytes, content_type: str) -> tuple[str, Path]:
    extension = _CONTENT_TYPES.get(content_type)
    if extension is None:
        raise ValueError("Unsupported receipt content type.")
    root = receipt_storage_root()
    root.mkdir(mode=0o700, parents=True, exist_ok=True)
    os.chmod(root, 0o700)
    storage_key = f"{uuid4().hex}{extension}"
    destination = root / storage_key
    destination.write_bytes(data)
    os.chmod(destination, 0o600)
    return storage_key, destination


def resolve_receipt_file(storage_key: str) -> Path:
    if not re.fullmatch(r"[0-9a-f]{32}\.(pdf|jpg|png|webp|heic)", storage_key):
        raise ValueError("Invalid receipt storage key.")
    root = receipt_storage_root()
    path = (root / storage_key).resolve()
    if path.parent != root:
        raise ValueError("Invalid receipt storage path.")
    return path


def delete_receipt_file(storage_key: str) -> None:
    try:
        resolve_receipt_file(storage_key).unlink(missing_ok=True)
    except ValueError:
        return
