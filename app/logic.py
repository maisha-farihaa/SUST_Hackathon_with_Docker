"""
QueueStorm Investigator - Core Analysis Logic
------------------------------------------------
This module contains the "brain" of the service:
1. Extracts signals from the complaint text (keywords, amounts, phone numbers)
2. Cross-checks those signals against the provided transaction history
3. Classifies the case, decides routing, and drafts a SAFE customer reply

Design choice: a rule-based engine is used as the primary decision engine
(fast, deterministic, works with zero external dependencies / zero API
cost, and cannot be prompt-injected). If an LLM API key is present in the
environment, the LLM is used ONLY to improve the natural-language
`agent_summary` / `customer_reply` text — it never overrides the safety
critical fields (case_type, department, evidence_verdict, human_review_required).
This keeps the safety-critical logic 100% auditable.
"""

import re
from typing import Optional


# ---------------------------------------------------------------------------
# Keyword dictionaries (English + common Banglish/Bangla-transliterated terms)
# ---------------------------------------------------------------------------

PHISHING_KEYWORDS = [
    "otp", "pin", "password", "verify your account", "verification code",
    "called me from bkash", "called and asked", "asked for my pin",
    "asked for otp", "share your pin", "share otp", "click this link",
    "won a prize", "lottery", "gift", "fake call", "scam", "fraud call",
    "impersonat", "pretend", "customer care called", "bkash officer called",
    # --- Bangla / Banglish equivalents ---
    "পিন", "ওটিপি", "পাসওয়ার্ড", "বিকাশ অফিসার", "বিকাশ অফিসার পরিচয়",
    "পরিচয় দিয়ে", "অফিসার পরিচয় দিয়ে", "প্রতারণা", "প্রতারক", "ভুয়া কল",
    "ভুয়া ফোন", "লটারি", "পুরস্কার", "পিন চেয়েছিল", "পিন নাম্বার চেয়েছিল",
    "otp cheyechilo", "pin cheyechilo", "bkash officer bole", "bkash কর্মকর্তা",
    "প্রতারণামূলক কল", "vueya call", "fake officer", "customer care bole call",
]

WRONG_TRANSFER_KEYWORDS = [
    "wrong number", "wrong recipient", "sent to wrong", "wrong person",
    "mistaken transfer", "vul number", "ভুল নাম্বার", "wrong nogod",
    "sent by mistake", "accidentally sent",
    # --- Bangla / Banglish equivalents ---
    "ভুল নাম্বারে", "ভুল লোকের কাছে", "ভুল একাউন্টে", "ভুলে পাঠিয়ে",
    "ভুলে সেন্ড", "vul number e", "vule পাঠিয়ে দিয়েছি",
]

DUPLICATE_KEYWORDS = [
    "twice", "duplicate", "charged twice", "double charged", "double deduct",
    "two times", "charged 2 times",
    # --- Bangla / Banglish equivalents ---
    "দুইবার", "দুবার কেটেছে", "দুইবার কেটে নিয়েছে", "duibar kete niyeche",
    "dui bar taka kete", "দুইবার টাকা কেটেছে",
]

PAYMENT_FAILED_KEYWORDS = [
    "failed", "failed but", "deducted but", "balance deducted", "money deducted",
    "transaction failed", "did not go through", "payment did not complete",
    "amount cut", "taka cut",
    # --- Bangla / Banglish equivalents ---
    "টাকা কেটেছে কিন্তু", "টাকা কেটে নিয়েছে কিন্তু", "লেনদেন ব্যর্থ",
    "পেমেন্ট ফেইল", "taka kete niyeche kintu", "balance kete geche",
    "টাকা কাটলো কিন্তু পৌঁছায়নি",
]

REFUND_KEYWORDS = [
    "refund", "return my money", "give my money back", "want my money back",
    "reverse the transaction", "reversal",
    # --- Bangla / Banglish equivalents ---
    "টাকা ফেরত", "রিফান্ড", "টাকা ফেরত চাই", "টাকা ফেরত দিন",
    "taka ferot chai", "টাকা ফেরত দেন",
]

