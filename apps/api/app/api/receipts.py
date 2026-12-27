import hashlib
from datetime import datetime, timezone
from pathlib import PurePath
from urllib.parse import quote
from uuid import UUID, uuid4

from fastapi import APIRouter, Depends, File, HTTPException, UploadFile, status
from sqlalchemy import select
from sqlalchemy.orm import Session, selectinload
from starlette.responses import Response

from app.api.auth import require_auth
from app.api.deps import get_db
from app.api.schemas import (
    AttachmentRead,
    ReceiptConfirm,
    ReceiptCreate,
    ReceiptItemCreate,
    ReceiptItemRead,
    ReceiptItemUpdate,
    ReceiptRead,
)
from app.models.ledger import (
    Account,
    AccountMovement,
    Category,
    CategoryAllocation,
    Currency,
    Transaction,
)
from app.models.receipts import Attachment, Receipt, ReceiptItem
from app.services.attachment_storage import get_attachment_storage

router = APIRouter(
    prefix="/api/v1",
    tags=["receipts"],
    dependencies=[Depends(require_auth)],
)

MAX_ATTACHMENT_BYTES = 15 * 1024 * 1024
ALLOWED_SIGNATURES = (
    (b"%PDF-", "application/pdf", "pdf"),
    (b"\x89PNG\r\n\x1a\n", "image/png", "png"),
    (b"\xff\xd8\xff", "image/jpeg", "jpg"),
)


def _detect_file_type(content: bytes) -> tuple[str, str]:
    for signature, mime_type, extension in ALLOWED_SIGNATURES:
        if content.startswith(signature):
            return mime_type, extension
    raise HTTPException(
        status_code=415,
        detail="Поддерживаются только PDF, JPEG и PNG.",
    )


def _receipt_query(db: Session, receipt_id: UUID, lock: bool = False):
    statement = (
        select(Receipt)
        .options(selectinload(Receipt.items))
        .where(Receipt.id == receipt_id)
    )
    if lock:
        statement = statement.with_for_update()
    return db.scalar(statement)


def _attachment_read(item: Attachment, duplicate_of=None) -> dict[str, object]:
    return {
        "id": item.id,
        "file_name": item.file_name,
        "mime_type": item.mime_type,
        "size_bytes": item.size_bytes,
        "sha256": item.sha256,
        "upload_status": item.upload_status,
        "duplicate_of": duplicate_of,
        "created_at": item.created_at,
    }


@router.post(
    "/attachments/upload",
    response_model=AttachmentRead,
    status_code=status.HTTP_201_CREATED,
)
async def upload_attachment(
    file: UploadFile = File(...),
    db: Session = Depends(get_db),
) -> dict[str, object]:
    content = await file.read(MAX_ATTACHMENT_BYTES + 1)
    await file.close()
    if not content:
        raise HTTPException(status_code=422, detail="Файл пуст.")
    if len(content) > MAX_ATTACHMENT_BYTES:
        raise HTTPException(status_code=413, detail="Максимальный размер файла — 15 МБ.")

    mime_type, extension = _detect_file_type(content)
    digest = hashlib.sha256(content).hexdigest()
    duplicate = db.scalar(
        select(Attachment)
        .where(Attachment.sha256 == digest, Attachment.upload_status == "uploaded")
        .order_by(Attachment.created_at)
        .limit(1)
    )
    original_name = PurePath((file.filename or "receipt").replace("\\", "/")).stem
    file_name = f"{original_name[:220]}.{extension}"
    storage_key = duplicate.storage_key if duplicate else f"{uuid4().hex}.{extension}"

    if duplicate is None:
        try:
            get_attachment_storage().put(storage_key, content, mime_type)
        except (OSError, RuntimeError) as exc:
            raise HTTPException(status_code=503, detail="Не удалось сохранить документ.") from exc

    attachment = Attachment(
        storage_key=storage_key,
        file_name=file_name,
        mime_type=mime_type,
        size_bytes=len(content),
        sha256=digest,
        upload_status="uploaded",
    )
    db.add(attachment)
    db.commit()
    db.refresh(attachment)
    return _attachment_read(attachment, duplicate.id if duplicate else None)


