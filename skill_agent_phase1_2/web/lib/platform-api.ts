// Live API only. Frozen evidence has its own explicitly labelled views.
import type {BatchIndex,BatchPrepare,CatalogIndex,SynCraftBatch} from './syncraft-autonomous';
import {localReviewAllowsMutation,runtimeAllowsMutation} from './runtime-readiness';
export type Research = {
  id:string; name:string; target_accession:string; display_name?:string; target_name?:string;
  species?:string; objective?:string; description?:string; archived?:boolean; study_filters?:string[];
  match_reason?:string; revision?:number; created_at?:string; updated_at?:string; last_activity_at?:string;
  registered_molecule_count?:number; completed_prediction_count?:number; running_task_count?:number; needs_attention_count?:number;
  next_action?:import('./task-status').Workflow['stages'][number]|null;
};
export type Capability = { id: string; status: string; reason?: string };
export type Task = { id: string; node?: string; node_id?: string; status: string; error?: string; attempt?: number };
export type Artifact = { id: string; name?: string; filename?: string; kind?: string; sha256: string; media_type?: string };
export type RunCloudExecution={scope:'EXACT_RUN_BOUND_ATTEMPTS';items:{task_id:string;run_id:string;job_id:string|null;attempt_id:string|null;state:string;ledger_state:string|null;last_observed:string|null;freshness:string;reason:string;is_terminal:boolean}[]};
export type Run = { id: string; research_id: string; status: string; recipe: string; evidence_scope: string; scientific_status?: string; tasks?: Task[]; workflow_steps?: {id:string;status:string;dependencies:string[]}[]; artifacts?: Artifact[]; error_code?: string; error?: string; cloud_execution?:RunCloudExecution };
export type EventRecord = { id?: number; seq?: number; event_type?: string; type?: string; payload?: Record<string, unknown>; created_at?: string };
const requestMessages = {
  review: ['此审阅环境仅开放本地登记与核验。', 'This review environment supports local registration and checks only.'],
  access: ['当前会话没有此操作的权限。请检查研究授权。', 'This session does not have permission for this action. Check the study authorization.'],
  absent: ['尚未为此研究登记这项证据。', 'This evidence has not been registered for the study.'],
  missing: ['找不到请求的记录或接口。请检查研究链接和服务版本。', 'The record or endpoint could not be found. Check the study link and service version.'],
  scope: ['所选证据或执行资格与当前研究范围不匹配。请核查来源和批准记录。', 'The evidence or execution requirements do not match this study scope. Check its sources and approval.'],
  invalid: ['登记数据未通过校验。请检查输入并重试。', 'The supplied data did not pass validation. Review the inputs before retrying.'],
  unavailable: ['当前无法读取服务响应。请在系统页检查连接。', 'The service could not complete the request. Check the connection in Expert & system.'],
} as const;
export class ApiError extends Error {
  constructor(public status: number, message: string, public readonly detailCode?: string, public readonly studyMatches:Research[] = []) { super(message); }
}
function safeApiError(status: number, detail: unknown) {
  const object = detail && typeof detail==='object' ? detail as Record<string,unknown> : undefined;
  const raw = object?.code ?? detail;
  const code = typeof raw === 'string' && /^[A-Z][A-Z0-9_]{1,100}$/.test(raw) ? raw : undefined;
  const language = typeof document !== 'undefined' && document.documentElement.lang === 'en' ? 1 : 0;
  const kind = code === 'LOCAL_CPU_REVIEW_ACTION_UNAVAILABLE' ? 'review' : status === 404
    ? code === 'MINIMAL_LOOP_EVIDENCE_NOT_REGISTERED' ? 'absent' : 'missing'
    : status === 401 || status === 403 ? 'access'
    : status === 409 || status === 412 ? 'scope'
    : status === 400 || status === 422 ? 'invalid' : 'unavailable';
  const matches = code==='RESEARCH_NAME_TARGET_MATCH' && Array.isArray(object?.matches)
    ? object.matches.filter((row):row is Research=>!!row && typeof row.id==='string' && typeof row.name==='string' && typeof row.target_accession==='string') : [];
  return new ApiError(status, requestMessages[kind][language], code, matches);
}
let sessionReady: Promise<void> | null = null;
function establishSession(): Promise<void> {
  if (!sessionReady) sessionReady = fetch('/api/v1/session', {credentials:'same-origin',cache:'no-store'})
    .then(response => { if (!response.ok) throw safeApiError(response.status, undefined); })
    .catch(error => {sessionReady=null;throw error;});
  return sessionReady;
}
export async function api<T>(path: string, options: RequestInit = {}): Promise<T> {
  const assertMutationReady = () => {
    const method=(options.method??'GET').toUpperCase();
    if(typeof window==='undefined'||process.env.NEXT_PUBLIC_ASSIGN_MODE!=='platform'||['GET','HEAD','OPTIONS'].includes(method))return;
    if(process.env.NEXT_PUBLIC_ASSIGN_ACCEPTANCE_PROFILE==='local-review'){
      if(!localReviewAllowsMutation(path,method))throw safeApiError(403,'LOCAL_CPU_REVIEW_ACTION_UNAVAILABLE');
    }else if(!runtimeAllowsMutation()){
      throw safeApiError(503, 'RUNTIME_NOT_READY');
    }
  };
  assertMutationReady();
  const isSession = path === '/session';
  if (!isSession) await establishSession();
  const request = () => {assertMutationReady();return fetch('/api/v1' + path, { ...options, credentials: 'same-origin', cache: 'no-store' });};
  let response = await request();
  if (!isSession && response.status === 401 && (!options.method || options.method === 'GET')) {
    sessionReady=null;
    await establishSession();
    response=await request();
  }
  if (!response.ok) {
    let detail: unknown;
    try { detail = (await response.json())?.detail; } catch { /* A gateway can return HTML. */ }
    throw safeApiError(response.status, detail);
  }
  if (isSession) sessionReady=Promise.resolve();
  return response.json() as Promise<T>;
}
export async function mutate<T>(path: string, body: unknown, key: string = crypto.randomUUID()): Promise<T> {
  const session = await api<{ csrf_token: string }>('/session');
  return api<T>(path, { method: 'POST', headers: { 'Content-Type': 'application/json', 'X-CSRF-Token': session.csrf_token, 'Idempotency-Key': key }, body: JSON.stringify(body) });
}

export const synCraftApi = {
 catalogs: (research:string,signal?:AbortSignal) => api<CatalogIndex>(`/syncraft/catalogs?research_id=${encodeURIComponent(research)}`,{signal}),
 batches: (research:string,signal?:AbortSignal) => api<BatchIndex>(`/syncraft/batches?research_id=${encodeURIComponent(research)}`,{signal}),
 batch: (id:string,signal?:AbortSignal) => api<SynCraftBatch>(`/syncraft/batches/${encodeURIComponent(id)}`,{signal}),
 prepare: (sourceRun:string,body:BatchPrepare) => mutate<SynCraftBatch>(`/runs/${encodeURIComponent(sourceRun)}/syncraft/batches/prepare`,body),
 stop: (id:string) => mutate<SynCraftBatch>(`/syncraft/batches/${encodeURIComponent(id)}/stop`,{}),
 reconcile: (id:string) => mutate<SynCraftBatch>(`/syncraft/batches/${encodeURIComponent(id)}/resume-local-reconciliation`,{}),
};
