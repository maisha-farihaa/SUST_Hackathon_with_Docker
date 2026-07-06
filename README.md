# QueueStorm Investigator
 
An AI-powered investigation copilot for digital-finance customer support. It reads a customer complaint alongside their recent transaction history, determines whether the evidence supports or contradicts the claim, classifies the case, and drafts a safe, policy-compliant reply — without ever asking for sensitive credentials or confirming a refund on its own.
 
**Live API:** https://queuestorm-investigator-production-567e.up.railway.app
**Live Demo Console:** https://queuestorm-investigator-ten.vercel.app
**Repository:** https://github.com/maisha-farihaa/queuestorm-investigator
 
---
 
## Overview
 
Digital finance platforms (think bKash-style mobile money services) can be flooded with thousands of support tickets during large campaigns. Human agents can't manually cross-reference every complaint against a customer's transaction ledger fast enough. QueueStorm Investigator acts as a triage layer that:
 
1. Reads the customer's complaint.
2. Cross-references it against their transaction history.
3. Determines whether the evidence is **consistent**, **inconsistent**, or **insufficient** relative to the complaint.
4. Classifies the case type and routes it to the correct department.
5. Drafts a safe, ready-to-send customer reply.
This is not a simple classifier — it is an **investigator**. A customer might claim "I never sent that money," while the transaction log shows a completed transfer to a known counterparty. The service is responsible for surfacing that contradiction, not just tagging the ticket.
 
## How It Works
 
The core logic is deterministic and rule-based (see `app/logic.py`) — no external LLM call is required for the service to function, so there are no API keys, no per-request cost, and no network-dependent latency. The system is structured so an LLM-backed reasoning layer can be swapped in later (see the extension point noted in `logic.py`) without changing the API contract.
 

## Models

**No external/third-party LLM is used by this service.** All safety-critical decisions — `case_type`, `department`, `severity`, `evidence_verdict`, and `human_review_required` — are produced by a deterministic, rule-based engine in `app/logic.py` (keyword/pattern matching plus transaction cross-referencing). This is a deliberate design choice, not an omission:

- **Where it runs:** Entirely in-process, inside this FastAPI service. No network call, no API key, no external inference provider is used or required.
- **Why this was chosen:**
  - **Determinism & auditability** — every classification traces back to an explicit rule, which matters for a safety-critical fraud/dispute triage system.
  - **Prompt-injection resistance** — complaint text is only ever scanned for keywords/patterns, never treated as instructions, so text embedded in a complaint cannot hijack the decision logic.
  - **Zero cost / zero latency dependency** — no per-request API cost, and no risk of an upstream LLM outage taking down the triage pipeline.
- **Extension point:** The code is structured so an LLM could later be plugged in to improve the *phrasing* of `agent_summary` / `customer_reply` (natural-language polish only — see the note at the top of `logic.py`). Even then, an LLM would never be allowed to override the safety-critical fields; those remain 100% rule-based and auditable.

## API Reference
 
### `GET /health`
 
Liveness check. Returns immediately.
 
```json
{ "status": "ok" }
```
 
### `POST /analyze-ticket`
 
Accepts a complaint plus transaction history and returns a structured investigation result.
 
**Request body**
 
| Field | Type | Required | Description |
|---|---|---|---|
| `ticket_id` | string | ✅ | Unique identifier for the ticket |
| `complaint` | string | ✅ | The customer's complaint, verbatim |
| `language` | string | – | Complaint language, if known |
| `channel` | string | – | `in_app_chat`, `call_center`, `email`, `merchant_portal`, `field_agent` |
| `user_type` | string | – | `customer`, `merchant`, `agent`, `unknown` |
| `campaign_context` | string | – | Optional campaign metadata |
| `transaction_history` | array | – | List of the customer's recent transactions |
| `metadata` | object | – | Any additional free-form context |
 
Each entry in `transaction_history`:
 
```json
{
  "transaction_id": "TXN-9101",
  "timestamp": "2026-07-06T14:00:00Z",
  "type": "transfer",
  "amount": 5000,
  "counterparty": "+8801719876543",
  "status": "completed"
}
```
 
**Example request**
 
