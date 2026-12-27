import pytest

from app.services.receipt_ai import (
    RECEIPT_SCHEMA,
    ReceiptAIUnavailable,
    _prepare_image,
    analyze_receipt,
)


def test_receipt_schema_requires_reviewable_item_fields():
    assert RECEIPT_SCHEMA["properties"]["items"]["items"]["required"] == [
        "name",
        "quantity",
        "unit",
        "unit_price",
        "discount",
        "total",
        "category_id",
        "confidence",
    ]


def test_non_heic_image_is_passed_through():
    content = b"fake-image"
    result, content_type = _prepare_image(content, "image/jpeg")
    assert result == content
    assert content_type == "image/jpeg"



def test_analysis_requires_server_api_key(monkeypatch):
    monkeypatch.delenv("OPENAI_API_KEY", raising=False)
    with pytest.raises(ReceiptAIUnavailable):
        analyze_receipt(b"%PDF-1.7", "application/pdf", [])
