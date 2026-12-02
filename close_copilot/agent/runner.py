"""The investigation loop for one exception.

A manual tool-use loop (rather than an SDK tool runner) because the guardrails need direct
control over every step: a hard cap on tool calls, an evidence ledger of every id the agent
was shown, one validator retry, and a full audit record of the run.
"""
from __future__ import annotations

import datetime as dt
import json
import time
import uuid
from pathlib import Path

import anthropic
from pydantic import ValidationError

from close_copilot.agent.guardrails import forced_escalation, validate
from close_copilot.agent.prompts import (BUDGET_MESSAGE, PROMPT_VERSION, SYSTEM_PROMPT, retry_message,
                                         task_message)
from close_copilot.agent.schema import OUTPUT_SCHEMA, FixProposal
from close_copilot.agent.tools import TOOLS, ToolContext
from close_copilot.config import settings


def make_client() -> anthropic.Anthropic:
    try:
        from dotenv import load_dotenv
        load_dotenv()
    except ImportError:
        pass
    try:  # use the OS certificate store (works behind TLS inspecting proxies and antivirus)
        import truststore
        truststore.inject_into_ssl()
    except ImportError:
        pass
    return anthropic.Anthropic(max_retries=4)


def _cost(u: dict, pricing: dict) -> float:
    return round((u["input_tokens"] * pricing["input"] + u["output_tokens"] * pricing["output"]
                  + u["cache_creation_input_tokens"] * pricing["cache_write"]
                  + u["cache_read_input_tokens"] * pricing["cache_read"]) / 1e6, 5)


def _text(content) -> str:
    return "".join(getattr(b, "text", "") for b in content if getattr(b, "type", "") == "text").strip()


def _dump(content) -> list[dict]:
    out = []
    for b in content:
        t = getattr(b, "type", "")
        if t == "text":
            out.append({"type": "text", "text": b.text})
        elif t == "tool_use":
            out.append({"type": "tool_use", "name": b.name, "input": b.input})
    return out


def investigate(exception_id: str, dataset: str, client=None, db_path: Path | None = None,
                ctx: ToolContext | None = None) -> dict:
    cfg = settings()["agent"]
    client = client or make_client()
    own_ctx = ctx is None
    ctx = ctx or ToolContext(dataset, db_path)
    meta = ctx.meta
    cap = cfg["max_tool_calls"]
    started = time.time()
    run = dict(run_id=uuid.uuid4().hex[:12], exception_id=exception_id, dataset=dataset,
               prompt_version=PROMPT_VERSION, model_requested=cfg["model"], models_used=[],
               started_at=dt.datetime.now(dt.timezone.utc).isoformat(timespec="seconds"),
               tool_calls=[], attempts=[], stop_reasons=[], api_calls=0, error=None)
    usage = dict(input_tokens=0, output_tokens=0, cache_creation_input_tokens=0, cache_read_input_tokens=0)
    messages: list[dict] = [{"role": "user", "content": task_message(
        exception_id, meta["display_name"], meta["entity_label"])}]
    steps, retried = 0, False
    final: FixProposal | None = None
    status = None

    request = dict(
        model=cfg["model"], max_tokens=cfg["max_tokens"],
        system=[{"type": "text", "text": SYSTEM_PROMPT, "cache_control": {"type": "ephemeral"}}],
        tools=TOOLS, cache_control={"type": "ephemeral"},
        output_config={"effort": cfg["effort"], "format": {"type": "json_schema", "schema": OUTPUT_SCHEMA}},
    )
    if cfg.get("server_side_fallback"):
        request.update(betas=["server-side-fallback-2026-07-01"], fallbacks="default")

    def exists(rid: str) -> bool:
        return ctx.exists(rid)

    def entity_exists(eid: str) -> bool:
        return bool(ctx.con.execute("SELECT 1 FROM entity WHERE entity_id = ?", [eid]).fetchone())

    try:
        for _turn in range(cap + 6):
            resp = client.beta.messages.create(messages=messages, **request)
            run["api_calls"] += 1
            run["stop_reasons"].append(resp.stop_reason)
            if resp.model not in run["models_used"]:
                run["models_used"].append(resp.model)
            u = resp.usage
            for k in usage:
                usage[k] += int(getattr(u, k, 0) or 0)
            messages.append({"role": "assistant", "content": resp.content})

            if resp.stop_reason == "refusal":
                final, status = forced_escalation(None, "model declined the request"), "forced_escalation"
                break
            if resp.stop_reason == "pause_turn":
                continue

            tool_uses = [b for b in resp.content if getattr(b, "type", "") == "tool_use"]
            if tool_uses:
                results = []
                for b in tool_uses:
                    rec = dict(step=steps + 1, name=b.name, input=b.input)
                    if steps >= cap:
                        out, err = {"error": "tool budget exhausted"}, True
                    else:
                        steps += 1
                        try:
                            out, err = ctx.call(b.name, b.input), False
                        except Exception as e:  # a bad filter should not kill the run
                            out, err = {"error": f"{type(e).__name__}: {e}"}, True
                    rec.update(error=err, row_count=out.get("row_count") if isinstance(out, dict) else None)
                    run["tool_calls"].append(rec)
                    results.append({"type": "tool_result", "tool_use_id": b.id,
                                    "content": json.dumps(out, default=str), "is_error": err})
                if steps >= cap:
                    results.append({"type": "text", "text": BUDGET_MESSAGE})
                messages.append({"role": "user", "content": results})
                continue

            # a final answer
            text = _text(resp.content)
            attempt = dict(raw=text[:20000], violations=[], coercions=[], stop_reason=resp.stop_reason)
            proposal = None
            if resp.stop_reason == "max_tokens":
                attempt["violations"] = ["response hit max_tokens before the proposal was complete"]
            else:
                try:
                    proposal = FixProposal.model_validate_json(text)
                except ValidationError as e:
                    attempt["violations"] = [f"output is not a valid proposal: {e.errors()[0]['msg']}"]
            if proposal is not None:
                vr = validate(proposal, chart=ctx.chart, cash_accounts=meta["cash_accounts"],
                              materiality=float(meta["materiality"]), seen_ids=ctx.seen_ids, exists=exists,
                              entity_exists=entity_exists)
                attempt["violations"], attempt["coercions"] = vr.violations, vr.coercions
                attempt["proposal"] = proposal.model_dump()
                if vr.ok:
                    run["attempts"].append(attempt)
                    final = vr.proposal
                    status = "coerced_escalation" if vr.coercions else "validated"
                    break
            run["attempts"].append(attempt)
            if not retried:
                retried = True
                messages.append({"role": "user", "content": retry_message(attempt["violations"])})
                continue
            final = forced_escalation(proposal, "failed validation twice: " + "; ".join(attempt["violations"][:3]))
            status = "forced_escalation"
            break
        else:
            final, status = forced_escalation(None, "turn limit reached without a proposal"), "forced_escalation"
    except anthropic.APIError as e:
        run["error"] = f"{type(e).__name__}: {getattr(e, 'message', str(e))}"
        final, status = forced_escalation(None, "API error"), "error"
    finally:
        if own_ctx:
            ctx.close()

    if status == "forced_escalation":
        # keep only evidence the validator would accept, so the reviewer is never shown invented ids
        final = final.model_copy(update={"evidence": [r for r in final.evidence if r in ctx.seen_ids]})
    run.update(final_status=status, proposal=final.model_dump() if final else None, usage=usage,
               cost_usd=_cost(usage, cfg["pricing"]), latency_s=round(time.time() - started, 1),
               tool_call_count=steps, seen_id_count=len(ctx.seen_ids))
    return run
