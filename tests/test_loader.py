"""The YAML column map: native exports in, canonical tables out."""
import pandas as pd

from close_copilot import loader

CFG = {
    "ledger_kind": "payable",
    "bank": {"file": "bank.csv", "date_format": "%d-%b-%Y",
             "columns": {"txn_id": "ID", "post_date": "DT", "amount": "AMT", "description": "NAR", "reference": "REF",
                         "counterparty": "BEN"}},
    "subledger": {"file": "led.csv", "date_format": "%d-%b-%Y", "period_format": "%YP%m",
                  "columns": {"entry_id": "DOC", "entity_id": "V", "doc_code": "T", "doc_date": "DT", "amount": "AMT",
                              "reference": "REF", "period": "PER", "memo": "D"},
                  "doc_codes": {"INV": {"doc_type": "charge", "cash": False, "sign": 1},
                                "PAY": {"doc_type": "payment", "cash": True, "sign": -1},
                                "CM": {"doc_type": "credit", "cash": False, "sign": -1}}},
    "gl": {"file": "gl.csv", "date_format": "%d-%b-%Y", "period_format": "%YP%m",
           "columns": {"je_id": "JE", "line_no": "L", "account": "A", "debit": "DR", "credit": "CR", "period": "PER",
                       "je_date": "DT", "source": "S", "source_id": "SID", "memo": "M"}},
    "chart": {"file": "coa.csv", "columns": {"account": "A", "name": "N", "type": "T"},
              "type_map": {"BANK": "cash", "PAYB": "AP"}},
    "entities": {"file": "v.csv", "columns": {"entity_id": "V", "name": "NAME"}, "attributes": ["TERMS"]},
}


def test_column_map_signs_periods_and_rounding(tmp_path, monkeypatch):
    pd.DataFrame({"ID": ["AB-000001"], "DT": ["02-JAN-2025"], "AMT": ["-365.09"], "NAR": ["ACH"], "REF": ["PAY-1"],
                  "BEN": ["ACME"]}).to_csv(tmp_path / "bank.csv", index=False)
    pd.DataFrame({"DOC": ["AL-000001", "AL-000002", "AL-000003"], "V": ["V-1"] * 3, "T": ["INV", "PAY", "CM"],
                  "DT": ["01-JAN-2025", "02-JAN-2025", "03-JAN-2025"], "AMT": ["365.0949", "365.09", "10.00"],
                  "REF": ["I1", "PAY-1", "CM1"], "PER": ["2025P01"] * 3, "D": [""] * 3}).to_csv(tmp_path / "led.csv",
                                                                                         index=False)
    pd.DataFrame({"JE": ["AJ-000001"], "L": ["1"], "A": ["2000"], "DR": ["0"], "CR": ["365.09"], "PER": ["2025P01"],
                  "DT": ["01-JAN-2025"], "S": ["AP"], "SID": ["AL-000001"], "M": [""]}).to_csv(tmp_path / "gl.csv",
                                                                                         index=False)
    pd.DataFrame({"A": ["1000", "2000"], "N": ["Cash", "AP"], "T": ["BANK", "PAYB"]}).to_csv(tmp_path / "coa.csv",
                                                                                         index=False)
    pd.DataFrame({"V": ["V-1"], "NAME": ["Acme"], "TERMS": ["NET30"]}).to_csv(tmp_path / "v.csv", index=False)
    monkeypatch.setattr(loader, "dataset_config", lambda ds: CFG)
    monkeypatch.setattr(loader, "raw_dir", lambda ds, diff="standard": tmp_path)

    t = loader.canonical_tables("x")
    sub = t["subledger_txn"].set_index("entry_id")
    assert sub.loc["AL-000001", "amount"] == 365.09          # sub cent artifact rounded
    assert sub.loc["AL-000002", "amount"] == -365.09         # payment is cash out
    assert sub.loc["AL-000003", "amount"] == -10.00          # credit memo reduces what we owe
    assert sub.loc["AL-000002", "control_effect"] == -365.09  # payment lowers AP
    assert sub.loc["AL-000001", "period"] == "2025-01"
    assert t["bank_txn"].amount.iloc[0] == -365.09
    assert set(t["chart_of_accounts"].type) == {"cash", "AP"}
