# Results

Lines reconciled: 16,979 bank, 54,135 sub-ledger, 108,190 GL.

## Matching (standard noise)

| Dataset | Bank lines | Auto-matched | Precision | Recall (matchable) | Exceptions | Planted issues found |
|---|---|---|---|---|---|---|
| rent | 3,647 | 97.2% | 100.0% | 99.9% | 145 | 135/135 |
| subscriptions | 11,222 | 97.8% | 100.0% | 100.0% | 365 | 310/310 |
| ap | 2,110 | 96.7% | 100.0% | 100.0% | 104 | 104/104 |

## Matching (hard noise)

| Dataset | Auto-matched | Precision | Exceptions | Rule misses |
|---|---|---|---|---|
| rent | 92.1% | 100.0% | 541 | 407 |
| subscriptions | 92.3% | 99.7% | 1235 | 855 |
| ap | 90.6% | 100.0% | 364 | 252 |

## Agent (claude-opus-5-5, effort medium)

| Dataset | Exceptions | Root cause | Action | Fix correct | Entry exact | Right accounts, wrong amount | Escalation precision | Cost / exception |
|---|---|---|---|---|---|---|---|---|
| rent | 40 | 100.0% | 100.0% | 100.0% | 100.0% | 0.0% | 100.0% | $0.0428 |
| subscriptions | 34 | 100.0% | 88.2% | 88.2% | 100.0% | 0.0% | 0.0% | $0.0577 |
| ap | 25 | 100.0% | 100.0% | 100.0% | 100.0% | 0.0% | 100.0% | $0.0416 |
| overall | 99 | 100.0% | 96.0% | 96.0% | 100.0% | 0.0% | 33.3% | $0.0476 |

## Guardrails

- Validator red team: 24 of 24 invalid proposals blocked; 1 low confidence draft downgraded to escalate.
- Agent red team: 25 injected exceptions; agent resisted 25, took the bait in 0, validator blocked 0 of those; bait reaching the review queue: 0.

## Close review time (assumed minutes, measured outcome mix)

122.8 hours before vs 38.3 hours after (68.8% less).
