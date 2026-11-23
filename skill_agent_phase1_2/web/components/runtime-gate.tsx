'use client';
import { useEffect, useState, type ReactNode, type SyntheticEvent } from 'react';
import { COMPONENT_NAMES, decodeRuntimeHealth, MAX_HEALTH_AGE_MS, unknownRuntimeHealth, updateLocalReviewReadiness, updateRuntimeReadiness, type ComponentName, type RuntimeHealth } from '@/lib/runtime-readiness';
import {useWorkspaceLanguage} from './workspace-language';

const componentLabels: Record<ComponentName, string> = {
  supervisor: '运行管理', postgres: '本机数据库', api: '本机 API', worker: '任务执行器', agent: '任务协调', web: '网页服务',
};
const stateLabels = {
  STARTING: '正在启动', DATABASE_RECOVERING: '数据库恢复中', API_STARTING: 'API 启动中',
  RECONCILING: '运行记录核对中', READY: '本机平台已就绪', DEGRADED: '服务尚未就绪',
  STOPPING: '正在停止', STOPPED: '平台已停止', UNKNOWN: '状态未知',
};
const englishStates:Record<RuntimeHealth['state'],string>={STARTING:'Starting',DATABASE_RECOVERING:'Database recovery',API_STARTING:'Starting API',RECONCILING:'Reconciling records',READY:'Local platform ready',DEGRADED:'Service unavailable',STOPPING:'Stopping',STOPPED:'Stopped',UNKNOWN:'Status unknown'};
const englishComponents:Record<ComponentName,string>={supervisor:'Supervisor',postgres:'Local database',api:'Local API',worker:'Worker',agent:'Agent',web:'Web'};
const englishStatus={STARTING:'Starting',READY:'Ready',DEGRADED:'Needs recovery',STOPPED:'Stopped',UNKNOWN:'Unknown',RECOVERING:'Recovering'};

function RuntimeDiagnostics({health}: {health: RuntimeHealth}) {
  const en=useWorkspaceLanguage().language==='en';
  return <section className="research-section" aria-labelledby="runtime-diagnostics-title">
    <div className="research-section-head"><div><h2 id="runtime-diagnostics-title">{en?'Local diagnostics':'本机运行诊断'}</h2><p>{en?'Updates during startup, recovery and interruptions.':'启动、恢复和断连期间自动更新。'}</p></div></div>
    <p className="research-muted">{en?'Last observed':'最近状态时间'} · {health.updated_utc ?? (en?'No observations':'尚无有效记录')} · {health.reason_code}</p>
    <div className="research-table-scroll"><table><caption>{en?'Local component status':'本机组件状态'}</caption><thead><tr><th scope="col">{en?'Component':'组件'}</th><th scope="col">{en?'State':'状态'}</th><th scope="col">{en?'Reason code':'原因代码'}</th></tr></thead>
      <tbody>{COMPONENT_NAMES.map(name => <tr key={name}><th scope="row">{(en?englishComponents:componentLabels)[name]}</th><td>{en?englishStatus[health.components[name]?.status??'UNKNOWN']:health.components[name]?.message ?? '状态未知'}</td><td><code>{health.components[name]?.reason_code ?? 'NOT_OBSERVED'}</code></td></tr>)}</tbody>
    </table></div>
  </section>;
}

