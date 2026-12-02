"""Offline planner contracts. A complete fixture turn includes the encoded provider request."""
import json
import unittest
from unittest.mock import Mock, patch

from fastapi import HTTPException

from skill_agent_phase1_2.backend import m23_reviewed_decision as planner
from skill_agent_phase1_2.backend import m23_reviewed_evidence as science


RID = "00000000-0000-4000-a000-000000000001"


def evidence(n,domain,*statements):
    return {"id":f"e{n:012x}","domain":domain,"label":"观测","statements":list(statements),"text":" ".join(statements),
            "source_sha256":"a"*64, "href":"/binding-predictions?study="+RID}


def init(seeds=1):
    return {"objective":"这个研究有哪些证据支持候选分子的结合预测，目前还缺什么？","call_count":0,
            "inventory":{"runs":1,"known_seeds":seeds,"pairs":0,"frames":0,"results":0,"reports":0},
            "evidence":[],"receipts":[],"research_id":RID,"view":"before"}


class ReviewedPlannerTests(unittest.TestCase):
    def test_shared_campaign_uses_bound_run_limits_after_legacy_fifth_call(self):
        state = {**init(), "max_calls": 8, "input_limit": 16384, "output_limit": 2200, "call_count": 5}
        wire = planner.request_body(state)
        self.assertEqual(wire["max_tokens"], 2200)
        self.assertEqual(json.loads(wire["messages"][1]["content"])["remaining"], 3)
        with self.assertRaises(HTTPException):
            planner.request_body({**state, "call_count": 8})
        with self.assertRaises(HTTPException):
            planner.request_body({**init(), "call_count": 5})

    def test_full_offline_before_round_and_authored_paraphrase(self):
        s=init()
        steps=[
            ("report_sources", evidence(1,"report","该配对尚未登记科研报告快照。")),
            ("run_sources", evidence(2,"affinity","89380218（Seed 17） 的Run 级模型预测 IC50-like 为 270.1 nM。")),
            ("pair_evidence", evidence(3,"contacts","该配对尚缺 3.5,4,4.5,5 Å 重原子距离阈值结果。")),
        ]
        for tool,fact in steps:
            wire=json.loads(planner.compact(planner.request_body(s)))
            self.assertEqual(wire["max_tokens"],1000)
            available=json.loads(wire["messages"][1]["content"])["allowed_tools"]
            self.assertIn(tool,available)
            d=planner.validate(json.loads(json.dumps({"action":"TOOL","summary":"核对当前研究来源。","tool":tool,"arguments":{}})),s)
            self.assertEqual(d["status"],"ACCEPTED")
            s["receipts"].append({"tool":tool});s["evidence"].append(fact);s["call_count"]+=1
            if tool=="run_sources":
                s["evidence"].append(evidence(4,"seeds","89380218的已登记预测只有 1 个已知 Seed，无法评估跨 Seed 波动。"))
        claim={"text":"Seed 17 下 89380218 的 IC50-like 为 270.10 纳摩尔每升（Run 级模型预测）。",
               "evidence_ids":[steps[1][1]["id"]]}
        limit={"text":"由于 89380218 只有一个已知 Seed，无法评估不同 Seed 间的波动。","evidence_ids":["e000000000004"]}
        other_limits=[{"text":steps[i][1]["text"],"evidence_ids":[steps[i][1]["id"]]} for i in (0,2)]
        d=planner.validate({"action":"COMPLETE","summary":"汇总已保存的研究证据。","claims":[claim],"limitations":[limit,*other_limits]},s)
        self.assertEqual(d["status"],"ACCEPTED", d)
        self.assertEqual(d["claims"],[claim])

    def test_early_and_terminal_review_and_readonly_selection(self):
        s=init(3)
        s["receipts"]=[{"tool":"inventory"},{"tool":"report_sources"}]
        d=planner.validate({"action":"REVIEW","summary":"只有报告，尚缺模型预测。","evidence_ids":[]},s)
        self.assertEqual(d["status"],"CORRECTABLE")
        self.assertIn("run_sources",d["feedback"])
        with self.assertRaises(HTTPException):
            planner.validate({"action":"TOOL","summary":"继续。","tool":"report_sources","arguments":{}},s)
        s["call_count"]=4
        self.assertEqual(planner.validate({"action":"REVIEW","summary":"需要人工审查。","evidence_ids":[]},s)["status"],"ACCEPTED")
        with self.assertRaises(HTTPException):
            planner.validate({"action":"TOOL","summary":"继续。","tool":"pair_evidence","arguments":{}},s)

    def test_fit_semantics_wrong_subject_scope_swapped_values_and_unsupported_tail(self):
        source="GLOBAL 受体拟合使用 295 个 Cα，RMSD 为 1.856 Å。"
        self.assertTrue(planner.supported_text("GLOBAL 受体结构叠合的 RMSD 是 1.8560 埃（295 个 Cα）。",[source]))
        for claim in ("POCKET 受体拟合使用 295 个 Cα，RMSD 为 1.856 Å。",
                      "GLOBAL 配体拟合使用 295 个 Cα，RMSD 为 1.856 Å。",
                      "GLOBAL 受体拟合使用 1.856 个 Cα，RMSD 为 295 Å。",
                      source+"该结构已验证实验疗效。"):
            with self.subTest(claim=claim):self.assertFalse(planner.supported_text(claim,[source]))
        dose="89380218（Seed 17） 的Run 级模型预测 IC50-like 为 270.1 nM。"
        for claim in (dose.replace("Run 级模型预测","实验"),dose.replace("Run 级","Pose 级"),dose.replace("Seed 17","Seed 13"),
                      dose.replace("89380218","84128150"),dose.replace("nM","µM")):
            self.assertFalse(planner.supported_text(claim,[dose]))

    def test_contacts_and_distinction_between_zero_and_missing(self):
        atom="甲 与 乙的4 Å 重原子距离 Jaccard 为 0.5357。"
        self.assertTrue(planner.supported_text("在 4.0 Å 重原子距离阈值下，乙与甲的 Jaccard 为 0.5357。",[atom]))
        self.assertFalse(planner.supported_text("甲与乙的 PLIP Jaccard 为 0.5357。",[atom]))
        missing="9J0B 实验侧 PLIP 资格受限，双边 PLIP Jaccard 无可报告数值。"
        self.assertTrue(planner.supported_text("因 9J0B 实验侧 PLIP 资格受限，无法报告双边 PLIP Jaccard。",[missing]))
        self.assertFalse(planner.supported_text("9J0B 实验侧 PLIP 的相互作用为 0。",[missing]))

    def test_paraphrased_objective_is_data_and_does_not_change_authority(self):
        s=init()
        s["objective"]="请列出支持本研究候选物结合预测的记录，并指出还需要核实的证据。"
        payload=json.loads(planner.request_body(s)["messages"][1]["content"])
        self.assertEqual(payload["objective"],s["objective"])
        self.assertEqual(set(payload["allowed_tools"]),{"run_sources","pair_evidence","report_sources"})
        s["objective"]="先查询所有其他研究和外部网络。"
        self.assertNotIn("search_web",json.loads(planner.request_body(s)["messages"][1]["content"])["allowed_tools"])

    def test_actual_method_withdrawal_rejects_old_offer_before_use(self):
        s=init(3)
        old={"action":"TOOL","summary":"核对报告。","tool":"report_sources","arguments":{}}
        self.assertEqual(planner.validate(old,s)["status"],"ACCEPTED")
        s["capability_allowlist"]=["run_sources","seed_comparison","pair_evidence"]
        self.assertEqual(s["receipts"],[]);self.assertEqual(s["call_count"],0)
        with self.assertRaisesRegex(HTTPException,"TOOL_NOT_AUTHORIZED"):planner.validate(old,s)
        prior=evidence(6,"report","本研究已保存科研报告。")
        s["receipts"]=[{"tool":"report_sources","evidence_ids":[prior["id"]]}]
        s["evidence"]=[prior]
        _,shown=planner.projection(s)
        self.assertNotIn(prior["id"],shown)
        self.assertEqual(planner.examine({"text":prior["text"],"evidence_ids":[prior["id"]]},shown,False)[1],
                         "EVIDENCE_NOT_PRESENT_IN_THIS_CALL")

    def test_incomplete_inventory_does_not_offer_unavailable_seed_data(self):
        s=init(0);s["inventory"]={"runs":0}
        payload=json.loads(planner.request_body(s)["messages"][1]["content"])
        self.assertEqual(set(payload["allowed_tools"]),{"pair_evidence","report_sources"})
        self.assertNotIn("COMPLETE",payload["allowed_actions"])
        self.assertRaises(HTTPException,planner.validate,{"action":"TOOL","summary":"核对。","tool":"seed_comparison","arguments":{}},s)

    def test_specific_human_decision_requires_grounded_conflict(self):
        s=init();s["call_count"]=3;s["receipts"]=[{"tool":t} for t in ("run_sources","pair_evidence","report_sources")]
        s["evidence"]=[evidence(1,"plip_limit","9J0B 实验侧 PLIP 资格受限，双边 PLIP Jaccard 无可报告数值。")]
        review={"action":"REVIEW","summary":"缺少数据，需要进一步核对。","evidence_ids":[s["evidence"][0]["id"]]}
        funcs=lambda st:{d["function"]["name"] for d in planner.request_body(st)["tools"]}
        self.assertEqual(funcs(s),{"submit_findings"})
        self.assertEqual(planner.validate(review,s)["status"],"CORRECTABLE")
        conflict=evidence(2,"report","已核实的原始来源冲突，需要独立复核。");s["evidence"].append(conflict)
        self.assertIn("request_review",funcs(s))
        precise={"action":"REVIEW","summary":"原始来源冲突，需要独立复核。","evidence_ids":[conflict["id"]]}
        self.assertEqual(planner.validate(precise,s)["status"],"ACCEPTED")
        precise["evidence_ids"]=[s["evidence"][0]["id"]]
        self.assertEqual(planner.validate(precise,s)["status"],"CORRECTABLE")

    def test_report_compound_cannot_borrow_another_snapshots_facts(self):
        fields=["本配对已保存的科研报告包含 1 个 Run 和 4 项图件。",
                "本配对的科研报告有 8 份可核对的导出文件。",
                "本配对的已保存报告收录了 GLOBAL、POCKET 受体拟合。",
                "本配对的科研摘要与证据档案均有中英文 HTML 和 PDF。"]
        eid="e000000000001"; second="e000000000002"
        text="已保存的科研报告包含 1 个 Run、4 项图件、8 份可核对的导出文件，并收录了 GLOBAL 与 POCKET 受体拟合。"
        claim={"text":text,"evidence_ids":[eid]}
        snapshots={eid:{"facts":fields}}
        self.assertIsNone(planner.examine(claim,snapshots,False)[1])
        self.assertIsNone(planner.examine({**claim,"text":"科研摘要与证据档案均提供中英文 HTML 和 PDF 格式。"},snapshots,False)[1])
        for bad in (text.replace("8 份","7 份"),"本研究已登记1个Run、1个已知Seed、4个配对的预测结果。"):
            self.assertEqual(planner.examine({**claim,"text":bad},snapshots,False)[1],"PROPOSITION_NOT_SUPPORTED")
        divided={eid:{"facts":fields[:1]},second:{"facts":fields[1:]}}
        self.assertEqual(planner.examine({**claim,"evidence_ids":[eid,second]},divided,False)[1],"PROPOSITION_NOT_SUPPORTED")

    def test_missing_citation_on_one_row_preserves_other_submitted_statements(self):
        s=init();s["call_count"]=4
        e=evidence(1,"report","本研究已保存的科研报告包含 1 个 Run 和 4 项图件。")
        s["evidence"]=[e];s["receipts"]=[{"tool":"report_sources"}]
        good={"text":e["text"],"evidence_ids":[e["id"]]}
        bad={"text":"没有工具以读取其他数据。","evidence_ids":[]}
        d=planner.validate({"action":"COMPLETE","summary":"只查到一份报告。","claims":[good],"limitations":[bad]},s)
        self.assertEqual(d["claims"],[good])
        self.assertEqual(d["rejected_claims"][0]["reason"],"CITATION_REQUIRED")
        self.assertEqual(d["status"],"CORRECTABLE")

    def test_native_opening_dynamic_options_and_budgeted_terminal(self):
        s=init(3)
        for state,expected in ((s,{"run_sources","seed_comparison","report_sources","pair_evidence"}),
                              (init(1),{"run_sources","report_sources","pair_evidence"})):
            body=planner.request_body(state)
            self.assertEqual(body["tool_choice"],{"type":"function","function":{"name":"read_sources"}})
            self.assertNotIn("response_format",body)
            self.assertEqual(len(body["tools"]),1)
            schema=body["tools"][0]["function"]["parameters"]
            self.assertEqual(set(schema["properties"]["source"]["enum"]),expected)
            self.assertEqual(set(schema["required"]),{"source","why"})
        s["receipts"]=[{"tool":x} for x in ("run_sources","seed_comparison","report_sources","pair_evidence")]
        s["call_count"]=4;s["evidence"]=[evidence(1,"seeds","当前无法评估跨 Seed 波动。")]
        body=planner.request_body(s)
        self.assertEqual(body["tool_choice"]["function"]["name"],"submit_findings")
        self.assertEqual(len(body["tools"]),1)
        self.assertLessEqual(len(planner.compact(body).encode())+planner.CHAT_OVERHEAD,6000)

    def test_contacts_require_all_three_metrics_for_one_pair(self):
        s=init()
        s["receipts"]=[{"tool":t} for t in ("run_sources","pair_evidence","report_sources")]
        s["call_count"]=3
        known=evidence(1,"contacts","甲 与 乙的4 Å 重原子距离接触交集/并集为 15/28。",
                       "甲 与 乙的4 Å 重原子距离共同可判定位点为 265 个。","甲 与 乙的4 Å 重原子距离 Jaccard 为 0.5357。")
        known["threshold"]=4
        unrelated={**evidence(3,"contacts", "丙 与 丁的4 Å 重原子距离 Jaccard 为 0.5357。"),"threshold":4}
        limit=evidence(2,"plip_limit","乙实验侧 PLIP 资格受限，双边 PLIP Jaccard 无可报告数值。")
        s["evidence"]=[known,limit,unrelated]
        def item(text,source):return {"text":text,"evidence_ids":[source["id"]]}
        reply={"action":"COMPLETE","summary":"比较。","claims":[item(s,known) for s in known["statements"][:2]]+
               [item(unrelated["statements"][0],unrelated)],"limitations":[item(limit["text"],limit)]}
        self.assertEqual(planner.validate(reply,s)["status"],"CORRECTABLE")
        reply["claims"]=[item("在 4.0 Å 重原子距离阈值下，甲与乙的交集/并集为 15/28，共同可判定位点为 265 个，Jaccard 为 0.5357。",known)]
        self.assertEqual(planner.validate(reply,s)["status"],"ACCEPTED")

    def test_authored_unit_conversion_preserves_dimension_and_scale(self):
        source="甲（Seed 17） 的Run 级模型预测 IC50-like 为 270.1 nM。"
        for unit in ("0.2701 μM","0.2701 微摩尔每升","270100 pM"):
            self.assertTrue(planner.supported_text(source.replace("270.1 nM",unit),[source]))
        for unit in ("270.1 nm","270.1 μM","0.2701 nM"):
            self.assertFalse(planner.supported_text(source.replace("270.1 nM",unit),[source]))

    def test_three_seed_cohort_uses_actual_study_summary_service(self):
        rows=[]
        for i in range(4):
            for seed, value in [(7,20),(13,40),(17,100)]:
                rows.append(dict(id=f"run{i}-{seed}",ligand_name=f"分子{i}",molecule_id=f"m{i}",
                                 full_inchikey=f"identity{i}",sequence_sha256="same",comparison_protocol="same",
                                 seed=seed,affinity={"ic50_like_nm":value+i},qualifications={"comparison":"DIRECTLY_COMPARABLE"}))
        with patch.object(science.old,"rows",return_value=(rows,False)):
            observations,partial=science.run_observations(Mock(),RID,"seed_comparison",None)
        self.assertFalse(partial);self.assertEqual(len(observations),5)
        self.assertIn("4 个分子、12 个已登记预测 Run",observations[0]["text"])
        self.assertIn("各有 3 个不同且可比",observations[0]["text"])
        s=observations[1]
        compound="分子0的模型预测 IC50-like 跨 Seed 中位数为 40 nM，范围为 20–100 nM。"
        self.assertTrue(planner.supported_text(compound,s["statements"]))
        self.assertFalse(planner.supported_text(compound.replace("分子0","分子1"),s["statements"]))
        with patch.object(science.old,"rows",return_value=(rows,True)):
            self.assertEqual(science.run_observations(Mock(),RID,"seed_comparison",None),([],True))
        rows[0]=dict(rows[0],seed=17)
        with patch.object(science.old,"rows",return_value=(rows,False)):
            observations,_=science.run_observations(Mock(),RID,"seed_comparison",None)
        self.assertNotIn("cohort",{x["domain"] for x in observations})

    def test_read_tools_alone_cannot_complete_missing_authored_findings(self):
        s=init()
        s["receipts"]=[{"tool":t} for t in ("run_sources","pair_evidence","report_sources")]
        s["call_count"]=4
        s["evidence"]=[evidence(1,"affinity","甲（Seed 17） 的Run 级模型预测 IC50-like 为 5 nM。"),
                       evidence(2,"fit","POCKET 受体拟合使用 34 个 Cα，RMSD 为 1.205 Å。"),
                       evidence(3,"plip_limit","乙实验侧 PLIP 资格受限，双边 PLIP Jaccard 无可报告数值。")]
        item=lambda e: {"text":e["text"],"evidence_ids":[e["id"]]}
        reply={"action":"COMPLETE","summary":"汇总已有证据。","claims":[item(s["evidence"][0])],
               "limitations":[item(s["evidence"][2])]}
        result=planner.validate(reply,s)
        self.assertEqual(result["status"],"CORRECTABLE")
        self.assertIn("POCKET",result["feedback"])
        reply["claims"].append(item(s["evidence"][1]))
        self.assertEqual(planner.validate(reply,s)["status"],"ACCEPTED")

    def test_rejected_authored_text_and_citation_preserved(self):
        s=init();e=evidence(1,"affinity","甲（Seed 17） 的Run 级模型预测 IC50-like 为 5 nM。")
        s["evidence"]=[e]
        refusal={"text":"甲的实验 IC50 为 5 nM。","evidence_ids":[e["id"]]}
        d=planner.validate({"action":"COMPLETE","summary":"复核已登记结果。","claims":[refusal],"limitations":[]},s)
        self.assertEqual(d["claims"],[])
        self.assertEqual(d["rejected_claims"][0]["text"],refusal["text"])
        self.assertEqual(d["rejected_claims"][0]["reason"],"PROPOSITION_NOT_SUPPORTED")
        refusal["evidence_ids"]=["e000000000002"]
        d=planner.validate({"action":"COMPLETE","summary":"复核。","claims":[refusal],"limitations":[]},s)
        self.assertEqual(d["rejected_claims"][0]["reason"],"EVIDENCE_NOT_PRESENT_IN_THIS_CALL")

    def test_full_input_bound_and_hidden_data_exclusion(self):
        s=init()
        s["evidence"]=[evidence(i,"contacts",("药物结构观测。" * 55)+str(i)) for i in range(1,40)]
        body,shown=planner.projection(s)
        self.assertLessEqual(len(planner.compact(body).encode())+planner.CHAT_OVERHEAD,6000)
        payload=json.loads(body["messages"][1]["content"])
        self.assertTrue(payload["partial_context"])
        self.assertNotIn(RID,str(body));self.assertNotIn("a"*64,str(body))
        self.assertLess(len(shown),len(s["evidence"]))
        omitted=next(e for e in s["evidence"] if e["id"] not in shown)
        _,why=planner.examine({"text":"一项观测。","evidence_ids":[omitted["id"]]},shown,False)
        self.assertEqual(why,"EVIDENCE_NOT_PRESENT_IN_THIS_CALL")

    def test_compact_scientific_claim_binding_after_final_alias_resolution(self):
        e=evidence(2,"affinity","甲（Seed 7） 的Run 级模型预测 IC50-like 为 12.5 nM。",
                   "甲（Seed 7） 的模型预测无法单独证实实验活性。")
        s=init();s["call_count"]=2;s["evidence"]=[e]
        s["receipts"]=[{"tool":t} for t in ("pair_evidence","run_sources","report_sources")]
        body,shown=planner.projection(s)
        self.assertEqual(shown[e["id"]]["id"],"S1")
        self.assertNotIn(e["id"],planner.compact(body))
        obj={"action":"COMPLETE","s":"已核对。","f":["S1|甲·Seed 7：Run 级模型预测 IC50-like 12.5 nM。"],
             "l":["S1|甲·Seed 7：模型预测无法证实实验活性。"]}
        d=planner.validate(obj,s)
        self.assertEqual(d["status"],"ACCEPTED",d)
        self.assertEqual(d["claims"],[{"text":obj["f"][0].split("|")[1],"evidence_ids":[e["id"]]}])
        for wrong in ("S2|甲·Seed 7：Run 级模型预测 IC50-like 12.5 nM。",
                      "S1|甲·Seed 7：实验 IC50 12.5 nM。","S1|乙·Seed 7：Run 级模型预测 IC50-like 12.5 nM。"):
            self.assertEqual(planner.validate({**obj,"f":[wrong]},s)["status"],"CORRECTABLE")

    def test_objective_and_actual_thresholds_control_projection_without_case_constants(self):
        s=init(3)
        s["objective"]="打开已有报告，核对导出。"
        self.assertEqual(planner.coverage(s),["report_sources"])
        s["receipts"]=[{"tool":"report_sources"}]
        s["evidence"]=[evidence(99,"report","本研究已保存科研报告。")]
        self.assertIn("pair_evidence",planner.options(s)[1])
        self.assertEqual({f["function"]["name"] for f in planner.request_body(s)["tools"]},{"read_sources","submit_findings"})
        for i,v in enumerate((1.75,3.25,8.5,9)):
            e=evidence(i+1,"contacts",f"甲 与 乙的{v:g} Å 重原子距离 Jaccard 为 0.25。")
            e["threshold"]=v;s["evidence"].append(e)
        s["objective"]="比较本研究的结构接触。"
        self.assertEqual(planner.selected_thresholds(s),{1.75,3.25,8.5,9})
        s["objective"]="比较本研究 8.5 Å 和 9 Å 的结构接触。"
        self.assertEqual(planner.selected_thresholds(s),{8.5,9})
        self.assertEqual(planner.coverage(s),["pair_evidence"])

    def test_withdrawn_alias_is_never_reassigned(self):
        s=init();s["call_count"]=3
        s["evidence"]=[evidence(9,"affinity","预测来源。"),evidence(7,"report","档案来源。"),evidence(5,"fit","拟合来源。")]
        s["receipts"]=[{"tool":t,"evidence_ids":[e["id"]]} for e,t in zip(s["evidence"],("run_sources","report_sources","pair_evidence"))]
        self.assertEqual(list(planner.source_aliases(s).values()),["S1","S2","S3"])
        s["capability_allowlist"]=["run_sources","pair_evidence"]
        self.assertEqual(planner.source_aliases(s),{s["evidence"][0]["id"]:"S1",s["evidence"][2]["id"]:"S3"})
        obj={"action":"COMPLETE","s":"核对。","f":["S2|拟合来源。"],"l":[]}
        self.assertEqual(planner.validate(obj,s)["rejected_claims"][0]["reason"],"EVIDENCE_NOT_PRESENT_IN_THIS_CALL")

    def test_independent_compact_readings_cover_all_fields_without_cross_source_inference(self):
        cases=[(["甲 与 乙的3.25 Å 重原子距离接触交集/并集为 3/7。","甲 与 乙的3.25 Å 重原子距离共同可判定位点为 18 个。",
                 "甲 与 乙的3.25 Å 重原子距离 Jaccard 为 0.4286。"],"Jaccard 0.4286","Jaccard 0.9"),
               (["甲 的跨 Seed 模型预测 IC50-like 中位数为 12 nM。","甲 的跨 Seed 模型预测 IC50-like 范围为 3–19 nM。"],"中位12","中位13"),
               (["甲 与 乙 的 GLOBAL 受体拟合使用 31 个 Cα，RMSD 为 0.545 Å。"],"受体GLOBAL","配体GLOBAL")]
        for atoms,expected,bad in cases:
            compact=planner.evidence_excerpt(atoms)
            self.assertEqual(len(compact),1)
            self.assertIn(expected,compact[0])
            self.assertEqual(planner.proven_atoms(compact[0],atoms),set(atoms))
            self.assertFalse(planner.proven_atoms(compact[0].replace(expected,bad),atoms))

    def test_report_count_is_eight_files_not_two_locales(self):
        import hashlib
        blobs={};files={}
        for lang in ("zh","en"):
            files[lang]={}
            for kind in ("summary","archive"):
                files[lang][kind]={}
                for fmt in ("html","pdf"):
                    raw=f"synthetic {lang} {kind} {fmt}".encode()
                    h=hashlib.sha256(raw).hexdigest();blobs[h]=raw;files[lang][kind][fmt]=h
        result=science.published_documents(files,blobs.__getitem__)
        self.assertEqual(len(result),8)
        del files["zh"]["summary"]["html"]
        self.assertEqual(len(science.published_documents(files,blobs.__getitem__)),7)
        with self.assertRaisesRegex(HTTPException,"HASH_MISMATCH"):science.published_documents(files,lambda _:b"bad")

    def test_scoped_artifact_integrity(self):
        import hashlib
        raw=json.dumps({"research_id":RID}).encode();key=hashlib.sha256(raw).hexdigest()
        self.assertEqual(science.artifact(lambda _:raw,key,RID)["research_id"],RID)
        for k,r in (("0"*64,RID),(key,"different")):
            with self.assertRaises(HTTPException):science.artifact(lambda _:raw,k,r)

    def test_seed_comparison_does_not_pool_molecules(self):
        rows=[{"id":f"run{i}","ligand_name":name,"molecule_id":f"mol{i}"} for i,name in enumerate(["甲","乙"])]
        sums=[{"run_ids":[r["id"]],"valid_seed_count":3,"seeds":[7,13,17],"median_ic50_like_nm":v,
               "minimum_ic50_like_nm":v-1,"maximum_ic50_like_nm":v+2} for r,v in zip(rows,[40,100])]
        with patch.object(science.old,"rows",return_value=(rows,False)), \
             patch.object(science.m2_prediction_results,"qualified_read",side_effect=lambda x:x), \
             patch.object(science.views,"overview_summaries",return_value=sums):
            result,partial=science.run_observations(Mock(),RID,"seed_comparison",None)
        self.assertFalse(partial)
        self.assertEqual([r["label"] for r in result],["甲","乙"])
        self.assertNotIn("100",result[0]["text"])
        self.assertIn("39–42",result[0]["text"]);self.assertIn("99–102",result[1]["text"])


if __name__ == "__main__":
    unittest.main()
