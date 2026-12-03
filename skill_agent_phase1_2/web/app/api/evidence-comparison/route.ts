import { createHash } from 'node:crypto';
import { digest, parseComparison, sourcePath, uuid, type ComparisonLocation } from '../../../lib/evidence-deeplink';

export const dynamic = 'force-dynamic';
export const runtime = 'nodejs';

type Row = Record<string, unknown>;
const Q='http://127.0.0.1:44771';
const readers = {
  project:{project_recovery:43777, project_progress:43778},
  research:{before:39774,after:39775},
  contact:{B1:43774,B2:43775,B3:43776}
} as const;

function check(ok:unknown): asserts ok { if (!ok) throw Error('Evidence binding mismatch'); }
function obj(data:unknown): Row {check(data && typeof data==='object' && !Array.isArray(data));return data as Row;}
function rows(data:unknown): Row[] {check(Array.isArray(data));return data.map(obj);}
function positions(data:unknown):number[] {
  check(Array.isArray(data) && data.every(n=>Number.isSafeInteger(n) && n>0) && new Set(data).size===data.length);
  return data;
}

async function fetchRead(url:string):Promise<Response> {
  return fetch(url,{method:'GET', redirect:'manual',cache:'no-store',signal:AbortSignal.timeout(10000)});
}

async function resolvedSource(context:ComparisonLocation) {
  const path=sourcePath(context,context.ref);
  check(path);
  const runPath=path.slice(0,path.indexOf('/runs/'+context.runId)+'/runs/'.length+context.runId.length);
  const detail=await fetchRead(Q+runPath);
  check(detail.ok);
  const run=obj(await detail.json());
  check(run.id===context.runId && (run.study ?? run.research_id)===context.studyId &&
        (run.version ?? run.dataset_version)===context.datasetVersion);
  if (context.agentKind!=='project') check((run.case_id ?? run.view)===context.view);
  let sources:Row[];
  if (context.agentKind==='project') {
    sources=rows(run.observations).flatMap(o=> o.raw ? rows(obj(o.raw).evidence ?? []) : []);
  } else sources=rows(run.sources ?? run.evidence);
  const item=sources.find(s=>s.href===path);
  check(item);
  const response=await fetchRead(Q+path);
  check(response.status===303);
  const destination=response.headers.get('location');check(destination);
  const target=new URL(destination);
  const allowed=readers[context.agentKind] as Record<string,number>;
  const view=context.agentKind==='project' && context.view==='original-project'
    ? Object.keys(allowed).find(key=>'http://127.0.0.1:'+allowed[key]===target.origin) : context.view;
  check(view && Object.prototype.hasOwnProperty.call(allowed,view));
  const origin='http://127.0.0.1:'+allowed[view];
  check(target.origin===origin && !target.username &&
        !target.password && !target.hash && !target.pathname.includes('%'));
  return {target,item,origin,view};
}

async function load(context:ComparisonLocation) {
  const {target,item,origin,view}=await resolvedSource(context);
  const api='/api/v1/researches/'+context.studyId+'/cpu/binding-predictions/analysis-jobs';
  const prefix=api+'/results/pair/';
  let resultId='', job='', left='', right='';
  if (target.pathname.startsWith(prefix)) {
    resultId=target.pathname.slice(prefix.length);check(uuid.test(resultId) && !target.search);
  } else {
    const p=target.searchParams;
    check(context.agentKind==='research' && target.pathname==='/binding-predictions' && p.get('study')===context.studyId &&
          p.get('bpTab')==='residues' && p.get('bpMethod')==='HEAVY_ATOM_DISTANCE' && p.has('bpThreshold') &&
          Number(p.get('bpThreshold'))===context.threshold);
    [left,right]=(p.get('bpPair') ?? '').split('|');
    job=p.get('bpContactJob') ?? '';check(uuid.test(left) && uuid.test(right) && left!==right && uuid.test(job));
  }
  async function get(path:string) {
    const response=await fetchRead(origin+path);
    check(response.ok && response.headers.get('x-assign-dataset-version')===context.datasetVersion);
    return response;
  }
  const inventory=obj(await (await get(api)).json());
  const matches=rows(inventory.pairs).filter(t=>t.method==='HEAVY_ATOM_DISTANCE' && t.threshold===context.threshold &&
    (resultId?t.id===resultId:t.job_id===job && t.left_pose===left && t.right_pose===right));
  check(matches.length===1);
  const ticket=matches[0];
  check(typeof ticket.id==='string' && uuid.test(ticket.id) && typeof ticket.job_id==='string' && uuid.test(ticket.job_id) &&
        typeof ticket.artifact_hash==='string' && digest.test(ticket.artifact_hash) &&
        (!item.sha256 || item.sha256===ticket.artifact_hash));
  const bytes=Buffer.from(await (await get(prefix+ticket.id)).arrayBuffer());
  check(createHash('sha256').update(bytes).digest('hex')===ticket.artifact_hash);
  const doc=obj(JSON.parse(bytes.toString('utf8')));
  const L=obj(doc.left), R=obj(doc.right);
  check(doc.research_id===context.studyId && doc.threshold===context.threshold && doc.method===ticket.method &&
    doc.contract==='assign.method-specific-contact-comparison.v1' && doc.scope_kind==='PAIRWISE' &&
    L.pose_id===ticket.left_pose && R.pose_id===ticket.right_pose && L.pose_id!==R.pose_id &&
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
  return {studyId:context.studyId,runId:context.runId,agentKind:context.agentKind,view,
    version:context.datasetVersion,method:doc.method,threshold:context.threshold,pairId:ticket.id,
    professionalHref:origin+'/binding-predictions?'+new URLSearchParams({study:context.studyId,bpTab:'residues',bpContactJob:ticket.job_id,bpMethod:'HEAVY_ATOM_DISTANCE',bpThreshold:String(context.threshold),bpPair:String(ticket.left_pose)+'|'+String(ticket.right_pose)}),
    jobId:ticket.job_id,sha256:ticket.artifact_hash,left:{label:L.label,poseId:L.pose_id,analysisId:L.analysis_id},
    right:{label:R.label,poseId:R.pose_id,analysisId:R.analysis_id},domainCount:common.length,
    intersection:shared.length,union:union.length,jaccard:doc.jaccard,shared,uniqueLeft,uniqueRight};
}

export async function GET(request: Request) {
  const url=new URL(request.url);
  const host=request.headers.get('host') ?? '';
  const origin=request.headers.get('origin');
  // Only the dedicated read-only site may bridge an existing run resolver and its pinned science reader.
  if(process.env.ASSIGN_UX_EVIDENCE_READ_PORT!=='44770' || !['localhost:44770','127.0.0.1:44770'].includes(host) ||
     (origin && origin!=='http://'+host) || request.headers.get('sec-fetch-site')==='cross-site') {
    return Response.json({error:'EVIDENCE_VIEW_UNAVAILABLE'},{status:403});
  }
  const context=parseComparison(url.searchParams);
  if (!context) return Response.json({error:'INVALID_EVIDENCE_REFERENCE'},{status:400});
  try {return Response.json(await load(context),{headers:{'Cache-Control':'no-store'}});}
  catch {return Response.json({error:'ORIGINAL_COMPARISON_NOT_VERIFIED'},{status:409,headers:{'Cache-Control':'no-store'}});}
}