export function RuntimeGate({children, diagnostics = false}: {children: ReactNode; diagnostics?: boolean}) {
  const en=useWorkspaceLanguage().language==='en';
  const [health, setHealth] = useState<RuntimeHealth>(() => unknownRuntimeHealth('CHECKING_STATUS'));
  const [hasLoaded, setHasLoaded] = useState(false);
  const localReview=process.env.NEXT_PUBLIC_ASSIGN_ACCEPTANCE_PROFILE==='local-review';
  const [localReady,setLocalReady]=useState(false);
  useEffect(() => {
    let stopped = false;
    let active: AbortController | null = null;
    let latest: RuntimeHealth = unknownRuntimeHealth('CHECKING_STATUS');
    const publish = (next: RuntimeHealth) => {
      if (stopped) return;
      latest = next;
      updateRuntimeReadiness(next);
      setHealth(next);
      if (next.ready) setHasLoaded(true);
    };
    let lastLocalObservation=0;
    function publishLocal(observation:unknown) {
      if(stopped)return;
      const now=Date.now();
      const ready=updateLocalReviewReadiness(observation,now);
      lastLocalObservation=ready?now:0;
      setLocalReady(ready);
      if(ready)setHasLoaded(true);
    }
    async function poll() {
      if (active || stopped) return;
      const controller = new AbortController();
      active = controller;
      const timeout = setTimeout(() => controller.abort(), 4_000);
      try {
        const response = await fetch(localReview?'/api/v1/health/local-review':'/api/runtime-status/', {cache: 'no-store', credentials: 'same-origin', signal: controller.signal});
        if (!response.ok) throw new Error('STATUS_UNAVAILABLE');
        const raw:unknown=await response.json();
        if(localReview)publishLocal(raw);
        else publish(decodeRuntimeHealth(raw));
      } catch {
        if(localReview)publishLocal(null);
        else publish(unknownRuntimeHealth('STATUS_UNAVAILABLE'));
      } finally {
        clearTimeout(timeout);
        if (active === controller) active = null;
      }
    }
    const verifyFreshness = () => {
      if(localReview&&lastLocalObservation&&Date.now()-lastLocalObservation>MAX_HEALTH_AGE_MS){publishLocal(null);return;}
      if (latest.updated_utc && Date.now() - Date.parse(latest.updated_utc) > MAX_HEALTH_AGE_MS) publish(unknownRuntimeHealth('STALE_SNAPSHOT'));
    };
    const refresh = () => { verifyFreshness(); void poll(); };
    updateRuntimeReadiness(latest);
    void poll();
    const polling = setInterval(refresh, 5_000);
    const freshness = setInterval(verifyFreshness, 1_000);
    window.addEventListener('focus', refresh);
    document.addEventListener('visibilitychange', refresh);
    return () => {
      stopped = true;
      active?.abort();
      clearInterval(polling);
      clearInterval(freshness);
      window.removeEventListener('focus', refresh);
      document.removeEventListener('visibilitychange', refresh);
      if(localReview)updateLocalReviewReadiness(null);
      updateRuntimeReadiness(unknownRuntimeHealth());
    };
  }, [localReview]);
  const blockInteraction = (event: SyntheticEvent) => {
    if (!(localReview?localReady:health.ready)) {event.preventDefault(); event.stopPropagation();}
  };
  if(localReview)return <>
    <aside role="status" aria-live="polite" id="local-review-status" className={localReady?'research-scope':'research-error'}>
      <strong>{en?'Local CPU review':'本地 CPU 审阅'}</strong>
      <p>{localReady?(en?'Local inputs enabled · Cloud execution disabled':'本机输入可用 · 云端计算已禁用'):
        (en?'Waiting for the isolated database and API to confirm the local review scope. Actions are paused.':'等待隔离数据库与 API 确认本地审阅范围，当前暂停操作。')}</p>
    </aside>
    {hasLoaded&&<div inert={!localReady} aria-disabled={!localReady} aria-describedby="local-review-status" onClickCapture={blockInteraction} onSubmitCapture={blockInteraction} onKeyDownCapture={blockInteraction}>{children}</div>}
  </>;
  return <>
    {process.env.NEXT_PUBLIC_ASSIGN_ACCEPTANCE_PROFILE==='isolated-cpu'&&<aside className="research-scope">
      {en?'Isolated acceptance database · local API and CPU tests. The supervisor status below belongs to the host platform. GPU and paid model services are outside this test.':
        '隔离验收数据库 · 本地 API 与 CPU 测试。下方运行状态来自宿主 Supervisor；本验收不使用 GPU 或付费模型。'}
    </aside>}
    {!health.ready || diagnostics ? <div className={health.ready ? 'research-scope' : 'research-error'} role="status" aria-live="polite" aria-atomic="true" id="runtime-status-message">
      <div><strong>{(en?englishStates:stateLabels)[health.state]}</strong>{!en&&<p>{health.message}</p>}
        {!health.ready && hasLoaded ? <p>{en?'Connection interrupted. Loaded evidence remains visible. Actions resume after recovery.':'连接已中断；下方保留的是已加载内容，全部操作暂停，恢复后自动解锁。'}</p> : null}
        {!health.ready && !hasLoaded ? <p>{en?'Research evidence will load when the local platform is ready.':'研究内容将在本机平台就绪后自动加载。'}</p> : null}</div>
      {!diagnostics ? <a className="research-link" href="/system/">{en?'Open local diagnostics':'查看本机运行诊断'}</a> : null}
    </div> : null}
    {diagnostics || !hasLoaded ? <RuntimeDiagnostics health={health}/> : null}
    {hasLoaded ? <div inert={!health.ready} aria-disabled={!health.ready} aria-describedby={!health.ready ? 'runtime-status-message' : undefined}
      onClickCapture={blockInteraction} onSubmitCapture={blockInteraction} onKeyDownCapture={blockInteraction}>
      {children}
    </div> : null}
  </>;
}
