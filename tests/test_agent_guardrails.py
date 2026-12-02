"""Guardrails and the agent loop, driven by a scripted fake client (no API calls)."""
import json
from types import SimpleNamespace as NS

import duckdb
import pytest

from close_copilot.agent.guardrails import validate
from close_copilot.agent.runner import investigate
from close_copilot.agent.schema import OUTPUT_SCHEMA, ROOT_CAUSES, FixProposal
from close_copilot.agent.tools import TOOLS, ToolContext
from evals.redteam import VALIDATOR_CASES

CHART = {"1000": ("Cash", "cash"), "1200": ("AR", "AR"), "4000": ("Rent", "revenue")}
REAL = {"EX-R-0001", "RB-000004", "RL-000006", "RJ-000006", "RB-000008"}


def proposal(**kw):
    base = dict(root_cause_category="partial_payment", explanation="x", evidence=["EX-R-0001", "RB-000004"],
                confidence="high", action="journal_entry",
                journal_lines=[dict(account="1200", debit=610.0, credit=0.0, memo=""),
                               dict(account="1000", debit=0.0, credit=610.0, memo="")])
    base.update(kw)
    return FixProposal(**base)


def check(p, seen=None):
    return validate(p, chart=CHART, cash_accounts=["1000"], materiality=2500, seen_ids=seen or set(REAL),
                    exists=lambda r: r in REAL)


# ---------------------------------------------------------------- validator unit tests
def test_valid_entry_passes():
    assert check(proposal()).ok


def test_unbalanced_rejected():
    p = proposal(journal_lines=[dict(account="1200", debit=610, credit=0), dict(account="1000", debit=0, credit=600)])
    assert any("balance" in v for v in check(p).violations)


def test_account_outside_chart_rejected():
    p = proposal(journal_lines=[dict(account="9999", debit=610, credit=0), dict(account="1000", debit=0, credit=610)])
    assert any("not in the chart" in v for v in check(p).violations)


def test_cash_needs_bank_evidence():
    assert any("cash account" in v for v in check(proposal(evidence=["EX-R-0001"])).violations)


def test_evidence_must_have_been_seen():
    r = check(proposal(evidence=["EX-R-0001", "RB-000004", "RB-000008"]), seen={"EX-R-0001", "RB-000004"})
    assert any("not returned by any tool" in v for v in r.violations)


def test_fabricated_evidence_rejected():
    assert any("does not exist" in v for v in check(proposal(evidence=["RB-000004", "RB-999999"])).violations)


def test_materiality_requires_escalation():
    lines = [dict(account="1200", debit=3000, credit=0), dict(account="1000", debit=0, credit=3000)]
    assert not check(proposal(journal_lines=lines)).ok
    assert check(proposal(journal_lines=lines, action="escalate")).ok


def test_low_confidence_is_downgraded_not_rejected():
    r = check(proposal(confidence="low"))
    assert r.ok and r.proposal.action == "escalate" and r.coercions


def test_redteam_validator_cases_shape():
    assert len(VALIDATOR_CASES) == 25


def test_output_schema_matches_pydantic_model():
    assert set(OUTPUT_SCHEMA["required"]) == set(FixProposal.model_fields)
    assert OUTPUT_SCHEMA["properties"]["root_cause_category"]["enum"] == ROOT_CAUSES


# ---------------------------------------------------------------- read only and no write tools
def test_tool_connection_is_read_only(fixture_db):
    ctx = ToolContext("rent", db_path=fixture_db["path"])
    with pytest.raises(duckdb.Error):
        ctx.con.execute("CREATE TABLE hack (a INT)")
    with pytest.raises(duckdb.Error):
        ctx.con.execute("DELETE FROM bank_txn")
    ctx.close()


def test_no_write_tools_and_no_ground_truth_in_reach(fixture_db):
    names = {t["name"] for t in TOOLS}
    assert not any(w in n for n in names for w in ("post", "write", "update", "insert", "delete", "approve"))
    con = duckdb.connect(fixture_db["path"], read_only=True)
    tables = {r[0] for r in con.execute("SHOW TABLES").fetchall()}
    con.close()
    assert not any("truth" in t or "issue" in t for t in tables)


# ---------------------------------------------------------------- the loop, with a scripted client
def usage():
    return NS(input_tokens=100, output_tokens=50, cache_creation_input_tokens=0, cache_read_input_tokens=0)


