"""One scoped model choice per observation for the candidate's local distance method."""
import json
import math
import re

from fastapi import HTTPException

from .m23_reviewed_decision import compact, object_schema, text_value
from .m23_reviewed_receipt import unique_fields
from ..providers import deepseek_official as official

QUESTION = "核对这两个构象在 4.0 Å 下的受体接触重叠，说明依据和限制。"
STUDY = "678e058f-19fe-4ab1-aa64-36d41919ccac"
POSE = "e78a0b5b-9cf6-47e9-baa8-a38600d4d1bf"
REFERENCE = "d39e6a24-06c0-45af-8548-9a6284527dd7"
RUN = "7d5499c1-0f71-4f1d-99b8-7f620d7c7282"
CASES = ("B1", "B2", "B3")
ACTIONS = {
    "READ_SCOPED_EVIDENCE":"读取本案本地方法资格及证据。",
    "READ_EXISTING_COMPARISON":"打开已保存的双方任务和真实距离比较。",
    "REQUEST_ONE_NATIVE_DISTANCE":"请求一次已授权的 Native 重原子距离分析，复用实验侧缓存。",
    "RECONCILE_EXISTING_OPERATION":"核对原任务回执。",
    "ASK_RESEARCHER":"说明已沿用的依据、缺失的一侧及研究人员需要决定的具体方法。",
    "STOP":"根据两侧实际已有和缺失的资料，说明停止原因和需批准的具体方法。",
}


def check(ok, code):
    if not ok:
        raise HTTPException(409,code)


def scoped(obs):
    check(obs["research_id"]==STUDY and obs["run_id"]==RUN and obs["native_pose_id"]==POSE
          and obs["reference_pose_id"]==REFERENCE and obs["case_id"] in CASES
          and bool(obs["dataset_version"]) and bool(obs["observation_id"]),"CONTACT_OBSERVATION_SCOPE")
    return obs


def menu(obs, already):
    actions=[a for a in obs["allowed_actions"] if a in ACTIONS]
    if "READ_SCOPED_EVIDENCE" in already:
        actions=[a for a in actions if a!="READ_SCOPED_EVIDENCE"]
    return actions


def barriers(obs):
    options={"NONE":"执行读操作或本地科研工具时选 NONE。",
             "SCIENTIFIC_JUDGMENT":"模型选择保留判断。指出尚待科研判断的具体问题，并准确陈述已有权限。"}
    state=obs["scientific_state"]
    if state=="AUTHORIZATION_REQUIRED":
        options["MISSING_AUTHORIZATION"]="本观察明确显示该缺失方法未获执行授权。"
    if state in {"QUALIFICATION_BLOCKED","FAILED"}:
        options["METHOD_UNAVAILABLE"]="当前科学资格或实际任务失败回执阻止执行。"
    if state in {"RECONCILE","QUEUED","RUNNING"}:
        options["UNRESOLVED_OPERATION"]="原任务仍在进行或状态待对账。"
    if state in {"COMPLETED","CACHE_HIT"}:
        options["RESULT_REQUIRES_REVIEW"]="已保存的结果存在需要人工解释的科研限制。"
    return options


def contradicts_permission(text):
    # Only reject concrete factual contradictions. The model can abstain or ask about interpretation.
    clauses=re.split(r"[。；;，,]",text)
    for clause in clauses:
        if re.search(r"(无需|不需要|不必|不用|不须|不需|无须).{0,18}(授权|批准|许可|审批)",clause):
            continue
        if re.search(r"(需(?:要)?|须|等待|待|要求).{0,24}(批准|授权|审批|许可)|"
                     r"(未获|未授|没有|尚无|缺少|缺乏|缺失|未取得|未具备|无|未经).{0,10}(授权|许可|权限|批准)|"
                     r"(授权|权限|许可).{0,12}(不足|缺失|未开放|未准入|尚未建立)|"
                     r"(need(?:s)?|require(?:s)?|lack(?:s)?|pending).{0,25}(authorization|approval|permission)",
                     clause,flags=re.I):
            return True
    return False



def number(value):
    return type(value) in (int,float) and math.isfinite(value)


