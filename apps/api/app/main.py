from fastapi import FastAPI

app = FastAPI(
    title="FinCore API",
    version="0.1.0",
    description="Personal finance API. Financial endpoints will be added in subsequent stages.",
)


@app.get("/health", tags=["system"])
async def health() -> dict[str, str]:
    return {"status": "ok", "service": "fincore-api"}
