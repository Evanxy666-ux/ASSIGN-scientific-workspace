export type Guidance=Partial<Record<'zh'|'en',{matched?:boolean;title?:string;action?:string}>>;
export function guidedText(guidance:Guidance|undefined,en:boolean) {
  const line=guidance?.[en?'en':'zh'];
  return line?.matched===true && typeof line.title==='string' && typeof line.action==='string'
    ? line.title.slice(0,200)+' · '+line.action.slice(0,800) : '';
}
export class ApiError extends Error {
  constructor(public readonly status:number, public readonly code:string, public readonly detail:unknown,public readonly guidance?:Guidance,
    public readonly submissionId?:string, public readonly existingRun?:string) {
    super(code || ('HTTP ' + status));
  }
}

async function parse<T>(response: Response): Promise<T> {
  const body = await response.json().catch(() => ({}));
  if (!response.ok) {
    const detail = body.detail;
    const code = typeof detail === 'string' ? detail : detail?.code;
    throw new ApiError(response.status, typeof code === 'string' ? code : '', detail, body.guidance,
      response.headers.get('X-Assign-Submission-Id')||undefined,response.headers.get('X-Assign-Existing-Run')||undefined);
  }
  return body as T;
}

type Entry = {pending:Promise<unknown>; value?:unknown; expires:number};
const reads = new Map<string,Entry>();

function lifetime(path:string) {
  if (path==='/capabilities' || path==='/health/local-review') return 30_000;
  if (path==='/researches' || /^\/researches\/[^/]+\/cpu\/(workspace$|pipeline$|context(?:\?|$))/.test(path)) return 60_000;
  return 0;
}
export function cached<T>(path:string):T|undefined {
  const entry = reads.get(path);
  return entry && entry.expires > Date.now() ? entry.value as T : undefined;
}
function invalidate(path:string) {
  const study = path.match(/^\/researches\/([^/]+)/)?.[1];
  if (study) {
    const base = '/researches/'+study+'/cpu/';
    for (const key of reads.keys()) {
      if ((key===base+'workspace' && path!==base+'context') || key.startsWith(base+'context')) reads.delete(key);
    }
    if(path!==base+'context'){
      reads.delete(base+'pipeline');
      if(typeof window!=='undefined')window.dispatchEvent(new CustomEvent('assign-study-updated',{detail:study}));
    }
  } else if (path==='/researches') reads.delete('/researches');
  else if (/^\/(capabilities|providers|m3\/cloud-profiles)/.test(path)) reads.delete('/capabilities');
}
let current: Promise<string> | undefined;
function session() {
  if (!current) current = fetch('/api/v1/session',{credentials:'same-origin',cache:'no-store'})
    .then(parse<{csrf_token:string}>).then(row => {
      if (!row.csrf_token) throw new Error('Local session unavailable');
      return row.csrf_token;
    }).catch(error => {current=undefined; throw error;});
  return current;
}
async function read(path:string,signal?:AbortSignal) {
  await session();
  const request = () => fetch('/api/v1'+path,{credentials:'same-origin',cache:'no-store',signal});
  let response=await request();
  if (response.status===401) {reads.clear();current=undefined; await session(); response=await request();}
  return response;
}
export async function get<T>(path:string,signal?:AbortSignal) {
  const ttl=lifetime(path);
  if (!ttl || signal) return parse<T>(await read(path,signal));
  const existing=reads.get(path);
  if (existing && existing.expires>Date.now()) return existing.pending as Promise<T>;
  const entry:Entry={pending:read(path).then(parse<T>), expires:Number.POSITIVE_INFINITY};
  reads.set(path,entry);
  try {
    const result=await entry.pending as T;
    entry.value=result; entry.expires=Date.now()+ttl;
    return result;
  } catch (error) {
    if (reads.get(path)===entry) reads.delete(path);
    throw error;
  }
}
export async function getFile(path:string) {
  const response=await read(path);
  if(!response.ok) await parse<never>(response);
  return response;
}
export function post<T>(path:string, body:unknown, key:string,signal?:AbortSignal) {
  return change<T>('POST',path,body,key,signal);
}
export function remove<T>(path:string,key:string) {
  return change<T>('DELETE',path,undefined,key);
}
async function change<T>(method:'POST'|'DELETE',path:string,body:unknown,key:string,signal?:AbortSignal) {
  const payload=JSON.stringify(body);
  const send=(token:string)=>fetch('/api/v1'+path,{method,credentials:'same-origin',cache:'no-store',signal,
    headers:{'Content-Type':'application/json','X-CSRF-Token':token,'Idempotency-Key':key},body:payload});
  const original=session();
  let result:T;
  try {result=await parse<T>(await send(await original));}
  catch(error){
    if(!(error instanceof ApiError && error.status===401 && error.code==='LOCAL_SESSION_REQUIRED'))throw error;
    if(current===original)current=undefined;
    reads.clear();
    result=await parse<T>(await send(await session()));
  }
  invalidate(path);
  return result;
}
const cloudErrors:Record<string,[string,string]>={
  M3_INPUT_PACKAGE_COMPILE_FAILED:['输入打包失败，请检查冻结 MSA 与登记输入。','Input packaging failed. Check the frozen alignment and registered inputs.'],
  M3_SSH_TRANSIENT_RETRY:['网络连接波动，后台正在自动重连云服务器。','Connection interrupted. The worker is reconnecting.'],
  M3_REMOTE_JOB_MISSING_AFTER_SUBMIT:['云端找不到已提交的任务，请核对该次提交。','The submitted remote job is missing. Check that attempt.'],
  M3_APPROVED_SCOPE_CHANGED:['登记输入或服务器指纹已变更，请核对审批范围。','The registered inputs or server fingerprint changed. Review the approved scope.'],
  M3_NO_RETRYABLE_TASKS:['此方案没有可重试的失败任务。','This plan has no retryable jobs.'],
  M3_CONFIRMED_CLOUD_HOST_REQUIRED:['请先确认云服务器指纹并探测环境。','Confirm the server fingerprint and probe its environment.'],
  M3_REMOTE_ATTEMPT_CONFLICT:['远端任务与当前执行编号不匹配。','The remote attempt does not match the current attempt.'],
  M3_FROZEN_MSA_DRIFT:['冻结 MSA 的内容校验失败。','Frozen MSA checksum verification failed.'],
  M3_FROZEN_MSA_REQUIRED:['请先冻结当前窗口的 MSA。','Freeze an alignment for this window first.'],
  M3_PLAN_RUNTIME_LIMIT:['方案已达到批准的运行时限。','The plan reached its approved runtime limit.'],
  M3_USER_CANCELLED:['任务已按用户要求停止。','The job was stopped at the user’s request.'],
  PREDICTION_FILE_SIZE_LIMIT:['输入文件超过 16 MiB 上限。','An input file exceeds the 16 MiB limit.'],
  MSA_QUERY_SEQUENCE_CONFLICT:['MSA 查询序列与构建体不一致。','The MSA query sequence does not match the construct.']
};
export function cloudError(code:string,en:boolean) {
  return cloudErrors[code]?.[en?1:0] ?? (en?'The cloud job needs attention. Check its error code.':'云端任务需要处理，请核对错误码。');
}

