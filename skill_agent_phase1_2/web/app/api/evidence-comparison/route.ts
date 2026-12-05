import { digest, parseComparison, sourcePath, uuid, type ComparisonLocation } from '../../../lib/evidence-deeplink';

export const dynamic = 'force-dynamic';
export const runtime = 'nodejs';

type Row = Record<string,unknown>;
function check(ok:unknown): asserts ok { if (!ok) throw Error('Evidence binding mismatch'); }
function obj(data:unknown): Row {check(data && typeof data==='object' && !Array.isArray(data));return data as Row;}
function rows(data:unknown): Row[] {check(Array.isArray(data));return data.map(obj);}
function positions(data:unknown):number[] {
  check(Array.isArray(data) && data.every(n=>Number.isSafeInteger(n) && n>0) && new Set(data).size===data.length);
  return data;
}

function port(text:string|undefined, fallback:number) {
  if (!text) return fallback;
  const n=Number(text);
  if (!/^\d{1,5}$/.test(text) || n<1 || n>65535) throw Error('INVALID_LOOPBACK_PORT');
  return n;
}
class SourceError extends Error {
  constructor(readonly status:number,readonly detail:unknown){super('Source unavailable');}
}
async function get(path:string,cookie:string) {
  const origin='http://127.0.0.1:'+port(process.env.ASSIGN_LOOPBACK_API_PORT,20771);
  const res=await fetch(origin+path,{headers:{Cookie:cookie},redirect:'manual',cache:'no-store',signal:AbortSignal.timeout(12000)});
  if(!res.ok){
    const body=await res.json().catch(()=>null);
    throw new SourceError([401,403,404,409].includes(res.status)?res.status:502,body?.detail??'EVIDENCE_SOURCE_UNAVAILABLE');
  }
  return obj(await res.json());
}
const legacyViews:Record<string,readonly string[]>={
  M23_BEFORE:['before'], M23_AFTER:['after'], M23_B1:['B1'], M23_B2_ISOLATED:['B2'],
  M23_PROJECT_RECOVERY_ISOLATED:['original-project','project_recovery'], M23_PROJECT_PROGRESS:['original-project','project_progress'],
};
async function load(context:ComparisonLocation,cookie:string) {
  let path=sourcePath(context,context.ref);check(path);
  const runPath='/api/v1/researches/'+context.studyId+'/cpu/assistant/runs/'+context.runId;
  if(context.agentKind!=='assistant'){
    const saved=await get(runPath,cookie);
    check(saved.is_archived_m23===true && saved.study_id===context.studyId && saved.id===context.runId &&
      saved.dataset_version===context.datasetVersion && typeof saved.provenance_source==="string" &&
      !!context.view && legacyViews[saved.provenance_source]?.includes(context.view));
    const found=rows(saved.actual_observations).flatMap(o=>rows(o.evidence??[])).filter(e=>e.legacy_href===path);
    check(found.length===1 && typeof found[0].href==='string' && found[0].href.startsWith(runPath+'/sources/'));
    path=found[0].href;
  }
  check(/^sources\/\d{1,4}\/\d{1,4}$/.test(path.slice(runPath.length+1)));
  const result=await get(path+'?view=comparison',cookie);
  check(result.run_id===context.runId && result.study_id===context.studyId && result.dataset_version===context.datasetVersion);
  check(typeof result.archived==='boolean' && (context.agentKind!=='assistant'||result.archived===(context.view==='archive')));
  const doc=obj(result.document),ticket=obj(result.ticket);
  const left=ticket.left_pose_id??ticket.left_pose, right=ticket.right_pose_id??ticket.right_pose;
  check(typeof ticket.artifact_hash==='string' && digest.test(ticket.artifact_hash) && typeof ticket.id==='string' && uuid.test(ticket.id) &&
    typeof ticket.job_id==='string' && uuid.test(ticket.job_id) && ticket.threshold===context.threshold &&
    ticket.method==='HEAVY_ATOM_DISTANCE');
  const L=obj(doc.left), R=obj(doc.right);
  check(doc.research_id===context.studyId && doc.threshold===context.threshold && doc.method===ticket.method &&
    doc.contract==='assign.method-specific-contact-comparison.v1' && doc.scope_kind==='PAIRWISE' &&
    L.pose_id===left && R.pose_id===right && L.pose_id!==R.pose_id &&
    [L,R].every(side=>typeof side.pose_id==='string' && uuid.test(side.pose_id) &&
      typeof side.analysis_id==='string' && uuid.test(side.analysis_id) && typeof side.label==='string' && side.label.length>0));
  const common=positions(doc.common_coverage), shared=positions(doc.shared), union=positions(doc.union);
  const domain=new Set(common), both=new Set(shared), either=new Set(union);
  check(shared.every(x=>either.has(x)) && union.every(x=>domain.has(x)) &&
    doc.intersection_size===shared.length && doc.union_size===union.length &&
    (union.length?typeof doc.jaccard==='number' && Math.abs(doc.jaccard-shared.length/union.length)<1e-12:doc.jaccard===null));
  const matrix=rows(doc.matrix);
  const uniqueLeft:number[]=[],uniqueRight:number[]=[];
  const seen=new Set<number>();
  for(const row of matrix){
    const pos=row.canonical_position;
    check(typeof pos==='number' && Number.isSafeInteger(pos) && pos>0 && !seen.has(pos));
    seen.add(pos);
    check(row.comparable===domain.has(pos));
    if(row.comparable){
      const l=row.left==='OBSERVED_CONTACT',r=row.right==='OBSERVED_CONTACT';
      check((l || row.left==='CONFIRMED_NON_CONTACT') && (r || row.right==='CONFIRMED_NON_CONTACT'));
      check((l && r)===both.has(pos) && (l || r)===either.has(pos));
      if(l&&!r) uniqueLeft.push(pos);
      if(r&&!l) uniqueRight.push(pos);
    }
  }
  check(common.every(x=>seen.has(x)));

  const professionalHref=result.archived?null:'/binding-predictions?'+new URLSearchParams({
    study:context.studyId,bpTab:'residues',bpContactJob:ticket.job_id,bpMethod:'HEAVY_ATOM_DISTANCE',
    bpThreshold:String(context.threshold),bpPair:String(left)+'|'+String(right),fromAssistantRun:context.runId});
  return {studyId:context.studyId,runId:context.runId,agentKind:context.agentKind,view:context.view,version:context.datasetVersion,
    badge:result.provenance_badge,provenance:result.provenance_source,professionalHref,
    method:doc.method,threshold:context.threshold,pairId:ticket.id,jobId:ticket.job_id,sha256:ticket.artifact_hash,
    left:{label:L.label,poseId:L.pose_id,analysisId:L.analysis_id},right:{label:R.label,poseId:R.pose_id,analysisId:R.analysis_id},
    domainCount:common.length,intersection:shared.length,union:union.length,jaccard:doc.jaccard,shared,uniqueLeft,uniqueRight};
}

export async function GET(request:Request) {
  const host=request.headers.get('host')??'', p=port(process.env.ASSIGN_LOOPBACK_WEB_PORT,20770);
  const allowed=['127.0.0.1:'+p,'localhost:'+p], origin=request.headers.get('origin');
  const headers={'Cache-Control':'no-store'};
  if(!allowed.includes(host) || (origin && !allowed.some(h=>origin==='http://'+h)) || request.headers.get('sec-fetch-site')==='cross-site')
    return Response.json({error:'EVIDENCE_VIEW_UNAVAILABLE'},{status:403,headers});
  const context=parseComparison(new URL(request.url).searchParams);
  if(!context)return Response.json({error:'INVALID_EVIDENCE_REFERENCE'},{status:400,headers});
  const cookie=(request.headers.get('cookie')||'').split(';').map(c=>c.trim()).find(c=>/^assign_local_session=[A-Za-z0-9_-]+$/.test(c))||'';
  try {return Response.json(await load(context,cookie),{headers});}
  catch(e){return Response.json({error:e instanceof SourceError?e.detail:'ORIGINAL_COMPARISON_NOT_VERIFIED'},{status:e instanceof SourceError?e.status:409,headers});}
}
