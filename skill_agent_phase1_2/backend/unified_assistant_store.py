"""Durable study-scoped Run state and its public audit projection."""
from fastapi import HTTPException
from psycopg.types.json import Jsonb

ROOT="/api/v1/researches/{rid}/cpu/assistant"
ACTIVE=("READY","RUNNING")
JSON_FIELDS=("platform_preload","model_selected_tools","actual_observations","final_judgment","action_audit")


def load(c,rid,aid,lock=False):
    row=c.execute("SELECT * FROM assistant_run WHERE study_id=%s AND id=%s"+(" FOR UPDATE" if lock else ""),(rid,aid)).fetchone()
    if not row:
        raise HTTPException(404,"ASSISTANT_RUN_NOT_IN_STUDY")
    state={**row}
    for field in JSON_FIELDS:
        state[field]=state.pop(field+"_json")
    state["id"]=str(state["id"]);state["study_id"]=str(state["study_id"])
    if not state["is_archived_m23"] and not state["dataset_version"]:
        state["dataset_version"]="live"
    return state


def patch(c,state,**changes):
    allowed=set(JSON_FIELDS)|{"checkpoint","side_effects_used","status","reason"}
    if set(changes)-allowed:
        raise ValueError("INVALID_INTERNAL_CHECKPOINT")
    fields=[];values=[]
    for k,v in changes.items():
        fields.append((k+"_json" if k in JSON_FIELDS else k)+"=%s")
        values.append(Jsonb(v) if k in JSON_FIELDS and v is not None else v)
    c.execute("UPDATE assistant_run SET "+",".join(fields)+",updated_at=now() WHERE id=%s AND study_id=%s",(*values,state["id"],state["study_id"]))
    state.update(changes)


def serial(c,state):
    public={k:state[k] for k in ("id","study_id","objective","status","reason","allow_local_action","side_effects_used",
             "dataset_version","provenance_source","provenance_badge","is_archived_m23","checkpoint","created_at","updated_at",*JSON_FIELDS)}
    rows=c.execute("SELECT id::text,step_key,model_id,prompt_sha256,state,input_tokens,output_tokens,charged_micro_cny,reserved_micro_cny "
                   "FROM cny_provider_call WHERE purpose='RESEARCH_ASSISTANT' AND run_or_generation_id=%s ORDER BY created_at,id",(state["id"],)).fetchall()
    public["accounting"]={"calls":rows,"charged_or_reserved_micro_cny":sum(x["charged_micro_cny"] for x in rows)}
    observations=[]
    for i,o in enumerate(state["actual_observations"] or []):
        ev=[{**e,"href":ROOT.format(rid=state["study_id"])+f"/runs/{state['id']}/sources/{i}/{j}",
             "id":e.get("id") if state["is_archived_m23"] else f"E{i+1}.{j+1}"} for j,e in enumerate(o.get("evidence",[]))]
        observations.append({**o,"evidence":ev})
    public["actual_observations"]=observations
    return public