export function explain(error:unknown, en:boolean) {
  if(error instanceof ApiError && cloudErrors[error.code])return cloudError(error.code,en);
  if (error instanceof ApiError) {
    const help=guidedText(error.guidance,en);if(help)return help;
    if (error.status===401) return en?'The local session has expired. Refresh this page.':'本机会话已过期，请刷新页面。';
    if (error.status===403) return (en?'Permission denied':'当前操作未获授权')+(error.code?' · '+error.code:'');
    if (error.code==='DEEPSEEK_CNY_CAP_EXCEEDED')return en?'The remaining DeepSeek budget is insufficient.':'本项目 DeepSeek 剩余额度不足，未派发请求。';
    if (error.status===413) return en?'The file exceeds the upload limit.':'文件超过上传大小限制。';
    if (error.code==='UNKNOWN_CALL_FENCED_NO_RESEND')return en?'The previous call is pending reconciliation. Open that analysis for details.':'原调用正在对账。请打开原分析查看详情。';
    if (error.code==='ASSISTANT_RUN_ACTIVE')return en?'This study already has an active analysis.':'本研究已有进行中的分析，可直接查看。';
    if (error.code==='BYOK_KEY_REQUIRED')return en?'Configure this local session before submitting.':'当前本机会话尚未配置，请先配置后提交。';
    if (error.code==='ASSISTANT_OBJECTIVE_CONTAINS_PRIVATE_DATA')return en?'Remove credentials or private paths from the question.':'请移除问题中的凭据或本机私有路径。';
    if (error.status===422 || error.status===400) return en?'Check the input fields and file format.':'请检查输入字段和文件格式。';
    if (error.code==='M3_PROFILE_HAS_PLAN_HISTORY')return en?'This server has saved plans. Clear its credential to retain that history.':'此服务器有历史方案。可清除凭据并保留记录。';
    if (error.code==='M3_CLOUD_SERVER_BUSY')return en?'Stop the active plan and wait for its tasks to end before changing this server.':'请先停止正在运行的方案，等任务结束后再修改服务器。';
    if (error.code==='M3_EXTERNAL_MSA_DISCLOSURE_REQUIRED')return en?'Confirm the external MSA transfer on the approval card.':'请在审批卡确认外部 MSA 序列发送。';
    if (error.status===409) return en?'Study data has changed. Reload the view before retrying.':'研究记录已更改，请先重新载入。';
    if (error.status===404) return en?'This study or resource is unavailable.':'当前研究或资料不存在。';
  }
  return en?'The local service is unavailable. Check the API, then retry.':'暂时无法访问本地服务。请检查 API 后重试。';
}