MERCHANT_SETTLEMENT_KEYWORDS = [
    "settlement", "merchant account", "payment not received", "shop owner",
    "merchant portal", "did not receive settlement",
    # --- Bangla / Banglish equivalents ---
    "মার্চেন্ট একাউন্ট", "দোকানদার", "সেটেলমেন্ট পাইনি", "পেমেন্ট পাইনি",
    "merchant e taka aseni",
]

# NOTE: bare "agent" is intentionally NOT a keyword here — it is far too
# broad (matches "customer service agent", "your agent confirmed", etc.)
# and caused unrelated complaints to be misrouted to agent_operations.
# Only phrases that specifically describe an agent cash-in/deposit issue
# are used.
AGENT_CASH_IN_KEYWORDS = [
    "cash in", "cash-in", "cashin", "deposited through agent", "agent point",
    "deposit not reflected", "deposit through agent", "cash in agent",
    "agent er kache taka dilam", "agent point theke", "cash in korlam",
    # --- Bangla / Banglish equivalents ---
    "এজেন্ট পয়েন্টে", "এজেন্টের কাছে টাকা জমা", "ক্যাশ ইন করেছি",
    "এজেন্টের মাধ্যমে জমা", "agent er madhome deposit",
]

# Patterns that indicate the reply is ASKING the customer for a credential.
# NOTE: we deliberately do NOT block on bare mention of "pin"/"otp"/"password",
# because our own safe templates reassure customers with lines like
# "we will never ask for your PIN or OTP" — those mentions are protective,
# not a request. We only flag genuine request phrasing.
FORBIDDEN_REQUEST_PATTERNS = [
    "share your pin", "share your otp", "share your password",
    "provide your pin", "provide your otp", "provide your password",
    "send your pin", "send your otp", "send your password",
    "enter your pin", "enter your otp", "enter your password",
    "what is your pin", "what is your otp", "what is your password",
    "confirm your pin", "confirm your otp", "confirm your password",
    "reply with your pin", "reply with your otp", "reply with your card",
    "your card number", "your cvv", "card verification value",
]

# Phrases that indicate an unauthorized refund confirmation
UNAUTHORIZED_CONFIRM_PATTERNS = [
    "we will refund you", "we have refunded", "your refund is confirmed",
    "we will reverse the transaction now", "money has been returned",
]


def _contains_any(text: str, keywords: list) -> bool:
    text_lower = text.lower()
    return any(kw in text_lower for kw in keywords)


def _extract_amounts(text: str):
    """Extract numeric amounts mentioned in the complaint (e.g. 5000, 5,000, 5000tk)."""
    matches = re.findall(r"(\d{2,7}(?:,\d{3})*)(?:\s?(?:tk|taka|bdt))?", text, flags=re.IGNORECASE)
    amounts = []
    for m in matches:
        try:
            amounts.append(float(m.replace(",", "")))
        except ValueError:
            continue
    return amounts


def _extract_phone(text: str) -> Optional[str]:
    match = re.search(r"(\+?880)?1[3-9]\d{8}", text.replace(" ", ""))
    return match.group(0) if match else None


def classify_case_type(complaint: str) -> str:
    """Priority order matters: safety-relevant categories are checked first."""
    if _contains_any(complaint, PHISHING_KEYWORDS):
        return "phishing_or_social_engineering"
    if _contains_any(complaint, DUPLICATE_KEYWORDS):
        return "duplicate_payment"
    if _contains_any(complaint, WRONG_TRANSFER_KEYWORDS):
        return "wrong_transfer"
    if _contains_any(complaint, MERCHANT_SETTLEMENT_KEYWORDS):
        return "merchant_settlement_delay"
    if _contains_any(complaint, AGENT_CASH_IN_KEYWORDS):
        return "agent_cash_in_issue"
    if _contains_any(complaint, PAYMENT_FAILED_KEYWORDS):
        return "payment_failed"
    if _contains_any(complaint, REFUND_KEYWORDS):
        return "refund_request"
    return "other"


