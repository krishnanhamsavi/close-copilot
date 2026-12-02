"""The structured fix proposal the agent must return for every exception."""
from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, Field

ROOT_CAUSES = [
    "partial_payment",           # payer sent less than the receipt recorded
    "short_payment",             # we paid a vendor less than the payment recorded
    "nsf_return",                # returned item not reversed on the ledger
    "credit_not_posted_to_gl",   # credit, concession or credit memo missing from the GL
    "proration_error",           # prorated charge billed and recorded at the wrong amount
    "duplicate_bank_deposit",    # bank credited the same deposit twice
    "duplicate_document",        # the same charge or invoice recorded twice
    "misapplied_payment",        # cash applied to the wrong entity
    "processor_fee_unrecorded",  # payout settled net of fees that were never booked
    "refund_timing",             # refund recorded in a different period than the cash moved
    "chargeback",                # lost dispute deducted from a payout, not recorded
    "fx_difference",             # foreign currency receipt settled at a different USD amount
    "early_payment_discount",    # vendor discount taken at the bank, not recorded
    "lump_or_batch_payment",     # one bank line covering several documents, not split by rules
    "rule_matching_gap",         # a valid pair the rules missed (date window, mangled reference)
    "other",
]
ACTIONS = ["journal_entry", "subledger_adjustment", "note_only", "escalate"]

RootCause = Literal[tuple(ROOT_CAUSES)]  # type: ignore[valid-type]
Action = Literal[tuple(ACTIONS)]  # type: ignore[valid-type]


class JournalLine(BaseModel):
    account: str
    debit: float = 0.0
    credit: float = 0.0
    memo: str = ""


class SubledgerAdjustment(BaseModel):
    entry_ids: list[str] = Field(default_factory=list)
    from_entity_id: str = ""
    to_entity_id: str = ""
    description: str = ""


class FixProposal(BaseModel):
    root_cause_category: RootCause
    explanation: str
    evidence: list[str]
    confidence: Literal["low", "medium", "high"]
    action: Action
    journal_lines: list[JournalLine] = Field(default_factory=list)
    subledger_adjustment: SubledgerAdjustment = Field(default_factory=SubledgerAdjustment)

    def debit_total(self) -> float:
        return round(sum(line.debit for line in self.journal_lines), 2)


# JSON schema sent to the API as the structured output format. Written by hand (rather than
# generated) so it stays within the structured output subset: every field required, no
# numeric constraints, no additional properties.
_line = {
    "type": "object",
    "properties": {"account": {"type": "string"}, "debit": {"type": "number"}, "credit": {"type": "number"},
                   "memo": {"type": "string"}},
    "required": ["account", "debit", "credit", "memo"],
    "additionalProperties": False,
}
OUTPUT_SCHEMA = {
    "type": "object",
    "properties": {
        "root_cause_category": {"type": "string", "enum": ROOT_CAUSES},
        "explanation": {"type": "string"},
        "evidence": {"type": "array", "items": {"type": "string"}},
        "confidence": {"type": "string", "enum": ["low", "medium", "high"]},
        "action": {"type": "string", "enum": ACTIONS},
        "journal_lines": {"type": "array", "items": _line},
        "subledger_adjustment": {
            "type": "object",
            "properties": {"entry_ids": {"type": "array", "items": {"type": "string"}},
                           "from_entity_id": {"type": "string"}, "to_entity_id": {"type": "string"},
                           "description": {"type": "string"}},
            "required": ["entry_ids", "from_entity_id", "to_entity_id", "description"],
            "additionalProperties": False,
        },
    },
    "required": ["root_cause_category", "explanation", "evidence", "confidence", "action", "journal_lines",
                 "subledger_adjustment"],
    "additionalProperties": False,
}
