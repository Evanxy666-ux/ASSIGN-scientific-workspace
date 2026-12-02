"""No transport, database or provider credentials are used in these wire regressions."""
import json

from skill_agent_phase1_2.backend.m23_reviewed_receipt import response_receipt
from skill_agent_phase1_2.backend import m23_reviewed_runtime as runtime
from skill_agent_phase1_2.tests.test_m23_reviewed_runtime import function_response


READ = {"read_sources": {"pair_evidence", "report_sources"}}
FINAL = {"submit_findings": set()}


def test_read_enum_is_enforced_on_the_returning_wire():
    reply = function_response("read_sources", {"source": "pair_evidence", "why": "核对配对来源"})
    receipt = response_receipt(reply, offered_functions=READ)
    assert receipt["format_issue"] is None
    assert receipt["candidate"] == {"action": "TOOL", "tool": "pair_evidence", "arguments": {}, "summary": "核对配对来源"}
    wrong = function_response("read_sources", {"source": "run_sources", "why": "读取"})
    assert response_receipt(wrong, offered_functions=READ)["format_issue"] == "PROVIDER_SOURCE_NOT_OFFERED"


def test_final_preserves_model_authorship_and_rejects_old_unadvertised_schema():
    args = {"s": "核对已读取来源", "f": ["S2|模型提交的陈述"], "l": ["S1|样本受限"]}
    receipt = response_receipt(function_response("submit_findings", args), offered_functions=FINAL)
    assert receipt["candidate"] == {"action": "COMPLETE", **args}
    assert receipt["format_issue"] is None and receipt["usage"]["output_tokens"] == 5
    verbose = {"summary": "旧形状", "claims": [], "limitations": []}
    old = response_receipt(function_response("submit_findings", verbose), offered_functions=FINAL)
    assert old["format_issue"] == "PROVIDER_FUNCTION_ARGUMENT_FIELDS_INVALID"


def test_truncation_preserves_metering_and_function_shape_without_private_fragments():
    reply = function_response("submit_findings", {"s": "not for logs"})
    choice = reply["choices"][0]
    choice["finish_reason"] = "length"
    fn = choice["message"]["tool_calls"][0]["function"]
    fn["arguments"] = '{"unsealed":"private fragment'
    choice["message"]["tool_calls"].append({"type": "function", "function": {"name": "private-function-name", "arguments": "xyz"}})
    result = response_receipt(reply, offered_functions=FINAL)
    assert result["format_issue"] == "RESPONSE_TRUNCATED"
    assert result["candidate"] is None and result["usage"]["total_tokens"] == 20
    assert result["function_shape"] == {"kind": "list", "count": 2,
        "items": [{"name": "submit_findings", "argument_bytes": len(fn["arguments"].encode())},
                  {"name": None, "argument_bytes": 3}]}
    assert "private" not in json.dumps(result)
    for sentinel, kind in [(None, "missing"), ({}, "invalid"), ([], "list")]:
        if sentinel is None:
            choice["message"].pop("tool_calls", None)
        else:
            choice["message"]["tool_calls"] = sentinel
        assert response_receipt(reply, offered_functions=FINAL)["function_shape"]["kind"] == kind


def test_decision_receipt_records_only_visible_source_ids_and_capabilities():
    body = {"max_tokens": 1000, "messages": [{"role": "user", "content": json.dumps(
        {"remaining": 2, "observations": [["S2", ["private scientific content"]]]})}],
        "tools": [{"type": "function", "function": {"name": "read_sources", "parameters": {
            "properties": {"source": {"enum": ["report_sources"]}}}}}]}
    state = {"evidence":[{"id":"e000000000001"}, {"id":"e000000000002"}], "receipts":[]}
    detail = runtime.wire_inventory(body, state)
    assert detail["available_reads"] == ["report_sources"] and detail["remaining_including_this"] == 2
    assert detail["visible_sources"] == {"S2":"e000000000002"}
    assert "private" not in json.dumps(detail) and "e000000000001" not in json.dumps(detail)



def test_saved_item_reopens_across_menu_reordering(monkeypatch):
    from contextlib import nullcontext
    from unittest.mock import Mock
    from skill_agent_phase1_2.backend import m23_reviewed_evidence as evidence
    rows = [{"id": "e%012x" % n, "text": "frozen"} for n in range(26)]
    conn, db = Mock(), Mock()
    db.transaction.side_effect = lambda: nullcontext(conn)
    monkeypatch.setattr(evidence.research_management, "lookup", lambda *args: None)
    monkeypatch.setattr(evidence, "pair_observations", lambda *args: (rows, False))
    fresh, cut = evidence.read_tool(db, "study", "pair_evidence", blob_loader=None)
    assert cut and len(fresh) == 24 and rows[-1] not in fresh
    old, _ = evidence.read_tool(db, "study", "pair_evidence", blob_loader=None, evidence_id=rows[-1]["id"])
    assert old == [rows[-1]]
    missing, _ = evidence.read_tool(db, "study", "pair_evidence", blob_loader=None, evidence_id="not-present")
    assert missing == []