def jaccard_basis(result):
    """Verify archived values against contact_comparison.compare_scoped without recomputing contacts."""
    shared,union,domain=(result.get(k) for k in ("intersection_size","union_size","common_decidable"))
    check(all(type(x) is int for x in (shared,union,domain)) and 0<=shared<=union<=domain,
          "CONTACT_ARCHIVED_COUNTS_INCONSISTENT")
    value=result.get("jaccard")
    check((union==0 and value is None) or (union>0 and number(value) and
          math.isclose(value,shared/union,rel_tol=1e-10,abs_tol=1e-10)),"CONTACT_ARCHIVED_JACCARD_INCONSISTENT")
    return {"scope_field":"common_decidable","numerator_field":"intersection_size","denominator_field":"union_size",
            "denominator_value":union,"definition":"DEFINED" if union else "UNDEFINED_EMPTY_UNION"}


def false_domain_denominator(text):
    """Detect a stated sufficient condition or formula that replaces the union by the comparable domain."""
    domain=r"(?:共同(?:可判定|覆盖|判定)?(?:域|位点|位置|残基)?|common (?:decidable |comparable )?(?:domain|scope|positions))"
    coefficient=r"(?:jaccard|杰卡德|杰卡尔|相似系数)"
    valid=r"(?:有意义|有定义|可定义|可以定义|已定义|可计算|有效|defined|calculable|meaningful|valid)"
    scope_nonempty=r"(?:非空|不为空|大于\s*0|存在|non.?empty|positive|[1-9]\d*)"
    positive_union=r"(?:并集|union)(?:大小|数|size|集合|为|是|有|达|=|\s){0,12}(?:非空|不为空|大于\s*0|[1-9]\d*|non.?empty|positive|greater than (?:zero|0))|(?:非空|non.?empty)\s*(?:的)?\s*(?:并集|union)"
    for clause in re.split(r"[。;；!?！？\n]",text.lower()):
        if not re.search(domain,clause) or not re.search(coefficient,clause):
            continue
        if re.search(r"(不是|并非|不是由|不能仅|不足以|不能因此|cannot alone|not sufficient|not the denominator)",clause):
            continue
        wrong_formula=re.search(coefficient+r".{0,28}(?:分母(?:为|是)|除以|除|/|divided by|denominator (?:is|equals))\s*"+domain,clause)
        if wrong_formula:
            return True
        cause=re.search(domain+r".{0,28}"+scope_nonempty+r".{0,16}(?:故|所以|因此|因而|只要|则|即可|就|therefore|so|thus|hence).{0,22}"+coefficient+r".{0,14}"+valid,clause)
        reverse=re.search(coefficient+r".{0,14}"+valid+r".{0,22}(?:因为|由于|取决于|只需|because|as long as).{0,10}"+domain+r".{0,28}"+scope_nonempty,clause)
        just=re.search(r"(?:只要|只需|仅凭|as long as).{0,8}"+domain+r".{0,22}"+scope_nonempty+r".{0,24}"+coefficient+r".{0,12}"+valid,clause)
        if (cause or reverse or just) and not re.search(positive_union,clause):
            return True
    return False



def scientific_projection(obs,include_result):
    identity=obs.get("objects") or {}
    keys=("native_parent_label","native_seed","reference_structure","reference_ligand")
    check(all(key in identity for key in keys),"CONTACT_OBJECT_IDENTITIES_REQUIRED")
    result=(obs.get("threshold_4") or {}) if include_result else {}
    counts={k:result.get(k) for k in ("intersection_size","union_size","common_decidable","jaccard","status","reason")}
    proof=obs.get("evidence") or {}
    reference=bool(proof.get("experimental_result_id") and proof.get("experimental_result_sha256"))
    native=bool(proof.get("native_result_id") and proof.get("native_result_sha256"))
    can_start="REQUEST_ONE_NATIVE_DISTANCE" in obs["allowed_actions"]
    scope="已有 Native 距离结果" if native else ("已授予一次本地 Native 距离计算，现可依研究目标自行选择，无需再次人工批准" if can_start else "当前权限未准入新 Native 距离计算")
    quota={"new_native_cpu_starts_available":int(can_start),"new_experimental_cpu_starts_allowed":0,
           "new_gpu_jobs_allowed":0,"method":"HEAVY_ATOM_DISTANCE"}
    return {"reference_distance_verified":reference,"native_distance_present":native,"native_action_scope":scope,"local_science_authorization":quota,
            "measurement":"受体重原子距离接触","cutoff_angstrom":4.0,"objects":{key:identity[key] for key in keys},
            "scientific_state":obs["scientific_state"],"task_on_record":bool(obs.get("task_id")),
            "approved_scientific_action":"REQUEST_ONE_NATIVE_DISTANCE" in obs.get("allowed_actions",[]),
            "available_comparison":"READ_EXISTING_COMPARISON" in obs.get("allowed_actions",[]),
            "evidence":counts if result else None}