@router.get("/attachments/{attachment_id}/download")
def download_attachment(
    attachment_id: UUID,
    db: Session = Depends(get_db),
) -> Response:
    attachment = db.get(Attachment, attachment_id)
    if attachment is None or attachment.upload_status != "uploaded":
        raise HTTPException(status_code=404, detail="Документ не найден.")
    try:
        content = get_attachment_storage().get(attachment.storage_key)
    except (FileNotFoundError, OSError, RuntimeError) as exc:
        raise HTTPException(status_code=404, detail="Файл документа недоступен.") from exc
    encoded_name = quote(attachment.file_name, safe="")
    return Response(
        content=content,
        media_type=attachment.mime_type,
        headers={
            "Content-Disposition": f"attachment; filename*=UTF-8''{encoded_name}",
            "Cache-Control": "private, no-store",
            "X-Content-Type-Options": "nosniff",
        },
    )


@router.get("/receipts", response_model=list[ReceiptRead])
def list_receipts(db: Session = Depends(get_db)) -> list[Receipt]:
    return list(
        db.scalars(
            select(Receipt)
            .options(selectinload(Receipt.items))
            .order_by(Receipt.created_at.desc())
        ).all()
    )


@router.post("/receipts", response_model=ReceiptRead, status_code=status.HTTP_201_CREATED)
def create_receipt(
    payload: ReceiptCreate,
    db: Session = Depends(get_db),
) -> Receipt:
    attachment = db.get(Attachment, payload.attachment_id)
    if attachment is None or attachment.upload_status != "uploaded":
        raise HTTPException(status_code=404, detail="Загруженный документ не найден.")
    if db.scalar(select(Receipt.id).where(Receipt.attachment_id == attachment.id)) is not None:
        raise HTTPException(status_code=409, detail="Для этого документа чек уже создан.")
    currency = db.get(Currency, payload.currency_code)
    if currency is None or not currency.is_active:
        raise HTTPException(status_code=422, detail="Валюта чека неизвестна или отключена.")
    receipt = Receipt(
        attachment_id=attachment.id,
        merchant=payload.merchant,
        receipt_date=payload.receipt_date,
        currency_code=currency.code,
        subtotal_minor=payload.subtotal_minor,
        discount_minor=payload.discount_minor,
        tax_minor=payload.tax_minor,
        total_minor=payload.total_minor,
        status="uploaded",
    )
    db.add(receipt)
    db.commit()
    return _receipt_query(db, receipt.id)


@router.get("/receipts/{receipt_id}", response_model=ReceiptRead)
def get_receipt(receipt_id: UUID, db: Session = Depends(get_db)) -> Receipt:
    receipt = _receipt_query(db, receipt_id)
    if receipt is None:
        raise HTTPException(status_code=404, detail="Чек не найден.")
    return receipt


@router.post(
    "/receipts/{receipt_id}/items",
    response_model=ReceiptItemRead,
    status_code=status.HTTP_201_CREATED,
)
def add_receipt_item(
    receipt_id: UUID,
    payload: ReceiptItemCreate,
    db: Session = Depends(get_db),
) -> ReceiptItem:
    receipt = _receipt_query(db, receipt_id)
    if receipt is None:
        raise HTTPException(status_code=404, detail="Чек не найден.")
    if receipt.status in ("posted", "rejected"):
        raise HTTPException(
            status_code=409,
            detail="Проведённый или отклонённый чек нельзя менять.",
        )
    if payload.category_id is not None:
        category = db.get(Category, payload.category_id)
        if category is None or not category.is_active or category.category_type != "expense":
            raise HTTPException(status_code=422, detail="Выберите активную категорию расходов.")
    item = ReceiptItem(
        receipt_id=receipt.id,
        name=payload.name,
        quantity=payload.quantity,
        unit=payload.unit,
        unit_price_minor=payload.unit_price_minor,
        gross_total_minor=payload.gross_total_minor,
        discount_minor=payload.discount_minor,
        final_total_minor=payload.final_total_minor,
        category_id=payload.category_id,
        review_status=payload.review_status,
    )
    receipt.status = "review_required"
    db.add(item)
    db.commit()
    db.refresh(item)
    return item


