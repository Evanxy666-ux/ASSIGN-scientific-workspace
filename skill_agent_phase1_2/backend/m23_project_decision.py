"""Study-scoped progress decisions. Provider input contains only approved status fields and local aliases."""
import json
import re
from fastapi import HTTPException
from .m23_agent_policy import official

READ_ACTIONS = {"inspect_progress", "track_job", "reconcile_job", "readback"}
ACTIONS = READ_ACTIONS | {"recover_registration", "report_progress", "request_review"}
GOALS = {"progress","blockers","safe_recovery","next_step","existing_result"}
COUNTS = {"registered_prediction_runs","registered_poses","completed_science_jobs","inflight_science_jobs",
          "verified_artifact_count","workflow_task_count","registered_report_snapshots","registered_completed_jobs","unresolved_science_jobs","running_workflow_tasks"}
FLAGS = {"goal_present","interrupted_registration","registration_complete","result_present","recoverable"}
STATES = {"NORMAL_PROGRESS","INTERRUPTED_REGISTRATION","RECOVERED","RECONCILE"}
TASK_GROUPS={"scientific_analysis","research_workflow"}
TASK_STATES={"COMPLETED","COMPLETE","PENDING","RUNNING","CLAIMED","QUEUED","BLOCKED","FAILED","SUCCEEDED","CANCELLED",
             "READY","WAITING","RESULT_COMPUTED_REGISTRATION_PENDING","UNRESOLVED","SKIPPED","UNKNOWN","NOT_STARTED","SUCCESS","DONE"}
PERMISSIONS = {"read_progress","track_tasks","reconcile_state","read_result","recover_registration","scientific_compute"}
SYSTEM = ("你是研究内的进度助手。每次调用一个 project_action。根据目标、实际观察、权限选择本轮动作。"
          "inspect_progress 查看当前研究已有记录；track_job 核对原任务及其产物；reconcile_job 核对状态不一致；"
          "recover_registration 仅为已完成且有可核验产物的原任务恢复登记，readback 主动重新读取原任务。"
          "report_progress 提交你的中文结论和下一步；request_review 交由用户判断具体限制。"
          "如果安全可恢复且用户要求处理，可自行选工具；操作回执之后请重新取证，再评价完成情况。"
          "存在未知时说明影响范围，继续检查独立证据。缺数据不等于故障，不推断完成比例。"
          "RESULT_COMPUTED_REGISTRATION_PENDING 表示计算已有有效结果、终态登记待恢复。UNRESOLVED 表示尚无足够证据确定当前状态。只有运行租约或执行证据可以支持正在运行。result_present 和 verified_artifact_count 指本次检查的真实产物，不代表全研究全部原件。"
          "goal_present 只说明研究已登记目标，不能据此声称完整项目计划或里程碑。"
          "每次仅发一个函数。why 写一句简短依据。报告填写 summary、next_step 和本次实际观察编号 basis。"
          "普通动作不需要结论字段。所有来源索引、数值与权限均来自当前研究。")
DESC = "选择当前研究的一项合法操作，或基于已读取观察提交进展与下一步。"

def require(ok, code):
    if not ok:
        raise HTTPException(422, code)

def intentions(objective):
    if not isinstance(objective,str) or not 2 <= len(objective.strip()) <= 300:
        raise HTTPException(422,"PROJECT_OBJECTIVE_REQUIRED")
    # Free text remains local; aliases are the only representation sent to the provider.
    rules=(("progress",r"进度|进展|到哪|哪一步|检查|做到|状态|progress|status|workflow"),
           ("blockers",r"异常|阻塞|卡住|受阻|问题|停滞|block|stuck|incident"),
           ("safe_recovery",r"能安全恢复的.{0,4}处理|(?:请|帮我|自动|直接).{0,6}(?:恢复|修复)|处理可以安全恢复的异常|(?:please |automatically |safely )(?:recover|repair)"),
           ("next_step",r"下一步|依据|next|recommend"),
           ("existing_result",r"接触|比较|证据|已有结果|产物|结果|overlap|contact|result"))
    tags=[tag for tag,pat in rules if re.search(pat,objective,re.I)]
    if "safe_recovery" in tags and re.search(r"不要|不得|不用|不必|暂不|仅查|仅看|只读|只查|只看|能否|是否可以|可否|do not|don.t|read.only|without",objective,re.I):
        tags.remove("safe_recovery")
    if not tags: raise HTTPException(422,"PROJECT_OBJECTIVE_OUTSIDE_APPROVED_CAPABILITIES")
    return tags

