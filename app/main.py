"""
QueueStorm Investigator - API Service
--------------------------------------
Exposes:
  GET  /health          -> {"status": "ok"}
  POST /analyze-ticket   -> structured investigation result (see logic.py)
"""

from fastapi import FastAPI, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse
from pydantic import BaseModel, Field, ValidationError
from typing import Optional, List

from .logic import analyze_ticket

app = FastAPI(title="QueueStorm Investigator")

app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_methods=["*"],
    allow_headers=["*"],
)


# ---------------------------------------------------------------------------
# Request schema (Section 5 of the problem statement)
# ---------------------------------------------------------------------------

class TransactionEntry(BaseModel):
    transaction_id: str
    timestamp: Optional[str] = None
    type: Optional[str] = None
    amount: Optional[float] = None
    counterparty: Optional[str] = None
    status: Optional[str] = None


class TicketRequest(BaseModel):
    ticket_id: str
    complaint: str
    language: Optional[str] = None
    channel: Optional[str] = None
    user_type: Optional[str] = None
    campaign_context: Optional[str] = None
    transaction_history: Optional[List[TransactionEntry]] = Field(default_factory=list)
    metadata: Optional[dict] = None


@app.get("/health")
async def health():
    return {"status": "ok"}


@app.post("/analyze-ticket")
async def analyze_ticket_endpoint(request: Request):
    # Manually parse first so we control 400 vs 422 behaviour precisely,
    # per Section 4.1 of the problem statement.
    try:
        raw_body = await request.json()
    except Exception:
        return JSONResponse(status_code=400, content={"error": "Malformed JSON body."})

    if not isinstance(raw_body, dict):
        return JSONResponse(status_code=400, content={"error": "Request body must be a JSON object."})

    if "ticket_id" not in raw_body or "complaint" not in raw_body:
        return JSONResponse(
            status_code=400,
            content={"error": "Missing required field(s): 'ticket_id' and/or 'complaint'."},
        )

    # Semantic validation: empty complaint -> 422
    if not str(raw_body.get("complaint", "")).strip():
        return JSONResponse(status_code=422, content={"error": "Field 'complaint' must not be empty."})

    try:
        parsed = TicketRequest(**raw_body)
    except ValidationError as e:
        return JSONResponse(status_code=422, content={"error": "Schema validation failed.", "details": e.errors()})

    try:
        payload = parsed.model_dump()
        payload["transaction_history"] = [
            txn.model_dump() if hasattr(txn, "model_dump") else txn
            for txn in (parsed.transaction_history or [])
        ]
        result = analyze_ticket(payload)
        return JSONResponse(status_code=200, content=result)
    except Exception:
        # Never leak stack traces or internals.
        return JSONResponse(status_code=500, content={"error": "Internal error while analyzing ticket."})