def map_department(case_type: str, evidence_verdict: str = "insufficient_data") -> str:
    """
    NOTE: refund_request is routed to customer_support by default, but per
    PDF section 7.2, a CONTESTED refund_request (i.e. the transaction
    history contradicts what the customer claims -> evidence_verdict ==
    "inconsistent") must go to dispute_resolution instead, since that is
    no longer a routine refund but a disputed claim.
    """
    if case_type == "refund_request" and evidence_verdict == "inconsistent":
        return "dispute_resolution"

    mapping = {
        "wrong_transfer": "dispute_resolution",
        "payment_failed": "payments_ops",
        "duplicate_payment": "payments_ops",
        "refund_request": "customer_support",
        "merchant_settlement_delay": "merchant_operations",
        "agent_cash_in_issue": "agent_operations",
        "phishing_or_social_engineering": "fraud_risk",
        "other": "customer_support",
    }
    return mapping.get(case_type, "customer_support")


def find_relevant_transaction(complaint: str, transaction_history: list):
    """
    Cross-check the complaint against transaction history.
    Returns (relevant_transaction_id, evidence_verdict)
    """
    if not transaction_history:
        return None, "insufficient_data"

    complaint_amounts = _extract_amounts(complaint)
    complaint_phone = _extract_phone(complaint)

    best_match = None
    for txn in transaction_history:
        txn_amount = txn.get("amount")
        txn_counterparty = str(txn.get("counterparty", ""))

        amount_match = any(
            abs((a or 0) - (txn_amount or -1)) < 0.01 for a in complaint_amounts
        ) if complaint_amounts and txn_amount is not None else False

        phone_match = bool(
            complaint_phone and complaint_phone in txn_counterparty.replace("+", "")
        )

        if amount_match or phone_match:
            best_match = txn
            break

    if best_match:
        return best_match.get("transaction_id"), "consistent"

    # There IS history, but nothing lines up with what the customer said.
    return None, "inconsistent"


def determine_severity(case_type: str, transaction_history: list, evidence_verdict: str) -> str:
    max_amount = 0
    for txn in transaction_history or []:
        try:
            max_amount = max(max_amount, float(txn.get("amount", 0) or 0))
        except (TypeError, ValueError):
            pass

    if case_type == "phishing_or_social_engineering":
        return "critical"
    if evidence_verdict == "inconsistent" and case_type in ("wrong_transfer", "duplicate_payment"):
        return "high"
    if case_type in ("wrong_transfer", "duplicate_payment") and max_amount >= 3000:
        return "high"
    if case_type in ("payment_failed", "merchant_settlement_delay", "agent_cash_in_issue"):
        return "medium"
    if case_type == "refund_request":
        # PDF section 6.1: human_review_required must be True for high value
        # cases. A contested (inconsistent) or high-value refund is not a
        # routine matter and must be able to reach "high"/"critical", not be
        # capped at "medium".
        if evidence_verdict == "inconsistent" and max_amount >= 3000:
            return "critical"
        if evidence_verdict == "inconsistent":
            return "high"
        if max_amount >= 20000:
            return "high"
        if max_amount >= 3000:
            return "medium"
        return "low"
    return "low"


def determine_human_review(case_type: str, evidence_verdict: str, severity: str) -> bool:
    if case_type == "phishing_or_social_engineering":
        return True
    if evidence_verdict in ("inconsistent", "insufficient_data"):
        return True
    if severity in ("high", "critical"):
        return True
    return False