def safe_observation(raw):
    facts={}
    for k,v in raw["facts"].items():
        if k in FLAGS and type(v) is bool: facts[k]=v
        if k in COUNTS and type(v) is int and 0<=v<=100000000: facts[k]=v
    permissions={k:v for k,v in raw["permissions"].items() if k in PERMISSIONS and type(v) is bool}
    require(raw["status"] in STATES and permissions.get("scientific_compute") is False,"PROJECT_OBSERVATION_SCOPE")
    groups={}
    for t in raw.get("tasks",[]):
        status=str(t.get("status","")).upper()
        group=t.get("type");count=t.get("count")
        if group in TASK_GROUPS and type(count) is int and 0<=count<=100000000:
            key=(group,status if status in TASK_STATES else "UNKNOWN")
            groups[key]=groups.get(key,0)+count
    tasks=[[group,status,n] for (group,status),n in sorted(groups.items())]
    return {"status":raw["status"],"facts":facts,"permissions":permissions,"tasks":tasks}

def actions(s):
    history=s["observations"]
    if not history:return ["inspect_progress","request_review"]
    last=history[-1]
    if last.get("operation_ack"):return ["readback","request_review"]
    obs=safe_observation(last["raw"]); rights=obs["permissions"]; facts=obs["facts"]
    available=["report_progress","request_review"]
    taken={x["action"] for x in history}
    if rights.get("track_tasks") and "track_job" not in taken:available.append("track_job")
    if rights.get("reconcile_state") and (facts.get("interrupted_registration") or obs["status"]=="RECONCILE") and "reconcile_job" not in taken:
        available.append("reconcile_job")
    if rights.get("read_result") and "readback" not in taken:available.append("readback")
    if ("safe_recovery" in s["intents"] and facts.get("recoverable") and facts.get("result_present")
            and rights.get("recover_registration") and ("track_job" in taken or "reconcile_job" in taken)
            and "recover_registration" not in taken):
        available.append("recover_registration")
    return available

def fn(names):
    string={"type":"string"}
    p={"action":{"type":"string","enum":names},"why":string,"summary":string,"next_step":string,
       "basis":{"type":"array","items":string}}
    return {"type":"function","function":{"name":"project_action","description":DESC,"parameters":{
        "type":"object","properties":p,"required":["action","why"],"additionalProperties":False}}}

FEEDBACK = {"PROJECT_REPORT_NEEDS_OBSERVATION","PROJECT_WRONG_CITATIONS","PROJECT_MODEL_FORMAT","PROJECT_MODEL_TEXT",
            "PROJECT_INVALID_ACTION","PROJECT_RECOVERY_NOT_VERIFIED","PROJECT_NO_VERIFIED_PROGRESS",
            "PROJECT_UNSUPPORTED_PERCENTAGE","PROJECT_MISSING_CONCLUSION","PROJECT_OPEN_RECOVERY",
            "PROJECT_FALSE_COMPLETION","PROJECT_WRONG_COUNT","PROJECT_MODEL_TRUNCATED"}

def build_wire(s, limits):
    names=actions(s)
    notes=[]
    for i,x in enumerate(s["observations"]):
        v={"ref":"O"+str(i+1),"tool":x["action"]}
        if x.get("operation_ack"):
            v["ack"]="REGISTRATION_RECEIPT_SAVED"
        else:v.update(safe_observation(x["raw"]))
        notes.append(v)
    context={"goals":s["intents"],"observations":notes,"remaining":limits["max_calls"]-len(s["calls"]),
             "feedback":s.get("feedback","")}
    return {"model":official.MODEL_ID,"stream":False,"thinking":{"type":"disabled"},"max_tokens":min(limits["output_bound"],900),
            "messages":[{"role":"system","content":SYSTEM},{"role":"user","content":json.dumps(context,ensure_ascii=False,separators=(",",":"))}],
            "tools":[fn(names)],"tool_choice":{"type":"function","function":{"name":"project_action"}}}