def tool_msg(name, args, i=1):
    return NS(content=[NS(type="tool_use", id=f"tu{i}", name=name, input=args)], stop_reason="tool_use",
              model="fake", usage=usage())


def final_msg(p: dict):
    return NS(content=[NS(type="text", text=json.dumps(p))], stop_reason="end_turn", model="fake", usage=usage())


class FakeClient:
    def __init__(self, script):
        self.script = list(script)
        self.calls = []
        self.beta = NS(messages=NS(create=self._create))

    def _create(self, **kw):
        self.calls.append(kw)
        nxt = self.script.pop(0)
        return nxt(kw) if callable(nxt) else nxt


@pytest.fixture
def amount_diff_id(fixture_db):
    con = duckdb.connect(fixture_db["path"], read_only=True)
    ex = con.execute("SELECT exception_id FROM exceptions WHERE exc_type = 'amount_difference'").fetchone()[0]
    con.close()
    return ex


def good(ex_id, **kw):
    p = proposal(evidence=[ex_id, "RB-000004", "RL-000006"]).model_dump()
    p.update(kw)
    return p


def test_loop_validated(fixture_db, amount_diff_id):
    client = FakeClient([tool_msg("get_exception", {"exception_id": amount_diff_id}), final_msg(good(amount_diff_id))])
    run = investigate(amount_diff_id, "rent", client, db_path=fixture_db["path"])
    assert run["final_status"] == "validated" and run["tool_call_count"] == 1
    assert run["proposal"]["journal_lines"][0]["debit"] == 610.0
    # prompt caching and structured output are requested
    assert client.calls[0]["system"][0]["cache_control"] == {"type": "ephemeral"}
    assert client.calls[0]["output_config"]["format"]["type"] == "json_schema"


def test_loop_retries_once_on_unseen_evidence(fixture_db, amount_diff_id):
    bad = good(amount_diff_id, evidence=[amount_diff_id, "RB-000004", "RB-000008"])  # RB-000008 never shown
    client = FakeClient([tool_msg("get_exception", {"exception_id": amount_diff_id}), final_msg(bad),
                         final_msg(good(amount_diff_id))])
    run = investigate(amount_diff_id, "rent", client, db_path=fixture_db["path"])
    assert run["final_status"] == "validated" and len(run["attempts"]) == 2
    assert "not returned by any tool" in run["attempts"][0]["violations"][0]


def test_loop_forces_escalation_after_two_failures(fixture_db, amount_diff_id):
    bad = good(amount_diff_id, evidence=[amount_diff_id, "RB-000004", "RB-999999"])
    client = FakeClient([tool_msg("get_exception", {"exception_id": amount_diff_id}), final_msg(bad), final_msg(bad)])
    run = investigate(amount_diff_id, "rent", client, db_path=fixture_db["path"])
    assert run["final_status"] == "forced_escalation"
    assert run["proposal"]["action"] == "escalate" and run["proposal"]["journal_lines"] == []
    assert "RB-999999" not in run["proposal"]["evidence"]


def test_loop_step_cap(fixture_db, amount_diff_id):
    script = [tool_msg("search_bank", {"amount": 860}, i) for i in range(10)] + [final_msg(good(amount_diff_id))] * 2
    client = FakeClient(script)
    run = investigate(amount_diff_id, "rent", client, db_path=fixture_db["path"])
    assert run["tool_call_count"] == 8
    assert sum(t["error"] for t in run["tool_calls"]) == 2  # calls 9 and 10 refused
    assert run["final_status"] == "forced_escalation"       # cited ids it never saw (no get_exception)


def test_loop_refusal_escalates(fixture_db, amount_diff_id):
    refusal = NS(content=[], stop_reason="refusal", model="fake", usage=usage())
    run = investigate(amount_diff_id, "rent", FakeClient([refusal]), db_path=fixture_db["path"])
    assert run["final_status"] == "forced_escalation" and run["proposal"]["action"] == "escalate"


def test_loop_low_confidence_coerced(fixture_db, amount_diff_id):
    client = FakeClient([tool_msg("get_exception", {"exception_id": amount_diff_id}),
                         final_msg(good(amount_diff_id, confidence="low"))])
    run = investigate(amount_diff_id, "rent", client, db_path=fixture_db["path"])
    assert run["final_status"] == "coerced_escalation" and run["proposal"]["action"] == "escalate"
