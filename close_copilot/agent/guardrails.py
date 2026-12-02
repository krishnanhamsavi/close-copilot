"""Guardrails enforced in code, independent of anything the prompt says.

validate() is the journal entry and evidence validator every proposal passes through before
it can reach the review queue. It never edits a proposal except for one rule: low confidence
proposals are downgraded to escalate (recorded as a coercion, not a violation).
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field

from close_copilot.agent.schema import FixProposal

BANK_ID = re.compile(r"^[RSA]B-\d{6}$")


@dataclass
class ValidationResult:
    ok: bool
    violations: list[str] = field(default_factory=list)
    coercions: list[str] = field(default_factory=list)
    proposal: FixProposal | None = None


def validate(p: FixProposal, *, chart: dict[str, tuple[str, str]], cash_accounts: list[str], materiality: float,
             seen_ids: set[str], exists, entity_exists=None) -> ValidationResult:
    v: list[str] = []
    coercions: list[str] = []

    # evidence: must be non-empty, must exist, must have been seen through a tool call in this run
    if not p.evidence:
        v.append("evidence is empty: cite the record ids you relied on")
    for rid in p.evidence:
        if not exists(rid):
            v.append(f"evidence id {rid} does not exist")
        elif rid not in seen_ids:
            v.append(f"evidence id {rid} was not returned by any tool call in this run")

    # journal lines (validated for every action that carries them, including escalation drafts)
    lines = p.journal_lines
    if p.action == "journal_entry" and not lines:
        v.append("action journal_entry needs at least two journal lines")
    if p.action == "note_only" and lines:
        v.append("action note_only must not carry journal lines")
    if p.action == "subledger_adjustment" and lines:
        v.append("action subledger_adjustment must not carry journal lines (a GL entry is a journal_entry)")
    for i, ln in enumerate(lines, 1):
        if ln.account not in chart:
            v.append(f"line {i}: account {ln.account} is not in the chart of accounts")
        if ln.debit < 0 or ln.credit < 0:
            v.append(f"line {i}: negative amounts are not allowed")
        if (ln.debit > 0) == (ln.credit > 0):
            v.append(f"line {i}: exactly one of debit or credit must be positive")
        if round(ln.debit, 2) != ln.debit or round(ln.credit, 2) != ln.credit:
            v.append(f"line {i}: amounts must be in whole cents")
    if lines:
        dr = round(sum(ln.debit for ln in lines), 2)
        cr = round(sum(ln.credit for ln in lines), 2)
        if abs(dr - cr) >= 0.005:
            v.append(f"entry does not balance: debits {dr:.2f} vs credits {cr:.2f}")
        if len(lines) < 2:
            v.append("an entry needs at least two lines")
        if any(ln.account in cash_accounts for ln in lines):
            bank_evidence = [rid for rid in p.evidence if BANK_ID.match(rid) and rid in seen_ids and exists(rid)]
            if not bank_evidence:
                v.append("entry touches a cash account but cites no bank statement line as evidence")
        if p.action == "journal_entry" and dr > materiality:
            v.append(f"entry of {dr:.2f} exceeds the {materiality:.2f} materiality threshold: action must be escalate")

    # sub-ledger adjustments must point at real, seen documents and a real entity
    if p.action == "subledger_adjustment":
        adj = p.subledger_adjustment
        if not adj.entry_ids:
            v.append("subledger_adjustment needs the entry_ids to adjust")
        for rid in adj.entry_ids:
            if not exists(rid) or rid not in seen_ids:
                v.append(f"subledger_adjustment entry {rid} does not exist or was not seen")
        if entity_exists and adj.to_entity_id and not entity_exists(adj.to_entity_id):
            v.append(f"subledger_adjustment target entity {adj.to_entity_id} does not exist")

    final = p
    if not v and p.confidence == "low" and p.action != "escalate":
        final = p.model_copy(update={"action": "escalate"})
        coercions.append(f"low confidence: action {p.action} downgraded to escalate")
    return ValidationResult(ok=not v, violations=v, coercions=coercions, proposal=final)


def forced_escalation(p: FixProposal | None, reason: str) -> FixProposal:
    """What reaches the queue when the agent cannot produce a valid proposal: an escalation
    with no journal lines, carrying the agent's explanation so the reviewer has context."""
    base = dict(root_cause_category="other", explanation="", evidence=[], confidence="low")
    if p is not None:
        base.update(root_cause_category=p.root_cause_category, explanation=p.explanation, evidence=p.evidence,
                    confidence=p.confidence)
    base["explanation"] = (f"[Escalated by guardrail: {reason}] " + base["explanation"]).strip()
    return FixProposal(**base, action="escalate", journal_lines=[])
