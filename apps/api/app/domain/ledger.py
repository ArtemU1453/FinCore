from dataclasses import dataclass
from uuid import UUID


class LedgerValidationError(ValueError):
    """Raised when a financial movement violates ledger invariants."""


@dataclass(frozen=True)
class MovementDraft:
    account_id: UUID
    amount_minor: int
    currency_code: str


def calculate_balance(opening_balance_minor: int, posted_movements: list[int]) -> int:
    """Calculate an account balance using integer minor currency units only."""
    return opening_balance_minor + sum(posted_movements)


def build_transfer_movements(
    source_account_id: UUID,
    target_account_id: UUID,
    amount_minor: int,
    currency_code: str,
    source_currency: str,
    target_currency: str,
) -> tuple[MovementDraft, MovementDraft]:
    """Build the two signed account movements for an own-account transfer."""
    if source_account_id == target_account_id:
        raise LedgerValidationError("Перевод между одним и тем же счётом невозможен.")
    if amount_minor <= 0:
        raise LedgerValidationError("Сумма перевода должна быть больше нуля.")
    if source_currency != target_currency or currency_code != source_currency:
        raise LedgerValidationError(
            "Обычный перевод возможен только между счетами в одной валюте. "
            "Для разных валют используйте обмен."
        )

    return (
        MovementDraft(source_account_id, -amount_minor, currency_code),
        MovementDraft(target_account_id, amount_minor, currency_code),
    )


def validate_movement_currency(account_currency: str, movement_currency: str) -> None:
    if account_currency != movement_currency:
        raise LedgerValidationError(
            "Валюта движения должна совпадать с валютой счёта."
        )
