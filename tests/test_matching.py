import json

from close_copilot.matching import find_subsets, tokens


def matched(con, txn_id):
    return con.execute("""SELECT h.pass, h.rule, h.status, h.hint, list(l2.record_id) FILTER (WHERE l2.side = 'sub')
                          FROM match_line l JOIN match_header h USING (match_id)
                          JOIN match_line l2 ON l2.match_id = h.match_id
                          WHERE l.side = 'bank' AND l.record_id = ? GROUP BY ALL""", [txn_id]).fetchone()


def exceptions(con, exc_type):
    return con.execute("SELECT * FROM exceptions WHERE exc_type = ?", [exc_type]).df()


def test_pass1_exact(con):
    p, rule, status, _, subs = matched(con, "RB-000001")
    assert (p, rule, status, subs) == (1, "exact", "cleared", ["RL-000001"])


def test_pass2_tolerance_with_truncated_reference_and_lag(con):
    p, rule, status, _, subs = matched(con, "RB-000002")
    assert (p, rule, status, subs) == (2, "tolerance", "cleared", ["RL-000002"])


def test_pass3_subset_sum_lump_deposit(con):
    p, rule, status, _, subs = matched(con, "RB-000003")
    assert (p, rule, status) == (3, "subset_sum", "cleared")
    assert sorted(subs) == ["RL-000003", "RL-000004", "RL-000005"]


def test_pass4_reference_variance_becomes_amount_difference(con):
    p, rule, status, hint, subs = matched(con, "RB-000004")
    assert (p, rule, status, hint, subs) == (4, "reference_variance", "exception", "reference_variance", ["RL-000006"])
    ex = exceptions(con, "amount_difference")
    assert len(ex) == 1 and ex.amount.iloc[0] == 610.0 and ex.signed_amount.iloc[0] == -610.0


def test_nsf_without_ledger_reversal_is_flagged(con):
    ex = exceptions(con, "unmatched_bank")
    row = ex[ex.bank_ids.str.contains("RB-000005")].iloc[0]
    assert row.hint == "nsf_reversal"
    assert any(c.get("txn_id") == "RB-000001" for c in json.loads(row.candidates))


def test_bank_duplicate(con):
    ex = exceptions(con, "duplicate_suspect")
    assert any("RB-000006" in b for b in ex.bank_ids)


def test_subledger_duplicate_late_fee(con):
    ex = exceptions(con, "duplicate_suspect")
    assert any(set(json.loads(e)) == {"RL-000010", "RL-000011"} for e in ex.entry_ids)


def test_entity_mismatch(con):
    ex = exceptions(con, "entity_mismatch")
    assert len(ex) == 1 and json.loads(ex.bank_ids.iloc[0]) == ["RB-000007"]
    assert json.loads(ex.candidates.iloc[0])[0]["entity_id"] == "t00004"


def test_unmatched_both_sides(con):
    assert any("RB-000008" in b for b in exceptions(con, "unmatched_bank").bank_ids)
    assert any("RL-000008" in e for e in exceptions(con, "unmatched_subledger").entry_ids)


def test_gl_tieout_missing_posting(con):
    ex = exceptions(con, "gl_variance")
    assert len(ex) == 1 and json.loads(ex.entry_ids.iloc[0]) == ["RL-000012"] and ex.hint.iloc[0] == "missing_gl_posting"


def test_no_unexplained_period_variance(fixture_db):
    assert fixture_db["summary"]["period_variances"] == []


def test_subset_sum_unique_and_ambiguous():
    items = [("a", 100000), ("b", 120000), ("c", 80000), ("d", 5000)]
    assert find_subsets(300000, items, 6) == [["b", "a", "c"]]
    # two different subsets reach 2000: the caller must refuse to guess
    amb = [("a", 1000), ("b", 1000), ("c", 1000)]
    assert len(find_subsets(2000, amb, 6)) == 2


def test_subset_sum_respects_group_cap():
    items = [(str(i), 100) for i in range(8)]
    assert find_subsets(700, items, 6) == []


def test_tokens_ignore_company_suffixes():
    assert tokens("Smith, Jones and Brown LLC") == {"SMITH", "JONES", "BROWN"}
