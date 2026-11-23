// One public, fail-closed contract for the local supervisor, route and UI.
export const RUNTIME_SCHEMA = 'assign.runtime_health.v1';
export const MAX_HEALTH_AGE_MS = 45_000;
export const MAX_CLOCK_SKEW_MS = 5_000;
export const COMPONENT_NAMES = ['supervisor', 'postgres', 'api', 'worker', 'agent', 'web'] as const;
export type ComponentName = typeof COMPONENT_NAMES[number];
export type ComponentStatus = 'STARTING' | 'READY' | 'DEGRADED' | 'STOPPED' | 'UNKNOWN' | 'RECOVERING';
export type RuntimeState = 'STARTING' | 'DATABASE_RECOVERING' | 'API_STARTING' | 'RECONCILING' | 'READY' | 'DEGRADED' | 'STOPPING' | 'STOPPED' | 'UNKNOWN';
export type RuntimeComponent = { status: ComponentStatus; reason_code: string; message: string };
export type RuntimeHealth = {
  schema_version: typeof RUNTIME_SCHEMA;
  instance_id: string | null;
  updated_utc: string | null;
  state: RuntimeState;
  ready: boolean;
  reason_code: string;
  message: string;
  components: Partial<Record<ComponentName, RuntimeComponent>>;
};
const stateMessages: Record<RuntimeState, string> = {
  STARTING: '本机平台正在启动。',
  DATABASE_RECOVERING: '本机数据库正在恢复，研究页面将在就绪后加载。',
  API_STARTING: '本机 API 正在启动。',
  RECONCILING: '正在核对上次运行记录。',
  READY: '本机平台已就绪。',
  DEGRADED: '本机服务尚未全部就绪，操作已暂停。',
  STOPPING: '本机平台正在停止。',
  STOPPED: '本机平台已停止。',
  UNKNOWN: '暂时无法确认本机平台状态。',
};
const componentMessages: Record<ComponentStatus, string> = {
  STARTING: '正在启动', READY: '已就绪', DEGRADED: '需要恢复',
  STOPPED: '已停止', UNKNOWN: '状态未知', RECOVERING: '正在恢复',
};
const record = (value: unknown): value is Record<string, unknown> => !!value && typeof value === 'object' && !Array.isArray(value);
const has = (value: object, key: string) => Object.prototype.hasOwnProperty.call(value, key);

export function unknownRuntimeHealth(reason_code = 'STATUS_UNAVAILABLE'): RuntimeHealth {
  return {schema_version: RUNTIME_SCHEMA, instance_id: null, updated_utc: null, state: 'UNKNOWN', ready: false,
    reason_code, message: stateMessages.UNKNOWN, components: {}};
}

