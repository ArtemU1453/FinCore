import logging

from app.db.session import SessionLocal
from app.services.exchange_rates import NBRBRateProviderError, sync_nbrb_rates


def main() -> int:
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    try:
        with SessionLocal() as db:
            summary = sync_nbrb_rates(db)
    except NBRBRateProviderError as exc:
        logging.error("%s", exc)
        return 1

    logging.info(
        "NBRB rates sync completed: received=%s inserted=%s updated=%s skipped=%s latest=%s",
        summary.received,
        summary.inserted,
        summary.updated,
        summary.skipped,
        summary.latest_rate_date,
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
