from __future__ import annotations

import base64
import io
import json
import os
from dataclasses import dataclass
from typing import Any

from openai import OpenAI
from openai import OpenAIError

SYSTEM_PROMPT = """Ты модуль извлечения данных из кассовых чеков FinCore.
Извлекай только то, что действительно видно в документе. Не додумывай отсутствующие значения.
Денежные значения возвращай десятичными строками в валюте чека, без символов валюты.
Для каждой товарной позиции выбери наиболее подходящую категорию ТОЛЬКО из переданного списка
категорий расходов и верни её UUID. Если соответствие неуверенное, верни null.
Не включай способы оплаты, сдачу, промежуточные итоги и рекламные строки как товары.
Скидку указывай положительным числом. total — итог строки после скидки.
Если документ не является чеком или данные не читаются, верни пустые поля и объяснение в warnings.
Не считай итог чека суммой позиций, если это не подтверждается документом.
Уверенность confidence — число от 0 до 1, отражающее качество распознавания конкретной позиции.
"""

RECEIPT_SCHEMA: dict[str, Any] = {
    "type": "object",
    "additionalProperties": False,
    "properties": {
        "merchant_name": {"type": ["string", "null"]},
        "purchase_date": {"type": ["string", "null"]},
        "purchase_time": {"type": ["string", "null"]},
        "currency_code": {"type": ["string", "null"]},
        "total": {"type": ["string", "null"]},
        "items": {
            "type": "array",
            "items": {
                "type": "object",
                "additionalProperties": False,
                "properties": {
                    "name": {"type": "string"},
                    "quantity": {"type": "string"},
                    "unit": {"type": ["string", "null"]},
                    "unit_price": {"type": ["string", "null"]},
                    "discount": {"type": ["string", "null"]},
                    "total": {"type": ["string", "null"]},
                    "category_id": {"type": ["string", "null"]},
                    "confidence": {"type": "number"},
                },
                "required": [
                    "name", "quantity", "unit", "unit_price", "discount",
                    "total", "category_id", "confidence",
                ],
            },
        },
        "warnings": {"type": "array", "items": {"type": "string"}},
    },
    "required": [
        "merchant_name", "purchase_date", "purchase_time", "currency_code",
        "total", "items", "warnings",
    ],
}


class ReceiptAIUnavailable(RuntimeError):
    pass


class ReceiptAIError(RuntimeError):
    pass


@dataclass(frozen=True)
class ReceiptAIResult:
    data: dict[str, Any]
    model: str
    response_id: str | None


def _prepare_image(data: bytes, content_type: str) -> tuple[bytes, str]:
    if content_type != "image/heic":
        return data, content_type
    try:
        from PIL import Image
        from pillow_heif import register_heif_opener

        register_heif_opener()
        with Image.open(io.BytesIO(data)) as image:
            image = image.convert("RGB")
            output = io.BytesIO()
            image.save(output, format="JPEG", quality=94)
            return output.getvalue(), "image/jpeg"
    except Exception as exc:
        raise ReceiptAIError("Не удалось преобразовать HEIC для распознавания.") from exc


def analyze_receipt(
    data: bytes,
    content_type: str,
    categories: list[dict[str, str]],
) -> ReceiptAIResult:
    api_key = os.getenv("OPENAI_API_KEY", "").strip()
    if not api_key:
        raise ReceiptAIUnavailable("На сервере не настроен OPENAI_API_KEY.")

    model = os.getenv("FINCORE_OPENAI_MODEL", "gpt-4o-mini").strip()
    client = OpenAI(api_key=api_key, timeout=90.0, max_retries=1)
    category_context = json.dumps(categories, ensure_ascii=False)
    prompt = (
        "Проанализируй приложенный кассовый чек. Категории расходов FinCore (UUID и название): "
        f"{category_context}. Верни данные строго по JSON Schema. "
        "Все суммы должны быть в валюте чека. Не угадывай валюту, дату, количество или цены."
    )

    if content_type == "application/pdf":
        file_extension = "pdf"
        file_data = f"data:application/pdf;base64,{base64.b64encode(data).decode('ascii')}"
        document_part = {
            "type": "input_file",
            "filename": f"receipt.{file_extension}",
            "file_data": file_data,
            "detail": "high",
        }
    else:
        image_data, image_type = _prepare_image(data, content_type)
        encoded = base64.b64encode(image_data).decode("ascii")
        document_part = {
            "type": "input_image",
            "image_url": f"data:{image_type};base64,{encoded}",
            "detail": "high",
        }

    try:
        response = client.responses.create(
            model=model,
            store=False,
            instructions=SYSTEM_PROMPT,
            input=[
                {
                    "role": "user",
                    "content": [
                        {"type": "input_text", "text": prompt},
                        document_part,
                    ],
                }
            ],
            text={
                "format": {
                    "type": "json_schema",
                    "name": "fincore_receipt",
                    "strict": True,
                    "schema": RECEIPT_SCHEMA,
                }
            },
        )
    except OpenAIError as exc:
        raise ReceiptAIError("Сервис распознавания временно недоступен.") from exc

    output_text = getattr(response, "output_text", None)
    if not output_text:
        raise ReceiptAIError("AI не вернул распознанные данные.")
    try:
        parsed = json.loads(output_text)
    except (TypeError, json.JSONDecodeError) as exc:
        raise ReceiptAIError("AI вернул данные в неверном формате.") from exc
    return ReceiptAIResult(
        data=parsed,
        model=model,
        response_id=getattr(response, "id", None),
    )
