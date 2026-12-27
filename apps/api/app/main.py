from fastapi import FastAPI

from app.api.routes import router as finance_router

app = FastAPI(
    title="FinCore API",
    version="0.2.0",
    description=(
        "Single-owner personal finance API. "
        "Do not expose publicly until authentication is enabled."
    ),
)

app.include_router(finance_router)


@app.get("/health", tags=["system"])
async def health() -> dict[str, str]:
    return {"status": "ok", "service": "fincore-api"}
