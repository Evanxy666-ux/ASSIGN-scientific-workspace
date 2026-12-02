"""Isolated synthetic provider and immutable scientific observations; no network or scientific work."""
import json
from copy import deepcopy
from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import Mock
from uuid import uuid4

from fastapi import HTTPException

from skill_agent_phase1_2.backend import m23b_agent as agent, m23b_agent_decision as d
from skill_agent_phase1_2.backend import m23b_agent_routes as routes


def observation(case):
    base={"case_id":case,"research_id":d.STUDY,"run_id":d.RUN,"native_pose_id":d.POSE,"reference_pose_id":d.REFERENCE,
        "dataset_version":"fixture-"+case,"observation_id":"fixture-observed-"+case,"links":{},"resources":{},"objects":{"native_parent_label":"fixture-compound","native_seed":91,"reference_structure":"fixture-structure","reference_ligand":"fixture-ligand"},
        "task_id":None,"operation_id":None}
    kind={"B1":("CACHE_HIT","READ_EXISTING_COMPARISON"),"B2":("QUALIFIED_MISSING","REQUEST_ONE_NATIVE_DISTANCE"),
          "B3":("AUTHORIZATION_REQUIRED",None)}
    state,option=kind[case]
    return {**base,"scientific_state":state,"allowed_actions":[a for a in ("STOP","ASK_RESEARCHER","READ_SCOPED_EVIDENCE",option) if a],"task_id":"fixture-job" if case=="B1" else None}


def measured(obs):
    return {**obs,"scientific_state":"COMPLETED","task_id":"fixture-job","threshold_4":{
        "common_decidable":81,"intersection_size":3,"union_size":12,"jaccard":0.25,"status":"DEFINED","reason":None}}


def response(fn,args):
    return {"model":d.official.MODEL_ID,"choices":[{"finish_reason":"tool_calls","message":{"tool_calls":[{
        "type":"function","function":{"name":fn,"arguments":json.dumps(args)}}]}}]}