@router.patch(
    "/receipts/{receipt_id}/items/{item_id}",
    response_model=ReceiptItemRead,
)
def update_receipt_item(
    receipt_id: UUID,
    item_id: UUID,
    payload: ReceiptItemUpdate,
    db: Session = Depends(get_db),
) -> ReceiptItem:
    receipt = _receipt_query(db, receipt_id)
    if receipt is None:
        raise HTTPException(status_code=404, detail="Чек не найден.")
    if receipt.status in ("posted", "rejected"):
        raise HTTPException(
            status_code=409,
            detail="Проведённый или отклонённый чек нельзя менять.",
        )
    item = db.get(ReceiptItem, item_id)
    if item is None or item.receipt_id != receipt.id:
        raise HTTPException(status_code=404, detail="Позиция чека не найдена.")
    values = payload.model_dump(exclude_unset=True)
    if "name" in values and values["name"] is not None:
        values["name"] = values["name"].strip()
        if not values["name"]:
            raise HTTPException(status_code=422, detail="Название позиции не может быть пустым.")
    if "category_id" in values and values["category_id"] is not None:
        category = db.get(Category, values["category_id"])
        if category is None or not category.is_active or category.category_type != "expense":
            raise HTTPException(status_code=422, detail="Выберите активную категорию расходов.")
    for key, value in values.items():
        if key != "category_id" and value is None:
            raise HTTPException(status_code=422, detail=f"Поле {key} не может быть пустым.")
        setattr(item, key, value)
    if item.review_status == "approved" and item.category_id is None:
        raise HTTPException(status_code=422, detail="Для подтверждённой позиции нужна категория.")
    receipt.status = "review_required"
    db.commit()
    db.refresh(item)
    return item


@router.post("/receipts/{receipt_id}/confirm", response_model=ReceiptRead)
def confirm_receipt(
    receipt_id: UUID,
    payload: ReceiptConfirm,
    db: Session = Depends(get_db),
) -> Receipt:
    receipt = _receipt_query(db, receipt_id, lock=True)
    if receipt is None:
        raise HTTPException(status_code=404, detail="Чек не найден.")
    if receipt.status == "posted" and receipt.transaction_id is not None:
        return receipt
    if receipt.status == "rejected":
        raise HTTPException(status_code=409, detail="Отклонённый чек нельзя провести.")
    if not receipt.items:
        raise HTTPException(
            status_code=422,
            detail="Добавьте товарные позиции перед подтверждением.",
        )
    if sum(item.final_total_minor for item in receipt.items) != receipt.total_minor:
        raise HTTPException(
            status_code=422,
            detail="Сумма товарных позиций должна точно совпадать с итогом чека.",
        )
    for item in receipt.items:
        if item.category_id is None or item.review_status not in ("approved", "corrected"):
            raise HTTPException(
                status_code=422,
                detail="Проверьте каждую позицию, назначьте категорию и подтвердите её.",
            )
        category = db.get(Category, item.category_id)
        if category is None or not category.is_active or category.category_type != "expense":
            raise HTTPException(
                status_code=422,
                detail="В одной из позиций указана недоступная категория.",
            )

    account = db.get(Account, payload.account_id)
    if account is None or not account.is_active:
        raise HTTPException(status_code=404, detail="Счёт не найден или отключён.")
    if account.currency_code != receipt.currency_code:
        raise HTTPException(status_code=422, detail="Валюта чека не совпадает с валютой счёта.")

    transaction = Transaction(
        transaction_type="expense",
        status="posted",
        occurred_at=payload.occurred_at,
        local_date=payload.local_date,
        time_zone=payload.time_zone,
        description=f"Чек: {receipt.merchant}" if receipt.merchant else "Покупка по чеку",
        source="receipt",
        posted_at=datetime.now(timezone.utc),
    )
    transaction.movements = [
        AccountMovement(
            account_id=account.id,
            amount_minor=-receipt.total_minor,
            currency_code=receipt.currency_code,
        )
    ]
    transaction.allocations = [
        CategoryAllocation(
            category_id=item.category_id,
            direction="expense",
            amount_minor=item.final_total_minor,
            currency_code=receipt.currency_code,
        )
        for item in receipt.items
    ]
    db.add(transaction)
    db.flush()
    receipt.transaction_id = transaction.id
    receipt.status = "posted"
    db.commit()
    return _receipt_query(db, receipt.id)


@router.post("/receipts/{receipt_id}/reject", response_model=ReceiptRead)
def reject_receipt(receipt_id: UUID, db: Session = Depends(get_db)) -> Receipt:
    receipt = _receipt_query(db, receipt_id)
    if receipt is None:
        raise HTTPException(status_code=404, detail="Чек не найден.")
    if receipt.status == "posted":
        raise HTTPException(status_code=409, detail="Проведённый чек нельзя отклонить.")
    receipt.status = "rejected"
    db.commit()
    return _receipt_query(db, receipt.id)
