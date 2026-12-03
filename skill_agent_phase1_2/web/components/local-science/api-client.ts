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
  if (response.status===401) {current=undefined; await session(); response=await request();}
  return response;
}
export async function get<T>(path:string,signal?:AbortSignal) {
  return parse<T>(await read(path,signal));
}
export async function getFile(path:string) {
  const response=await read(path);
  if(!response.ok) await parse<never>(response);
  return response;
}
export async function post<T>(path:string, body:unknown, key:string,signal?:AbortSignal) {
  const token=await session();
  const response=await fetch('/api/v1'+path,{method:'POST',credentials:'same-origin',cache:'no-store',signal,
    headers:{'Content-Type':'application/json','X-CSRF-Token':token,'Idempotency-Key':key},body:JSON.stringify(body)});
  if (response.status===401 || response.status===403) current=undefined;
  return parse<T>(response);
}
export function explain(error:unknown, en:boolean) {
  if (error instanceof ApiError) {
    const help=guidedText(error.guidance,en);if(help)return help;
    if (error.status===401 || error.status===403) return en?'Local session expired or access denied. Refresh this page, then retry.':'本机会话已过期或无权操作。请刷新页面后重试。';
    if (error.status===413) return en?'The file exceeds the upload limit.':'文件超过上传大小限制。';
    if (error.status===422 || error.status===400) return en?'Check the input fields and file format.':'请检查输入字段和文件格式。';
    if (error.status===409) return en?'Study data has changed. Reload the view before retrying.':'研究记录已更改，请先重新载入。';
    if (error.status===404) return en?'This study or resource is unavailable.':'当前研究或资料不存在。';
  }
  return en?'The local service is unavailable. Check the API, then retry.':'暂时无法访问本地服务。请检查 API 后重试。';
}