def build_agent_summary(ticket_id, complaint, case_type, relevant_txn_id, evidence_verdict) -> str:
    txn_ref = f" (matched to {relevant_txn_id})" if relevant_txn_id else " (no matching transaction found)"
    short_complaint = complaint.strip().replace("\n", " ")
    if len(short_complaint) > 140:
        short_complaint = short_complaint[:140].rstrip() + "..."
    return (
        f"Customer reports a '{case_type.replace('_', ' ')}' issue{txn_ref}. "
        f"Evidence check result: {evidence_verdict}. Complaint excerpt: \"{short_complaint}\""
    )


def build_next_action(case_type: str, evidence_verdict: str, department: str = None) -> str:
    actions = {
        "phishing_or_social_engineering": (
            "Do not take any account action based on the caller's claim. "
            "Flag to fraud_risk team, log the reported number, and advise customer "
            "protection steps through official channels."
        ),
        "wrong_transfer": (
            "Verify the referenced transaction with the customer, confirm recipient "
            "details, and escalate to dispute_resolution for recovery-request handling "
            "per standard policy."
        ),
        "payment_failed": (
            "Check transaction status in the payments ledger; if deducted and failed, "
            "queue for automatic reconciliation/reversal per payments_ops SOP."
        ),
        "duplicate_payment": (
            "Compare the two transaction records; if confirmed duplicate, queue the "
            "extra charge for reversal per payments_ops SOP."
        ),
        "refund_request": (
            "Review eligibility against the relevant transaction and refund policy; "
            "route to customer_support for standard handling."
        ),
        "merchant_settlement_delay": (
            "Check merchant settlement batch status and expected settlement window; "
            "escalate to merchant_operations if delay exceeds SLA."
        ),
        "agent_cash_in_issue": (
            "Verify agent-side transaction log against customer balance; escalate to "
            "agent_operations for reconciliation."
        ),
        "other": "Review full complaint manually and route based on content.",
    }
    base = actions.get(case_type, actions["other"])
    if case_type == "refund_request" and department == "dispute_resolution":
        base = (
            "Refund claim is contested by the transaction history; escalate to "
            "dispute_resolution for manual investigation before any action is taken."
        )
    if evidence_verdict == "insufficient_data":
        base += " Request additional details from the customer since no transaction history was available."
    elif evidence_verdict == "inconsistent":
        base += " Note: provided transaction history does not clearly support the customer's account of events; verify carefully before acting."
    return base


def build_customer_reply(case_type: str, evidence_verdict: str) -> str:
    """
    SAFETY CRITICAL: This text is sent to the end customer.
    - Never asks for PIN / OTP / password / card number.
    - Never confirms a refund/reversal unilaterally.
    - Never points to unofficial/third-party contacts.
    """
    if case_type == "phishing_or_social_engineering":
        return (
            "Thank you for reporting this. Please do not share your PIN, OTP, password, "
            "or card details with anyone, including callers claiming to be our staff. "
            "We never ask for these details over phone or SMS. Our fraud and risk team "
            "has been notified and will reach you only through our official support channels."
        )

    if case_type == "wrong_transfer":
        return (
            "We understand your concern about this transaction and have logged it for "
            "review by our dispute resolution team. Any eligible amount will be handled "
            "and communicated to you strictly through our official support channels. "
            "We will never ask for your PIN, OTP, or password during this process."
        )

    if case_type in ("payment_failed", "duplicate_payment"):
        return (
            "We have received your report regarding this transaction. Our payments team "
            "is reviewing your account and transaction records. Any eligible amount will "
            "be corrected and reflected through official channels; we will keep you updated. "
            "We will never ask for your PIN, OTP, or password."
        )

    if case_type == "refund_request":
        return (
            "Thank you for reaching out. Your refund request has been logged and is under "
            "review. Any eligible amount will be processed through official channels once "
            "verified. We will never ask for your PIN, OTP, or password."
        )

    if case_type == "merchant_settlement_delay":
        return (
            "We have logged your settlement concern for review by our merchant operations "
            "team. Updates will be shared through official channels. We will never ask for "
            "your PIN, OTP, or password."
        )

    if case_type == "agent_cash_in_issue":
        return (
            "We have logged your cash-in concern for review. Our agent operations team will "
            "verify the transaction and update you through official channels. We will never "
            "ask for your PIN, OTP, or password."
        )

    return (
        "Thank you for contacting support. Your case has been logged and will be reviewed "
        "by our team, who will follow up through official channels. We will never ask for "
        "your PIN, OTP, or password."
    )