// Free text and extra producer fields never reach the browser. In particular,
// exception messages, filesystem paths, PIDs and credentials are not public data.
export function decodeRuntimeHealth(input: unknown, now = Date.now()): RuntimeHealth {
  if (record(input) && input.schema_version === RUNTIME_SCHEMA && input.state === 'UNKNOWN' && input.ready === false) {
    const reasons = ['STATUS_UNAVAILABLE', 'INVALID_SNAPSHOT', 'INVALID_TIMESTAMP', 'STALE_SNAPSHOT', 'FUTURE_SNAPSHOT',
      'INVALID_COMPONENTS', 'LOOPBACK_REQUIRED', 'PLATFORM_MODE_REQUIRED', 'INVALID_RUNTIME_ROOT'];
    return unknownRuntimeHealth(typeof input.reason_code === 'string' && reasons.includes(input.reason_code) ? input.reason_code : 'INVALID_SNAPSHOT');
  }
  if (!record(input) || input.schema_version !== RUNTIME_SCHEMA ||
      typeof input.instance_id !== 'string' || !/^[a-f0-9]{8}(?:-[a-f0-9]{4}){3}-[a-f0-9]{12}$/i.test(input.instance_id) ||
      typeof input.updated_utc !== 'string' || !/^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}(?:\.\d{1,7})?(?:Z|\+00:00)$/.test(input.updated_utc) ||
      typeof input.state !== 'string' || input.state === 'UNKNOWN' || !has(stateMessages, input.state) || !record(input.components)) {
    return unknownRuntimeHealth('INVALID_SNAPSHOT');
  }
  const updated = Date.parse(input.updated_utc);
  if (!Number.isFinite(updated)) return unknownRuntimeHealth('INVALID_TIMESTAMP');
  if (now - updated > MAX_HEALTH_AGE_MS) return unknownRuntimeHealth('STALE_SNAPSHOT');
  if (updated - now > MAX_CLOCK_SKEW_MS) return unknownRuntimeHealth('FUTURE_SNAPSHOT');
  const components: RuntimeHealth['components'] = {};
  for (const name of COMPONENT_NAMES) {
    const item = input.components[name];
    if (!record(item) || typeof item.status !== 'string' || !has(componentMessages, item.status) ||
        typeof item.reason_code !== 'string' || !/^[A-Z][A-Z0-9_]{0,63}$/.test(item.reason_code) ||
        typeof item.message !== 'string') return unknownRuntimeHealth('INVALID_COMPONENTS');
    const status = item.status as ComponentStatus;
    components[name] = {status, reason_code: item.reason_code, message: componentMessages[status]};
  }
  const complete = COMPONENT_NAMES.every(name => components[name]?.status === 'READY');
  const state = input.state === 'READY' && !complete ? 'DEGRADED' : input.state as RuntimeState;
  return {schema_version: RUNTIME_SCHEMA, instance_id: input.instance_id, updated_utc: input.updated_utc,
    state, ready: state === 'READY' && complete, reason_code: input.state === 'READY' && !complete ? 'COMPONENT_NOT_READY' : `RUNTIME_${state}`,
    message: stateMessages[state], components};
}

// The client starts closed. A suspended tab also loses write eligibility when
// its last observation expires, even before the polling effect runs again.
let mutationReadyUntil = 0;
export function updateRuntimeReadiness(health: RuntimeHealth): void {
  mutationReadyUntil = health.ready && health.updated_utc ? Date.parse(health.updated_utc) + MAX_HEALTH_AGE_MS : 0;
}
export function runtimeAllowsMutation(now = Date.now()): boolean {
  return mutationReadyUntil > 0 && now <= mutationReadyUntil;
}

// A separately built local-review UI can only use the matching API's CPU-only contract.
let localInputsReadyUntil=0;
export function updateLocalReviewReadiness(observation:unknown, now=Date.now()):boolean {
  const ready=record(observation)&&observation.profile==='LOCAL_CPU_REVIEW'&&observation.database==='READY'&&
    typeof observation.schema==='string'&&/^\d{4}_[a-z0-9_]{1,80}$/.test(observation.schema)&&
    observation.local_inputs_ready===true&&observation.external_execution_enabled===false&&observation.worker_status==='NOT_STARTED';
  localInputsReadyUntil=ready?now+MAX_HEALTH_AGE_MS:0;
  return ready;
}
export function localReviewAllowsMutation(path:string,method:string,now=Date.now()):boolean {
  if(!localInputsReadyUntil || now>localInputsReadyUntil || method!=='POST')return false;
  if(['/researches','/inputs','/imports/drugclip','/imports/drugclip/screening','/runs/preflight'].includes(path))return true;
  if(/^\/researches\/[0-9a-f-]{36}\/prospective-protocols(?:\/(?:sources|reviews|reviews\/prospective-draft-[0-9a-f]{64}\/(?:admit|signed-review)|prospective-[0-9a-f]{64}\/(?:preview|prepare|executions\/[0-9a-f-]{36}\/tasks\/[0-9a-f-]{36}\/package)))?$/.test(path))return true;
  return /^\/researches\/[0-9a-f-]{36}\/(?:metadata|screening-versions|calculation-scope|candidate-recommendations|selection-decisions|optimization-portfolios\/[0-9a-f-]{36}\/reports)$/.test(path);
}
