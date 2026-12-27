from decimal import Decimal

from app.services.receipt_ai import RECEIPT_SCHEMA, _prepare_image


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