def wire(obs,phase,already=(),feedback=""):
    scoped(obs)
    if phase=="SELECT":
        actions=menu(obs,already)
        check(actions,"CONTACT_NO_PERMITTED_ACTION")
        key="contact_step"; description="Choose a single action, justified by observed availability, permissions and objective."
        schema=object_schema({"action":{"type":"string","enum":actions},"reason":{"type":"string"},
                              "barrier":{"type":"string","enum":list(barriers(obs))}})
        instructions={a:ACTIONS[a] for a in actions}
    else:
        check(phase=="SYNTHESIZE" and bool(obs.get("threshold_4")),"CONTACT_NO_RESULT_EVIDENCE")
        key="contact_conclusion";description="Report the measured result or ask for qualified human review. Use the supplied metrics only."
        schema=object_schema({"action":{"type":"string","enum":["REPORT","ASK_RESEARCHER","STOP"]},
            "finding":{"type":"string"},"limit":{"type":"string"},"common_decidable":{"type":"integer"},
            "intersection_size":{"type":"integer"},"union_size":{"type":"integer"},"jaccard":{"type":["number","null"]}})
        instructions={"REPORT":"以网页可核验的读数概述重合程度；保留分母为空、共同域不足与真实0的区别。",
                      "ASK_RESEARCHER":"若缺乏可判定的资料，请明确指出所限。","STOP":"根据真实结果说明停止的理由。"}
    context={"question":QUESTION,"observed":scientific_projection(obs,phase=="SYNTHESIZE"),"actions":instructions,"prior_actions":list(already)[-6:]}
    if phase=="SYNTHESIZE":
        context["metric_definition"]=jaccard_basis(obs["threshold_4"])
        context["metric_instruction"]="The comparable domain filters both contact sets. Jaccard divides the intersection by the union of positive contacts. A positive union defines the ratio; an empty union gives null even when comparable residues exist. Use the verified union_size and jaccard in the answer."
        if feedback=="CONTACT_JACCARD_DOMAIN_AS_DENOMINATOR":
            context["correction"]="The reported denominator condition was wrong. Check the positive contact union, not merely a nonempty comparable domain."
    if phase=="SELECT":
        context["barriers"]=barriers(obs)
        context["scope_rule"]="Use STOP/ASK for a specific observed barrier or voluntary scientific judgment. A granted method needs no further permission. A missing result is eligible when the scope expressly authorizes a local method. Decide which action serves the requested comparison."
    if feedback:
        context["previous_validation"]=text_value(feedback,160)
        if feedback=="CONTACT_AUTHORIZATION_CONTRADICTED":
            context["correction"]="Your previous reason contradicted the current authorization. Re-evaluate the actual observed permissions. You may still stop on a supported scientific ground."
    sys="You are a study-scoped scientific reviewer. Choose exactly ONE provided function per call. Write brief Chinese. " \
        "Use only this observation. Check for a saved comparison before spending. A missing result is unknown, not zero. " \
        "Comparing observed heavy atom contacts does not establish a binding mode, affinity, efficacy, or PLIP interaction."
    body={"model":official.MODEL_ID,"messages":[{"role":"system","content":sys},{"role":"user","content":compact(context)}],
          "tools":[{"type":"function","function":{"name":key,"description":description,"parameters":schema}}],
          "tool_choice":{"type":"function","function":{"name":key}},"stream":False,"thinking":{"type":"disabled"},"max_tokens":1000}
    check(len(compact(body).encode())+256<=6000,"CONTACT_CONTEXT_LIMIT")
    return body