def validate_wire(b):
    require(set(b)=={"model","stream","thinking","max_tokens","messages","tools","tool_choice"} and b["model"]==official.MODEL_ID
            and b["stream"] is False and b["thinking"]=={"type":"disabled"} and 0<b["max_tokens"]<=1000,"PROJECT_WIRE")
    require(len(b["messages"])==2 and b["messages"][0]=={"role":"system","content":SYSTEM} and b["messages"][1].keys()=={"role","content"}
            and b["messages"][1]["role"]=="user","PROJECT_WIRE_MESSAGES")
    names=b["tools"][0]["function"]["parameters"]["properties"]["action"]["enum"]
    require(names and set(names)<=ACTIONS and b["tools"]==[fn(names)] and b["tool_choice"]=={"type":"function","function":{"name":"project_action"}},"PROJECT_WIRE_TOOLS")
    ctx=json.loads(b["messages"][1]["content"])
    require(set(ctx)=={"goals","observations","remaining","feedback"} and set(ctx["goals"])<=GOALS and ctx["goals"]
            and type(ctx["remaining"]) is int and 1<=ctx["remaining"]<=16 and ctx["feedback"] in FEEDBACK|{""},"PROJECT_WIRE_CONTEXT")
    for i,x in enumerate(ctx["observations"]):
        require(x.get("ref")=="O"+str(i+1) and x.get("tool") in ACTIONS,"PROJECT_WIRE_OBSERVATION")
        if "ack" in x:
            require(set(x)=={"ref","tool","ack"} and x["tool"]=="recover_registration" and x["ack"]=="REGISTRATION_RECEIPT_SAVED","PROJECT_WIRE_RECEIPT")
        else:
            require(set(x)=={"ref","tool","status","permissions","facts","tasks"} and x["status"] in STATES
                    and set(x["facts"])<=COUNTS|FLAGS and all(type(v) is (int if k in COUNTS else bool) for k,v in x["facts"].items())
                    and all(isinstance(t,list) and len(t)==3 and t[0] in TASK_GROUPS and t[1] in TASK_STATES
                            and type(t[2]) is int and 0<=t[2]<=100000000 for t in x["tasks"])
                    and set(x["permissions"])<=PERMISSIONS and all(type(v) is bool for v in x["permissions"].values()),"PROJECT_WIRE_FIELDS")
    return True

def decode(answer,s):
    require(isinstance(answer,dict) and len(answer.get("choices") or [])==1,"PROJECT_MODEL_FORMAT")
    c=answer["choices"][0]
    require(c.get("finish_reason")!="length","PROJECT_MODEL_TRUNCATED")
    calls=c.get("message",{}).get("tool_calls") or []
    require(len(calls)==1 and calls[0].get("function",{}).get("name")=="project_action","PROJECT_MODEL_FORMAT")
    try:row=json.loads(calls[0]["function"]["arguments"])
    except (TypeError,ValueError,KeyError):raise HTTPException(422,"PROJECT_MODEL_FORMAT") from None
    require(isinstance(row,dict) and set(row)<={"action","why","summary","next_step","basis"},"PROJECT_MODEL_FORMAT")
    action=row.get("action")
    require(action in actions(s),"PROJECT_INVALID_ACTION")
    for key in ("why","summary","next_step"):
        val=row.get(key,"")
        require(isinstance(val,str) and len(val)<=550 and not re.search(r"https?://|sk-[A-Za-z0-9]|Bearer\s+\S+|-----BEGIN",val,re.I),"PROJECT_MODEL_TEXT")
    require(row.get("why","").strip(),"PROJECT_MODEL_TEXT")
    refs=row.get("basis",[])
    require(isinstance(refs,list) and all(isinstance(x,str) for x in refs) and set(refs)<={
            "O"+str(i+1) for i in range(len(s["observations"]))},"PROJECT_WRONG_CITATIONS")
    if action=="report_progress":
        require(refs and row.get("summary","").strip() and row.get("next_step","").strip(),"PROJECT_MISSING_CONCLUSION")
        last=s["observations"][-1];require(not last.get("operation_ack"),"PROJECT_RECOVERY_NOT_VERIFIED")
        facts=last["raw"]["facts"]; state=last["raw"]["status"]
        text=row["summary"]+row["next_step"]
        for key,pattern in (
                ("registered_prediction_runs",r"(\d+)\s*(?:个|条|项)?(?:已登记的?|已保存的?)?(?:预测\s*Run|预测运行)"),
                ("registered_poses",r"(\d+)\s*(?:个|条|项)?(?:已登记的?|已保存的?)?(?:构象|Pose)"),
                ("verified_artifact_count",r"(\d+)\s*(?:个|条|项|份)?已核验的?(?:原件|产物)")):
            for n in re.findall(pattern,row["summary"],re.I):
                require(facts.get(key)==int(n),"PROJECT_WRONG_COUNT")
        require(not re.search(r"(?:完成率|完成度|已完成进度|完成百分比)\D{0,5}\d+(?:\.\d+)?\s*%",text),"PROJECT_UNSUPPORTED_PERCENTAGE")
        if "safe_recovery" in s["intents"] and state=="INTERRUPTED_REGISTRATION" and facts.get("recoverable"):
            raise HTTPException(422,"PROJECT_OPEN_RECOVERY")
        if any(x.get("operation_ack") for x in s["observations"]):
            require(last["action"]=="readback" and state=="RECOVERED" and facts.get("registration_complete") and
                    "O"+str(len(s["observations"])) in refs,"PROJECT_RECOVERY_NOT_VERIFIED")
        if state!="RECOVERED":
            require(not re.search(r"已(?:成功)?恢复.{0,8}(?:登记|注册)|已(?:完成|修复).{0,4}(?:故障|异常)",row["summary"]),"PROJECT_FALSE_COMPLETION")
    return {k:row[k] for k in ("action","why","summary","next_step","basis") if k in row}
