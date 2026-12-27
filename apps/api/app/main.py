from fastapi import FastAPI

from app.api.auth import router as auth_router
from app.api.passkeys import router as passkeys_router
from app.api.routes import router as finance_router
from app.api.receipts import router as receipts_router

app = FastAPI(
    title="FinCore API",
    version="0.3.0",
    description=(
        "Single-owner personal finance API. "
        "Single-owner personal finance API with password-protected sessions."
    ),
)

app.include_router(auth_router)
app.include_router(passkeys_router)
app.include_router(finance_router)
app.include_router(receipts_router)


@app.get("/health", tags=["system"])
async def health() -> dict[str, str]:
    return {"status": "ok", "service": "fincore-api"}