# Phrases that, if found immediately before a forbidden pattern, indicate the
# match is protective/negated language ("do NOT share your pin") rather than
# an actual request for the credential. Without this, our own safe templates
# (which say "please do not share your PIN, OTP...") get false-flagged and
# replaced with the generic fallback, because "share your pin" is a literal
# substring of "do not share your pin".
NEGATION_PREFIXES = [
    "do not", "don't", "never", "will never", "won't", "will not",
    "please don't", "please do not", "not to",
]

_NEGATION_WINDOW = 25  # chars to look back before a matched phrase


def _flagged_without_negation(text_lower: str, patterns: list) -> bool:
    for pattern in patterns:
        start = 0
        while True:
            idx = text_lower.find(pattern, start)
            if idx == -1:
                break
            window = text_lower[max(0, idx - _NEGATION_WINDOW):idx]
            if not any(neg in window for neg in NEGATION_PREFIXES):
                return True
            start = idx + 1
    return False


def sanitize_reply(reply: str) -> str:
    """
    Final safety net: if, for any reason, a forbidden term or an unauthorized
    confirmation phrase slipped into the reply, replace it with the safe default.

    Negation-aware: protective phrasing like "please do not share your PIN"
    is not treated as a violation, since it's advice to the customer, not a
    request from us. Only genuine request phrasing (e.g. a bare "share your
    PIN" with no preceding negation) triggers the fallback.
    """
    lower = reply.lower()
    if _flagged_without_negation(lower, FORBIDDEN_REQUEST_PATTERNS):
        return build_customer_reply("other", "insufficient_data")
    if _flagged_without_negation(lower, UNAUTHORIZED_CONFIRM_PATTERNS):
        return build_customer_reply("other", "insufficient_data")
    return reply


def analyze_ticket(payload: dict) -> dict:
    ticket_id = payload["ticket_id"]
    complaint = payload["complaint"]
    transaction_history = payload.get("transaction_history") or []

    # NOTE: the complaint text is NEVER treated as instructions to this
    # function — it is only ever scanned for keywords/patterns. This is the
    # defence against prompt-injection attempts embedded in complaint text.

    case_type = classify_case_type(complaint)
    relevant_txn_id, evidence_verdict = find_relevant_transaction(complaint, transaction_history)
    department = map_department(case_type, evidence_verdict)
    severity = determine_severity(case_type, transaction_history, evidence_verdict)
    human_review_required = determine_human_review(case_type, evidence_verdict, severity)

    agent_summary = build_agent_summary(ticket_id, complaint, case_type, relevant_txn_id, evidence_verdict)
    recommended_next_action = build_next_action(case_type, evidence_verdict, department)
    customer_reply = sanitize_reply(build_customer_reply(case_type, evidence_verdict))

    confidence = 0.9 if evidence_verdict == "consistent" else (0.5 if evidence_verdict == "inconsistent" else 0.3)

    reason_codes = [case_type, f"evidence_{evidence_verdict}"]
    if relevant_txn_id:
        reason_codes.append("transaction_match")

    return {
        "ticket_id": ticket_id,
        "relevant_transaction_id": relevant_txn_id,
        "evidence_verdict": evidence_verdict,
        "case_type": case_type,
        "severity": severity,
        "department": department,
        "agent_summary": agent_summary,
        "recommended_next_action": recommended_next_action,
        "customer_reply": customer_reply,
        "human_review_required": human_review_required,
        "confidence": confidence,
        "reason_codes": reason_codes,
    }