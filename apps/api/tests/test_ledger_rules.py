from uuid import uuid4

import pytest

from app.domain.ledger import (
    LedgerValidationError,
    build_transfer_movements,
    calculate_balance,
    validate_movement_currency,
)


def test_balance_uses_only_integer_minor_units() -> None:
    assert calculate_balance(125_000, [-1_250, 3_000, -500]) == 126_250


def test_transfer_creates_equal_and_opposite_movements() -> None:
    source = uuid4()
    target = uuid4()

    debit, credit = build_transfer_movements(
        source, target, 12_345, "BYN", "BYN", "BYN"
    )

    assert debit.amount_minor == -12_345
    assert credit.amount_minor == 12_345
    assert debit.amount_minor + credit.amount_minor == 0
    assert debit.account_id == source
    assert credit.account_id == target


@pytest.mark.parametrize(
    ("amount", "source_currency", "target_currency"),
    [
        (0, "BYN", "BYN"),
        (-1, "BYN", "BYN"),
        (100, "BYN", "EUR"),
    ],
)
def test_invalid_transfer_is_rejected(
    amount: int, source_currency: str, target_currency: str
) -> None:
    with pytest.raises(LedgerValidationError):
        build_transfer_movements(
            uuid4(),
            uuid4(),
            amount,
            "BYN",
            source_currency,
            target_currency,
        )


def test_transfer_to_same_account_is_rejected() -> None:
    account_id = uuid4()

    with pytest.raises(LedgerValidationError):
        build_transfer_movements(
            account_id, account_id, 100, "BYN", "BYN", "BYN"
        )


def test_movement_currency_must_match_account() -> None:
    with pytest.raises(LedgerValidationError):
        validate_movement_currency("BYN", "EUR")