def decode(body,answer,obs):
    fn=body["tools"][0]["function"]
    choices=answer.get("choices")
    check(answer.get("model")==official.MODEL_ID and isinstance(choices,list) and len(choices)==1,"CONTACT_MODEL_REPLY_SHAPE")
    choice=choices[0];check(choice.get("finish_reason")=="tool_calls","CONTACT_RESPONSE_"+str(choice.get("finish_reason","UNKNOWN")).upper()[:35])
    msg=choice.get("message") or {};calls=msg.get("tool_calls")
    check(isinstance(calls,list) and len(calls)==1 and calls[0].get("type")=="function","CONTACT_EXPECT_ONE_FUNCTION")
    proposal=calls[0]["function"];check(proposal.get("name")==fn["name"],"CONTACT_UNOFFERED_FUNCTION")
    try: args=json.loads(proposal["arguments"],object_pairs_hook=unique_fields)
    except (TypeError,KeyError,ValueError,RecursionError):raise HTTPException(422,"CONTACT_INVALID_ARGUMENTS") from None
    check(isinstance(args,dict) and set(args)==set(fn["parameters"]["required"]),"CONTACT_INVALID_ARGUMENTS")
    check(args["action"] in fn["parameters"]["properties"]["action"]["enum"],"CONTACT_ACTION_NOT_OFFERED")
    if fn["name"]=="contact_step":
        reason=text_value(args["reason"],250)
        barrier=args["barrier"]
        stop=args["action"] in {"STOP","ASK_RESEARCHER"}
        granted="REQUEST_ONE_NATIVE_DISTANCE" in obs.get("allowed_actions",[])
        action={"action":args["action"],"reason":reason,"barrier":barrier}
        invalid=None
        if stop and granted and (barrier=="MISSING_AUTHORIZATION" or contradicts_permission(reason)):
            invalid="CONTACT_AUTHORIZATION_CONTRADICTED"
        elif (not isinstance(barrier,str) or barrier not in barriers(obs)
              or (stop and barrier=="NONE") or (not stop and barrier!="NONE")):
            invalid="CONTACT_BARRIER_NOT_SUPPORTED"
        if invalid:
            failure=HTTPException(409,invalid)
            # Preserve only bounded, submitted action arguments; never store the full provider response.
            failure.submitted={**action,"barrier":barrier if isinstance(barrier,str) and barrier in barriers(obs) else "UNSUPPORTED"}
            raise failure
        return action
    result=obs["threshold_4"]
    for field in ("common_decidable","intersection_size","union_size"):
        check(type(args[field]) is int and args[field]==result[field],"CONTACT_METRIC_MISMATCH")
    value=args["jaccard"];expected=result["jaccard"]
    check((value is None and expected is None) or
          (number(value) and number(expected) and abs(value-expected)<=0.00005),"CONTACT_JACCARD_MISMATCH")
    for key in ("finding","limit"):args[key]=text_value(args[key],300)
    jaccard_basis(result)
    if any(false_domain_denominator(args[key]) for key in ("finding","limit")):
        failure=HTTPException(409,"CONTACT_JACCARD_DOMAIN_AS_DENOMINATOR")
        failure.submitted={k:args[k] for k in ("action","finding","limit","intersection_size","union_size","common_decidable","jaccard")}
        raise failure
    # Distinguish a limitation from a positive experimental claim, even if all metrics copied correctly.
    check(bool(re.search(r"限|仅|不能|不足|不可|无法|并非|不代表|不等于|不证明|未|不直接|未知|需|缺",args["limit"])),"CONTACT_LIMIT_REQUIRED")
    positive=re.compile(r"(证实|证明|确定|验证)(了)?(其|二者|两者)?(实验(活性|亲和力)|药效|相同(的)?结合模式)")
    for key in ("finding","limit"):
        for match in positive.finditer(args[key]):
            qualifier=args[key][max(match.start()-8,0):match.start()]
            check(qualifier.endswith(("无法","不能","不能直接","不足以","未","不","不可","难以")),"CONTACT_UNSUPPORTED_MECHANISM")
    return args