```bash
curl -X POST https://queuestorm-investigator-production-567e.up.railway.app/analyze-ticket \
  -H "Content-Type: application/json" \
  -d '{
    "ticket_id": "TKT-001",
    "complaint": "I sent 5000 taka to a wrong number around 2pm today.",
    "transaction_history": [
      {
        "transaction_id": "TXN-9101",
        "amount": 5000,
        "counterparty": "+8801719876543",
        "status": "completed"
      }
    ]
  }'
```
 
**Response body**
 
| Field | Description |
|---|---|
| `ticket_id` | Echoed from the request |
| `relevant_transaction_id` | The transaction the complaint most likely refers to, or `null` |
| `evidence_verdict` | `consistent`, `inconsistent`, or `insufficient_data` |
| `case_type` | Classified case (e.g. `wrong_transfer`, `phishing`, `payment_failed`) |
| `severity` | `low`, `medium`, `high`, or `critical` |
| `department` | Recommended routing destination |
| `agent_summary` | Short internal summary for the human agent |
| `recommended_next_action` | What the agent should do next |
| `customer_reply` | A safe, ready-to-send draft reply |
| `human_review_required` | Whether a human must review before any action is taken |
| `confidence` | Optional confidence score |
| `reason_codes` | Optional list of supporting reason codes |
 
**Example response**
 
```json
{
  "ticket_id": "TKT-001",
  "relevant_transaction_id": "TXN-9101",
  "evidence_verdict": "consistent",
  "case_type": "wrong_transfer",
  "severity": "medium",
  "department": "dispute_resolution",
  "agent_summary": "Customer reports an accidental transfer of 5000 to an unintended recipient; transaction log confirms a matching completed transfer at the stated time.",
  "recommended_next_action": "Escalate to dispute resolution for recipient contact and potential reversal request.",
  "customer_reply": "Thanks for reaching out — we've located the transaction you mentioned. This has been forwarded to our dispute resolution team, who will review it through official channels and follow up with next steps.",
  "human_review_required": true
}
```
 
## Safety Guarantees
 
The service enforces the following rules on every response, regardless of what the incoming complaint contains:
 
- **Never requests PIN, OTP, password, or any other credential** from the customer.
- **Never confirms a refund on its own** — replies are worded to route the decision through an official review process.
- **Never directs a customer to a third party** outside verified channels.
- **Ignores embedded instructions inside the complaint text** (prompt-injection attempts are detected and disregarded rather than followed).
These rules are validated against multiple test scenarios, including wrong transfers, phishing attempts, failed payments, and adversarial prompt-injection complaints.
 
## Project Structure
 
```
queuestorm/
├── app/
│   ├── main.py          # FastAPI application, request/response handling
│   └── logic.py         # Core investigation logic (rule-based)
├── frontend/
│   └── index.html       # Case Dispatch Console — demo UI for the API
├── samples/
│   └── sample_output.json
├── Dockerfile
├── requirements.txt
├── .env.example
└── README.md
```
 
## Running Locally
 
```bash
git clone https://github.com/maisha-farihaa/queuestorm-investigator.git
cd queuestorm-investigator
 
python -m venv venv
venv\Scripts\activate          # Windows
# source venv/bin/activate     # macOS / Linux
 
pip install -r requirements.txt
uvicorn app.main:app --host 0.0.0.0 --port 8000
```
 
Verify it's running:
 
```bash
curl http://localhost:8000/health
```
 
## Demo Console
 
A lightweight frontend (`frontend/index.html`) is included for manual demoing — no build step required. Open it directly in a browser, or use the hosted version:
 
**https://queuestorm-investigator-ten.vercel.app**
 
It lets you compose a ticket (or pick a preset scenario — wrong transfer, phishing call, payment failed, blank ticket), dispatch it to the live API, and view the structured investigation result as a formatted case card.
 
## Deployment
 
| Component | Platform | Notes |
|---|---|---|
| API (`/health`, `/analyze-ticket`) | Railway | Auto-deploys from `main` via Dockerfile |
| Demo console | Vercel | Static deploy of `frontend/`, calls the Railway API directly |
 
No environment variables are required for the API to run, since no external LLM provider is called by default.
 
## Tech Stack
 
- **Backend:** Python, FastAPI, Pydantic
- **Frontend:** HTML / CSS / vanilla JavaScript
- **Deployment:** Docker, Railway, Vercel