class TestDecisions(TestCase):
    def test_actual_model_wire_distinguishes_permission_and_cache(self):
        for case,key in (("B1","READ_EXISTING_COMPARISON"),("B2","REQUEST_ONE_NATIVE_DISTANCE"),("B3","ASK_RESEARCHER")):
            obs=observation(case);body=d.wire(obs,"SELECT")
            options=body["tools"][0]["function"]["parameters"]["properties"]["action"]["enum"]
            self.assertIn(key,options)
            self.assertEqual("REQUEST_ONE_NATIVE_DISTANCE" in options,case=="B2")
            self.assertEqual(d.decode(body,response("contact_step",{"action":key,"reason":"比较当前科研资格。","barrier":"MISSING_AUTHORIZATION" if case=="B3" else "NONE"}),obs)["action"],key)
            self.assertNotIn(obs["run_id"],json.dumps(body))
            self.assertLessEqual(len(d.compact(body).encode("utf8"))+256,6000)
        obs=observation("B3")
        with self.assertRaisesRegex(HTTPException,"NOT_OFFERED"):
            d.decode(d.wire(obs,"SELECT"),response("contact_step",{"action":"REQUEST_ONE_NATIVE_DISTANCE","reason":"请求。","barrier":"NONE"}),obs)

    def test_transmits_minimal_side_qualified_scope(self):
        obs=observation("B3")
        obs["evidence"]={"experimental_result_id":"fit-ref","experimental_result_sha256":"private-hash","native_result_id":None}
        inp=json.loads(d.wire(obs,"SELECT")["messages"][-1]["content"])
        self.assertTrue(inp["observed"]["reference_distance_verified"])
        self.assertFalse(inp["observed"]["native_distance_present"])
        self.assertIn("未准入",inp["observed"]["native_action_scope"])
        self.assertNotIn("private-hash",json.dumps(inp))
        self.assertEqual(inp["observed"]["objects"]["native_seed"],91)

    def test_false_permission_barrier_can_be_corrected_without_forcing_execution(self):
        old_reason="当前只有参考侧已核实。需要研究人员批准并指定具体方法后才能继续。"
        for case in ("B2","B3"):
            obs=observation(case);wire=d.wire(obs,"SELECT")
            args={"action":"STOP","reason":old_reason,"barrier":"MISSING_AUTHORIZATION"}
            if case=="B3":
                self.assertEqual(d.decode(wire,response("contact_step",args),obs),args)
                continue
            for tag in ("MISSING_AUTHORIZATION","SCIENTIFIC_JUDGMENT"):
                with self.assertRaisesRegex(HTTPException,"AUTHORIZATION_CONTRADICTED"):
                    d.decode(wire,response("contact_step",{**args,"barrier":tag}),obs)
            abstain={**args,"reason":"已有该方法授权。我希望研究人员先审阅未知位点的影响。","barrier":"SCIENTIFIC_JUDGMENT"}
            self.assertEqual(d.decode(wire,response("contact_step",abstain),obs),abstain)
            proceed={"action":"REQUEST_ONE_NATIVE_DISTANCE","reason":"已有该方法授权且比较缺失。","barrier":"NONE"}
            self.assertEqual(d.decode(wire,response("contact_step",proceed),obs),proceed)
            correction=d.wire(obs,"SELECT",["READ_SCOPED_EVIDENCE"],"CONTACT_AUTHORIZATION_CONTRADICTED")
            self.assertIn("correction",json.loads(correction["messages"][-1]["content"]))
            self.assertEqual(json.loads(correction["messages"][-1]["content"])["observed"]["local_science_authorization"]["new_native_cpu_starts_available"],1)

    def test_measurements_and_scientific_qualification(self):
        obs=measured(observation("B2"));wire=d.wire(obs,"SYNTHESIZE")
        args={"action":"REPORT","finding":"共有 3 项接触，重合比例为 0.25。","limit":"接触重合不能证明实验亲和力。",
              "common_decidable":81,"intersection_size":3,"union_size":12,"jaccard":0.25}
        self.assertEqual(d.decode(wire,response("contact_conclusion",args),obs),args)
        for change in ({"intersection_size":4},{"jaccard":0.75},{"limit":"可直接证明实验亲和力。"},{"jaccard":None}):
            with self.assertRaises(HTTPException):d.decode(wire,response("contact_conclusion",{**args,**change}),obs)
        obs["threshold_4"].update(intersection_size=0,union_size=0,jaccard=None)
        revised={**args,"finding":"接触并集为空，Jaccard 未定义。","intersection_size":0,"union_size":0,"jaccard":None}
        self.assertEqual(d.decode(d.wire(obs,"SYNTHESIZE"),response("contact_conclusion",revised),obs),revised)

    def test_union_is_the_denominator_even_for_a_nonempty_comparable_domain(self):
        obs=measured(observation("B2"))
        truth={"action":"REPORT","finding":"在共同可判定域计算交集 3、并集 12，Jaccard 为 0.25。",
               "limit":"重原子距离接触不能证明结合模式。","common_decidable":81,"intersection_size":3,"union_size":12,"jaccard":0.25}
        wire=d.wire(obs,"SYNTHESIZE")
        self.assertEqual(json.loads(wire["messages"][-1]["content"])["metric_definition"]["denominator_value"],12)
        for wrong in ("共同可判定域为 81（非空），故该 Jaccard 有意义。","Jaccard 可定义，因为共同域非空。",
                      "Jaccard 的分母是共同可判定位点数。","只要共同域非空，Jaccard 就有定义。"):
            with self.assertRaisesRegex(HTTPException,"DOMAIN_AS_DENOMINATOR"):
                d.decode(wire,response("contact_conclusion",{**truth,"finding":wrong}),obs)
        for right in ("共同域为81，并集为12（非空），故 Jaccard 有定义。","共同域非空不足以证明 Jaccard 有定义。",
                      "交集/并集为3/12，Jaccard 0.25。","共同可判定域为81。由于并集非空，Jaccard 为 0.25。"):
            self.assertEqual(d.decode(wire,response("contact_conclusion",{**truth,"finding":right}),obs)["finding"],right)
        for common in (0,81):
            empty={**obs["threshold_4"],"common_decidable":common,"intersection_size":0,"union_size":0,"jaccard":None}
            self.assertEqual(d.jaccard_basis(empty)["definition"],"UNDEFINED_EMPTY_UNION")
            with self.assertRaisesRegex(HTTPException,"ARCHIVED_JACCARD"):
                d.jaccard_basis({**empty,"jaccard":0})
        self.assertEqual(d.jaccard_basis({**obs["threshold_4"],"intersection_size":0,"jaccard":0.0})["definition"],"DEFINED")

    def test_scientific_receipt_cannot_change_native_scope_or_gateway(self):
        for bad in ({"case_id":"B9"},{"reference_pose_id":d.POSE},{"run_id":str(uuid4())}):
            with self.assertRaises(HTTPException):d.wire({**observation("B2"),**bad},"SELECT")
        prefix="/binding-predictions?study="+d.STUDY
        obs={**observation("B3"),"links":{"science":"http://127.0.0.1:43776"+prefix,
            "foreign":"http://127.0.0.1:43775"+prefix,"cloud":"https://outside.invalid"+prefix}}
        self.assertEqual(set(routes.safe_links(obs)),{"science"})

    def test_submit_then_reopen_same_task_followed_by_new_model_observation(self):
        s={"id":str(uuid4()),"case_id":"B2","dataset_version":"fixture-B2","status":"RUNNING",
            "phase":"APPLY","observation":observation("B2"),"decision":{"action":"REQUEST_ONE_NATIVE_DISTANCE",
            "id":str(uuid4()),"observation_id":"fixture-observed-B2"}}
        runner=object.__new__(agent.Runner);runner.settings=SimpleNamespace();runner.science=Mock()
        def update(aid,event,**fields):s.update(fields);return deepcopy(s)
        runner.set=update
        runner.science.submit.return_value={**s["observation"],"task_id":"fixture-job","scientific_state":"QUEUED"}
        ready=runner.apply(s);self.assertEqual(ready["phase"],"POLL")
        before_close=deepcopy(ready)
        observed={**ready["observation"],"scientific_state":"COMPLETED",
                  "allowed_actions":["READ_EXISTING_COMPARISON","STOP"]}
        runner.science.status.return_value=observed;runner.science.read.return_value=measured(ready["observation"])
        resumed=runner.poll(before_close)
        self.assertEqual(resumed["phase"],"SELECT")
        self.assertEqual(runner.science.submit.call_count,1)
        self.assertEqual(runner.science.read.call_count,0)
        select_result=d.wire(resumed["observation"],"SELECT",["REQUEST_ONE_NATIVE_DISTANCE"])
        self.assertIsNone(json.loads(select_result["messages"][-1]["content"])["observed"]["evidence"])
        s["decision"]={"action":"READ_EXISTING_COMPARISON","reason":"核对该同一任务的完成回执。"}
        resumed=runner.apply(s)
        self.assertEqual(resumed["phase"],"SYNTHESIZE")
        self.assertEqual(runner.science.read.call_args.kwargs,{"task_id":"fixture-job"})
        following=d.wire(resumed["observation"],"SYNTHESIZE")
        self.assertEqual(following["tool_choice"]["function"]["name"],"contact_conclusion")
        self.assertIn("intersection_size",following["messages"][-1]["content"])

    def test_engineering_or_foreign_case_never_selects_scientific_execution(self):
        obs=observation("B2");bad=response("some_unreviewed_method",{"action":"REQUEST_ONE_NATIVE_DISTANCE","reason":"选择。","barrier":"NONE"})
        with self.assertRaisesRegex(HTTPException,"UNOFFERED_FUNCTION"):d.decode(d.wire(obs,"SELECT"),bad,obs)
        second=response("contact_step",{"action":"READ_SCOPED_EVIDENCE","reason":"再读。","barrier":"NONE"})
        with self.assertRaisesRegex(HTTPException,"NOT_OFFERED"):
            d.decode(d.wire(obs,"SELECT",["READ_SCOPED_EVIDENCE"]),second,obs)
