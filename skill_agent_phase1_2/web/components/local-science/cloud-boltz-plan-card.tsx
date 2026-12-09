'use client';

import Link from 'next/link';
import {FormEvent, useCallback, useEffect, useState} from 'react';
import {explain, get, post} from './api-client';
import {profileEndpoint, type CloudProfile} from './cloud-server-panel';
import styles from './m3-cloud.module.css';

type Options = {target_accession:string;molecules:{id:string;name:string}[];
  constructs:{id:string;type:string;positions:(number|null)[]}[]};
type Plan = {id:string;status:string;plan_sha256:string;seeds_json:number[];molecule_ids_json:string[];
  max_job_runtime_sec:number;max_plan_runtime_sec:number;protocol:string;msa_mode:string;external_msa_disclosed:boolean;
  cancel_requested_at:string|null;frozen_msa_sha256:string|null;construct_window_json:{target_accession:string;canonical_start:number;canonical_end:number};
  jobs?:{id:string;status:string;seed:number;job_kind:string;imported_prediction_run_id?:string;error_code?:string}[]};

export function CloudBoltzPlanCard({study,en,compact=false}:{study:string;en:boolean;compact?:boolean}) {
  const t = (zh:string, eng:string) => en ? eng : zh;
  const [options,setOptions] = useState<Options|null>(null);
  const [profiles,setProfiles] = useState<CloudProfile[]>([]);
  const [plans,setPlans] = useState<Plan[]>([]);
  const [active,setActive] = useState<Plan|null>(null);
  const [show,setShow] = useState(false);
  const [mode,setMode] = useState('FROZEN_REUSE');
  const [busy,setBusy] = useState(false);
  const [error,setError] = useState('');
  const [reused,setReused] = useState(false);
  const [confirmedPlan,setConfirmedPlan] = useState<string|null>(null);
  const disclosure=t('ColabFold MMseqs2（https://api.colabfold.com）仅接收这个蛋白窗口的氨基酸序列，配体不会发送。',
    'ColabFold MMseqs2 (https://api.colabfold.com) receives only this protein window’s amino acid sequence. Ligands stay local.');
  const requiresConsent=active?.msa_mode==='STAGE0_FREEZE_EXTERNAL'&&!active.frozen_msa_sha256;
  const mayStop=active&&!active.cancel_requested_at&&['PROPOSED','APPROVED','MSA_FREEZING','RUNNING'].includes(active.status);
  const base = '/researches/'+encodeURIComponent(study)+'/cpu/m3';
  const refresh = useCallback(async () => setPlans(await get<Plan[]>(base+'/plans')), [base]);

  useEffect(() => {void refresh().catch(err=>setError(explain(err,en)));}, [refresh,en]);
  useEffect(() => {
    if(!show || compact) return;
    void Promise.all([get<CloudProfile[]>(profileEndpoint),get<Options>(base+'/options')])
      .then(([servers,inputs])=>{setProfiles(servers.filter(p=>p.last_probe_json?.status==='READY'));setOptions(inputs);})
      .catch(err=>setError(explain(err,en)));
  }, [show,compact,base,en]);

  const activeId=active?.id;
  useEffect(() => {
    if(!activeId) return;
    let disposed=false;
    const update=()=>void get<Plan>(base+'/plans/'+activeId).then(plan=>{if(!disposed)setActive(plan);})
      .catch(error=>{if(!disposed)setError(explain(error,en));});
    update();
    const timer=window.setInterval(update,3500);
    return ()=>{disposed=true;window.clearInterval(timer);};
  },[activeId,base,en]);

  async function submit(event:FormEvent<HTMLFormElement>) {
    event.preventDefault();setBusy(true);setError('');setReused(false);
    const form = new FormData(event.currentTarget);
    const int = (key:string) => Number(form.get(key));
    const seeds = String(form.get('seeds')).split(',').map(seed=>Number(seed.trim()));
    try {
      const plan=await post<Plan>(base+'/plans',{
        profile_id:form.get('profile'),construct_id:form.get('construct'),molecule_ids:form.getAll('molecules'),
        seeds,protocol:'STANDARD',msa_mode:mode,
        max_job_runtime_sec:int('job_sec'),max_plan_runtime_sec:int('plan_sec')
      },crypto.randomUUID());
      if(plan.status==='REUSED') setReused(true);
      else {setActive(plan);setShow(false);await refresh();}
    } catch (err) {setError(explain(err,en));}
    finally {setBusy(false);}
  }

  async function prepareInput(event:FormEvent<HTMLFormElement>, kind:'windows'|'msa') {
    event.preventDefault();
    const form = new FormData(event.currentTarget);
    setError('');setBusy(true);
    try {
      if(kind==='windows') {
        await post(base+'/windows',{source_construct_id:form.get('source'),start:Number(form.get('start')),end:Number(form.get('end'))},crypto.randomUUID());
        setOptions(await get<Options>(base+'/options'));
      } else {
        const file=form.get('alignment');
        if(!(file instanceof File)||file.size<1||file.size>2_200_000) throw Error('M3_ALIGNMENT_FILE_INVALID');
        const data=new Uint8Array(await file.arrayBuffer());
        let bytes='';
        for(let i=0;i<data.length;i+=16384) bytes+=String.fromCharCode(...data.subarray(i,i+16384));
        await post(base+'/msa',{construct_id:form.get('construct'),data_b64:btoa(bytes)},crypto.randomUUID());
        setMode('FROZEN_REUSE');
      }
    } catch (err) {setError(explain(err,en));}
    finally {setBusy(false);}
  }

  async function approve() {
    if(!active||busy||(requiresConsent&&confirmedPlan!==active.id))return;
    setBusy(true);setError('');
    try {
      setActive(await post<Plan>(base+'/plans/'+active.id+'/approve',
        {plan_sha256:active.plan_sha256,confirm_external_msa:requiresConsent&&confirmedPlan===active.id},crypto.randomUUID()));
      setConfirmedPlan(null);
      await refresh();
    } catch (err) {setError(explain(err,en));}
    finally {setBusy(false);}
  }

  async function stop() {
    if(!active||busy||!window.confirm(active.status==='PROPOSED'?
      t('取消这张草案？','Cancel this draft?'):
      t('停止此方案的云端计算？已登记结果会保留。','Stop this plan’s cloud tasks? Registered results will be kept.')))return;
    setBusy(true);setError('');
    try {
      setActive(await post<Plan>(base+'/plans/'+active.id+'/cancel',{},crypto.randomUUID()));
      await refresh();
    } catch (err) {setError(explain(err,en));}
    finally {setBusy(false);}
  }

  return <section className={`panel ${styles.panel}`}>
    <h2>{t('云端 Boltz-2 方案与任务','Cloud Boltz-2 plans and jobs')}</h2>
    {compact&&plans.length===0&&<p>{t('当前没有已保存的云端方案。请在','No cloud plan is saved. Open ')}
      <Link href={'/binding-predictions?study='+encodeURIComponent(study)+'&bpTab=tasks'}>{t('结合预测与构建体','Binding predictions and constructs')}</Link>
      {t('查看登记结果或创建草案。',' to review results or draft a plan.')}</p>}
    {!compact && <button type="button" onClick={()=>setShow(!show)}>{show?t('关闭草案表单','Close draft form'):t('新建云端方案','New cloud plan')}</button>}
    {show && options && <details>
      <summary>{t('登记构建体窗口或冻结本地 MSA','Register a construct window or freeze a local MSA')}</summary>
      <form onSubmit={event=>void prepareInput(event,'windows')}>
        <label>{t('已登记全长来源','Registered full-length source')}<select name="source" required>
          <option value="">{t('请选择','Choose')}</option>{options.constructs.filter(row=>row.type==='full length').map(row=><option key={row.id} value={row.id}>{options.target_accession} · {row.positions.length}</option>)}
        </select></label>
        <label>{t('标准编号起点','Canonical start')}<input min={1} type="number" name="start" required/></label>
        <label>{t('标准编号终点','Canonical end')}<input min={1} type="number" name="end" required/></label>
        <button disabled={busy}>{t('登记窗口','Register window')}</button>
      </form>
      <form onSubmit={event=>void prepareInput(event,'msa')}>
        <label>{t('对应构建体','Matching construct')}<select name="construct" required>
          {options.constructs.map(row=><option key={row.id} value={row.id}>{row.type} · {row.positions[0]}–{row.positions.at(-1)}</option>)}
        </select></label>
        <label>{t('A3M 或 CSV','A3M or CSV')}<input type="file" name="alignment" accept=".a3m,.csv" required/></label>
        <button disabled={busy}>{t('验签并冻结对齐','Validate and freeze alignment')}</button>
      </form>
    </details>}
    {show && options && <form onSubmit={event=>void submit(event)}>
      <label>{t('已探测云服务器','Verified server')}<select name="profile" required>
        <option value="">{t('请选择','Choose')}</option>{profiles.map(row=><option key={row.id} value={row.id}>{row.name}</option>)}
      </select></label>
      {profiles.length===0&&<p>{t('请先到系统页设置并探测云服务器。','Configure and probe a cloud server in System.')}</p>}
      <label>{t('登记构建体','Registered construct')}<select name="construct" required>
        {options.constructs.map(row=><option key={row.id} value={row.id}>{options.target_accession} · {row.type} · {row.positions[0]}–{row.positions.at(-1)}</option>)}
      </select></label>
      <label>{t('已登记分子','Registered molecules')}<select name="molecules" multiple required>
        {options.molecules.map(row=><option key={row.id} value={row.id}>{row.name}</option>)}
      </select></label>
      <label>Seed<input name="seeds" defaultValue="17" pattern="[0-9]+(,\\s*[0-9]+)*" required/></label>
      <label>{t('MSA 模式','MSA mode')}<select value={mode} onChange={event=>setMode(event.target.value)}>
        <option value="FROZEN_REUSE">{t('复用已冻结 MSA','Reuse frozen MSA')}</option>
        <option value="STAGE0_FREEZE_EXTERNAL">{t('先生成并冻结 MSA','Generate and freeze MSA first')}</option>
        <option value="SINGLE_SEQUENCE">{t('单序列试跑','Single-sequence trial')}</option>
      </select></label>
      {mode==='STAGE0_FREEZE_EXTERNAL'&&<p>{disclosure}</p>}
      <label>{t('单任务秒数上限','Per-job seconds limit')}<input name="job_sec" type="number" defaultValue={2700} min={60} max={14400} required/></label>
      <label>{t('整卡秒数上限','Plan seconds limit')}<input name="plan_sec" type="number" defaultValue={10800} min={60} max={43200} required/></label>
      <button disabled={busy||profiles.length===0}>{t('生成待审批方案','Create draft')}</button>
    </form>}
    {reused&&<p role="status">{t('已找到符合条件的登记结果。请在预测总览查看。','Matching registered results are available in prediction overview.')}</p>}
    {plans.length>0&&<label>{t('已登记方案','Saved plans')}<select value={active?.id||''} onChange={event=>{
      setConfirmedPlan(null);setActive(plans.find(plan=>plan.id===event.target.value)||null);
    }}>
      <option value="">{t('选择方案','Select plan')}</option>{plans.map(plan=><option key={plan.id} value={plan.id}>{plan.status} · {plan.id.slice(0,8)}</option>)}
    </select></label>}
    {active&&<article className="panel">
      <h3>{active.protocol} · {active.status}</h3>
      <p>{active.construct_window_json.target_accession} {active.construct_window_json.canonical_start}–{active.construct_window_json.canonical_end} · Seed {active.seeds_json.join(', ')}</p>
      <dl className="assistant-budget">
        <div><dt>{t('DeepSeek 模型费','DeepSeek model charges')}</dt><dd>{t('助手使用 ¥100 项目账本。批准、轮询和回收不发起模型调用。','Assistant calls use the ¥100 ledger. Approval, polling and retrieval send no model calls.')}</dd></div>
        <div><dt>{t('云端 GPU','Cloud GPU')}</dt><dd>{t('任务数上限','At most')} {active.molecule_ids_json.length*active.seeds_json.length} · {t('单任务秒数','seconds per job')} {active.max_job_runtime_sec} · {t('整卡秒数','seconds per plan')} {active.max_plan_runtime_sec}</dd></div>
      </dl>
      <p>{t('任务超时会停算。租用实例仍可能计费，须在云平台手动关机。','The watchdog stops compute at timeout. The rented instance may continue billing until you shut it down.')}</p>
      {(requiresConsent||active.external_msa_disclosed)&&<p>{disclosure}</p>}
      {requiresConsent&&active.status==='PROPOSED'&&<label className={styles.consent}>
        <input type="checkbox" checked={confirmedPlan===active.id}
          onChange={event=>setConfirmedPlan(event.target.checked?active.id:null)}/>
        {t('我同意本方案将此蛋白窗口序列发送到 ColabFold。','I approve sending this protein window sequence to ColabFold for this plan.')}
      </label>}
      {active.msa_mode==='SINGLE_SEQUENCE'&&<p>{t('单序列试跑。结果带 SINGLE_SEQUENCE_MODE 科学限制。','Single-sequence trial. Results are qualified SINGLE_SEQUENCE_MODE.')}</p>}
      {active.frozen_msa_sha256&&<p>{t('冻结 MSA','Frozen MSA')} <code>{active.frozen_msa_sha256}</code></p>}
      <div className={styles.planActions}>
        {active.status==='PROPOSED'&&<button type="button" disabled={busy||(requiresConsent&&confirmedPlan!==active.id)}
          className="primary" onClick={()=>void approve()}>{t('按此范围批准一次','Approve this exact scope once')}</button>}
        {mayStop&&<button type="button" disabled={busy} onClick={()=>void stop()}>{active.status==='PROPOSED'?
          t('取消草案','Cancel draft'):t('停止云端任务','Stop cloud tasks')}</button>}
      </div>
      {active.cancel_requested_at&&['APPROVED','MSA_FREEZING','RUNNING'].includes(active.status)&&
        <p role="status">{t('正在确认远端任务已停止。','Waiting for confirmation that the remote task stopped.')}</p>}
      {active.jobs?.map(job=><p key={job.id}><code>{job.id.slice(0,8)}</code> · {job.job_kind} · Seed {job.seed} · {job.status}{job.error_code&&' · '+job.error_code}
        {job.imported_prediction_run_id&&<> · <Link href={'/binding-predictions?study='+encodeURIComponent(study)}>{t('打开登记结果','Open registered result')}</Link></>}</p>)}
    </article>}
    {error&&<p role="alert">{error}</p>}
  </section>;
}
