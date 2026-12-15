'use client';

import Link from 'next/link';
import {FormEvent, useCallback, useEffect, useRef, useState} from 'react';
import {activePlans, cloudProgress, duration, type CloudJob} from './cloud-progress';
import {cloudError, explain, get, post} from './api-client';
import {profileEndpoint, type CloudProfile} from './cloud-server-panel';
import styles from './m3-cloud.module.css';

type Options = {target_accession:string;molecules:{id:string;name:string;role?:string;edit_origin?:string}[];
  constructs:{id:string;type:string;accession:string;construct_role:string;gene_symbol?:string;positions:(number|null)[]}[]};
type Plan = {id:string;status:string;plan_sha256:string;seeds_json:number[];molecule_ids_json:string[];
  max_job_runtime_sec:number;max_plan_runtime_sec:number;protocol:string;msa_mode:string;external_msa_disclosed:boolean;
  cancel_requested_at:string|null;frozen_msa_sha256:string|null;construct_window_json:{target_accession:string;canonical_start:number;canonical_end:number};
  approved_at:string|null;updated_at:string;jobs?:CloudJob[]};

export function CloudBoltzPlanCard({study,en,compact=false}:{study:string;en:boolean;compact?:boolean}) {
  const t = (zh:string, eng:string) => en ? eng : zh;
  const [options,setOptions] = useState<Options|null>(null);
  const [profiles,setProfiles] = useState<CloudProfile[]>([]);
  const [plans,setPlans] = useState<Plan[]>([]);
  const [active,setActive] = useState<Plan|null>(null);
  const [show,setShow] = useState(false);
  const [mode,setMode] = useState('FROZEN_REUSE');
  const [busy,setBusy] = useState(false);
  const [inputReceipt,setInputReceipt]=useState('');
  const [error,setError] = useState('');
  const [reused,setReused] = useState(false);
  const [confirmedPlan,setConfirmedPlan] = useState<string|null>(null);
  const disclosure=t('ColabFold MMseqs2（https://api.colabfold.com）仅接收这个蛋白窗口的氨基酸序列，配体不会发送。',
    'ColabFold MMseqs2 (https://api.colabfold.com) receives only this protein window’s amino acid sequence. Ligands stay local.');
  const requiresConsent=active?.msa_mode==='STAGE0_FREEZE_EXTERNAL'&&!active.frozen_msa_sha256;
  const mayStop=active&&!active.cancel_requested_at&&['PROPOSED','APPROVED','MSA_FREEZING','RUNNING'].includes(active.status);
  const base = '/researches/'+encodeURIComponent(study)+'/cpu/m3';
  const [accession,setAccession]=useState(''),[allow,setAllow]=useState(false),[advice,setAdvice]=useState('');
  const [protocol,setProtocol]=useState('STANDARD'),[server,setServer]=useState(''),[construct,setConstruct]=useState('');
  const [selected,select]=useState<string[]>([]),[seedText,setSeeds]=useState('17');
  const generation = useRef(0);
  const off=options?.constructs.find(c=>c.id===construct)?.construct_role==='OFF_TARGET';
  const ready=profiles.find(p=>p.id===server)?.last_probe_json?.d2?.status==='D2_READY';
  function chooseServer(list:CloudProfile[],id:string){
    setServer(id);
    const d2=list.find(p=>p.id===id)?.last_probe_json?.d2?.status==='D2_READY';
    setProtocol(d2?'D2':'STANDARD');
    setSeeds(d2?(off?'17,29,43':'17,29,43,53,71'):'17');
    if(d2)setMode('STAGE0_FREEZE_EXTERNAL');
  }
  async function advise(){
    setBusy(true);setError('');
    try{
      const a=await post<{accession:string;length:number;start:number;end:number;basis:string;construct_id?:string;construct_role:string}>(base+'/tools/advise_construct_window',{target_accession:accession||options?.target_accession,allow_local_action:allow},crypto.randomUUID());
      setAdvice(a.accession+' · '+a.length+' aa → '+a.start+'–'+a.end+' · '+a.basis+(a.construct_id?t(' · 已登记',' · registered'):''));
      if(a.construct_id){setOptions(await get<Options>(base+'/options'));setConstruct(a.construct_id);setSeeds(a.construct_role==='OFF_TARGET'?'17,29,43':'17,29,43,53,71');setShow(true)}
    }catch(e){setError(explain(e,en))}finally{setBusy(false)}
  }
  async function shortlist(){
    setBusy(true);setError('');
    try{
      const a=await post<{top8:string[];recommendations:{name:string;basis:string}[];probes:string[];construct_id:string}>(base+'/tools/recommend_syncraft_cloud_shortlist',{},crypto.randomUUID());
      setOptions(await get<Options>(base+'/options'));setConstruct(a.construct_id);select(a.top8);setShow(true);setSeeds('17,29,43,53,71');
      setAdvice(a.recommendations.map(r=>r.name).join(' · ')+' / '+(a.recommendations[0]?.basis||'—')+(a.probes.length?t(' · 待实验验证探针 ',' · Probes pending validation ')+a.probes.join(', '):''));
    }catch(e){setError(explain(e,en))}finally{setBusy(false)}
  }
  const [now,setNow] = useState(Date.now);
  const refresh = useCallback(async () => {
    const version = generation.current;
    const list = await get<Plan[]>(base+'/plans');
    if(version !== generation.current) return;
    setPlans(list);
    setActive(previous => previous ?? list.find(plan=>activePlans.has(plan.status)) ?? list[0] ?? null);
  }, [base]);

  useEffect(() => {
    let alive = true;
    generation.current++; setPlans([]); setActive(null); setOptions(null); setConfirmedPlan(null);
    void refresh().catch(err=>{if(alive)setError(explain(err,en));});
    void get<Options>(base+'/options').then(value=>{if(alive)setOptions(value);})
      .catch(err=>{if(alive)setError(explain(err,en));});
    return ()=>{alive=false;generation.current++;};
  }, [base,refresh,en]);
  useEffect(() => {
    if(!show) return;
    void get<CloudProfile[]>(profileEndpoint)
      .then(servers=>{const list=servers.filter(p=>p.last_probe_json?.status==='READY');setProfiles(list);
        const preferred=list.find(p=>p.last_probe_json?.d2?.status==='D2_READY')||list[0];if(preferred)chooseServer(list,preferred.id)})
      .catch(err=>setError(explain(err,en)));
  }, [show,compact,base,en]);

  const activeId=active?.id;
  const progress=active ? cloudProgress(active) : null;
  const settled=progress?.settled;
  const ticking=!!active?.approved_at && !!active && activePlans.has(active.status);
  useEffect(() => {
    if(!ticking) return;
    setNow(Date.now());
    const timer=window.setInterval(()=>setNow(Date.now()),1000);
    return ()=>window.clearInterval(timer);
  },[ticking,activeId]);
  useEffect(() => {
    if(!activeId || settled || busy) return;
    let disposed=false;
    let timer:number;
    async function update() {
      try {
        const plan=await get<Plan>(base+'/plans/'+activeId);
        if(disposed) return;
        setActive(plan);
        setPlans(list=>list.map(item=>item.id===plan.id?{...item,status:plan.status}:item));
        if(cloudProgress(plan).settled) return;
      } catch(err) {if(!disposed)setError(explain(err,en));}
      if(!disposed)timer=window.setTimeout(update,3500);
    }
    void update();
    return ()=>{disposed=true;window.clearTimeout(timer);};
  },[activeId,base,en,settled,busy]);
  const end = active && !activePlans.has(active.status) ? Date.parse(active.updated_at) : now;
  const elapsed = active?.approved_at ? Math.max(0,(end-Date.parse(active.approved_at))/1000) : 0;
  const stages=[t('输入打包','Package inputs'),t('上传云端','Upload'),t('窗口 MSA','Window MSA'),
    t('云端 GPU 推理','GPU prediction'),t('结果回传','Retrieve results'),t('入库与 4.0 Å 分析','Register and analyze at 4.0 Å')];

  async function submit(event:FormEvent<HTMLFormElement>) {
    event.preventDefault();setBusy(true);setError('');setReused(false);
    const form = new FormData(event.currentTarget);
    const int = (key:string) => Number(form.get(key));
    const seeds = seedText.split(',').map(seed=>Number(seed.trim()));
    try {
      const plan=compact?await post<Plan>(base+'/tools/preflight_and_draft_d2_cloud_plan',{
        profile_id:server,construct_id:construct,molecule_ids:selected,allow_local_action:allow
      },crypto.randomUUID()):await post<Plan>(base+'/plans',{
        profile_id:form.get('profile'),construct_id:form.get('construct'),molecule_ids:form.getAll('molecules'),
        seeds,protocol,msa_mode:mode,
        max_job_runtime_sec:int('job_sec'),max_plan_runtime_sec:int('plan_sec')
      },crypto.randomUUID());
      if(plan.status==='REUSED') setReused(true);
      else {setActive(plan);setShow(false);await refresh();}
    } catch (err) {setError(explain(err,en));}
    finally {setBusy(false);}
  }

  async function prepareInput(event:FormEvent<HTMLFormElement>, kind:'windows'|'msa'|'full-length'|'uniprot') {
    event.preventDefault();
    const form = new FormData(event.currentTarget);
    setError('');setBusy(true);
    try {
      setInputReceipt('');
      if(kind==='full-length'||kind==='uniprot'){
        const file=form.get('fasta');
        if(kind==='full-length'&&(!(file instanceof File)||file.size<4||file.size>45000))throw Error('TARGET_FASTA_REQUIRED');
        const saved=await post<{sequence_sha256:string}>(base+'/constructs/full-length',kind==='uniprot'?{source:'UNIPROT'}:{source:'FASTA',fasta:await (file as File).text()},crypto.randomUUID());
        setOptions(await get<Options>(base+'/options'));setInputReceipt(t('序列已登记','Sequence registered'));
      } else if(kind==='windows') {
        await post(base+'/windows',{source_construct_id:form.get('source'),start:Number(form.get('start')),end:Number(form.get('end'))},crypto.randomUUID());
        setOptions(await get<Options>(base+'/options'));
      } else {
        const file=form.get('alignment');
        if(!(file instanceof File)||file.size<1||file.size>16*1024*1024) throw Error('M3_ALIGNMENT_FILE_INVALID');
        const data=new Uint8Array(await file.arrayBuffer());
        let bytes='';
        for(let i=0;i<data.length;i+=16384) bytes+=String.fromCharCode(...data.subarray(i,i+16384));
        await post(base+'/msa',{construct_id:form.get('construct'),data_b64:btoa(bytes)},crypto.randomUUID());
        setMode('FROZEN_REUSE');setInputReceipt(t('MSA 已验签并冻结。','MSA verified and frozen.'));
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

  async function retry() {
    if(!active || busy) return;
    setBusy(true); setError('');
    try {
      setActive(await post<Plan>(base+'/plans/'+active.id+'/retry',{},crypto.randomUUID()));
      await refresh();
    } catch(err) {setError(explain(err,en));}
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
    {compact&&options&&<div className="cloud-wizard" data-testid="d2-assistant">
      <h3>{t('研究助手 · 构建体与 Full D2','Assistant · constructs and Full D2')}</h3>
      <div className="actions">
        <label>UniProt<input aria-label="UniProt accession" placeholder={options.target_accession} value={accession} onChange={e=>setAccession(e.target.value.toUpperCase())}/></label>
        <label><input type="checkbox" checked={allow} onChange={e=>setAllow(e.target.checked)}/>{t('允许本次本地登记或保存草案','Allow local registration or draft')}</label>
        <button type="button" disabled={busy} onClick={()=>void advise()}>{t('评估并登记靶点/脱靶切窗','Review and register target window')}</button>
        <button type="button" disabled={busy} onClick={()=>setShow(true)}>{t('预检并草拟 5-Seed Full D2 方案','Preflight and draft five-seed Full D2')}</button>
        <button type="button" disabled={busy} onClick={()=>void shortlist()}>{t('从批量改构漏斗优选 Top 8 上云','Shortlist eight designs')}</button>
      </div>
      {advice&&<p role="status">{advice}</p>}
    </div>}
    {compact&&plans.length===0&&<p>{t('当前没有已保存的云端方案。请在','No cloud plan is saved. Open ')}
      <Link href={'/binding-predictions?study='+encodeURIComponent(study)+'&bpTab=tasks'}>{t('结合预测与构建体','Binding predictions and constructs')}</Link>
      {t('查看登记结果或创建草案。',' to review results or draft a plan.')}</p>}
    {!compact && <button type="button" onClick={()=>setShow(!show)}>{show?t('关闭草案表单','Close draft form'):t('新建云端方案','New cloud plan')}</button>}
    {!compact && options && <div className="cloud-wizard">
      <h3>{t('第 1 步：准备靶点蛋白序列','1 · Prepare the target sequence')}</h3>
      {options.constructs.some(r=>r.type==='full length')?options.constructs.filter(r=>r.type==='full length').map(r=>
        <p className="ready-card" key={r.id}>✓ {t('已就绪','Ready')} · {options.target_accession} {t('全长序列','full length')} · {r.positions[0]}–{r.positions.at(-1)} · {r.positions.length} aa</p>):
        <form onSubmit={event=>void prepareInput(event,'uniprot')}><button className="primary" disabled={busy}>{t('一键拉取 UniProt 标准全长序列（推荐）','Fetch the canonical UniProt sequence (recommended)')} · {options.target_accession}</button></form>}
      {inputReceipt&&<p role="status">{inputReceipt}</p>}
      <details><summary>{t('高级选项（自定义 FASTA / 截取窗口）','Advanced · FASTA or sequence window')}</summary>
      <form onSubmit={event=>void prepareInput(event,'full-length')}><label>{t('靶点全长 FASTA','Full-length target FASTA')}<input type="file" name="fasta" required accept=".fa,.fasta,.faa,.txt"/></label>
        <button disabled={busy}>{t('登记全长序列','Register full-length sequence')}</button></form>
      <form onSubmit={event=>void prepareInput(event,'windows')}>
        <label>{t('已登记全长来源','Registered full-length source')}<select name="source" required>
          <option value="">{t('请选择','Choose')}</option>{options.constructs.filter(row=>row.type==='full length').map(row=><option key={row.id} value={row.id}>{options.target_accession} · {row.positions.length}</option>)}
        </select></label>
        <label>{t('标准编号起点','Canonical start')}<input min={1} type="number" name="start" required/></label>
        <label>{t('标准编号终点','Canonical end')}<input min={1} type="number" name="end" required/></label>
        <button disabled={busy}>{t('登记窗口','Register window')}</button>
      </form>
      </details>
      <h3>{t('第 2 步：多序列比对 (MSA)','2 · Multiple sequence alignment (MSA)')}</h3>
      <p>{t('复用同一份冻结的 MSA，控制母体与改构分子比较时的序列输入差异。','Reuse the frozen alignment to hold sequence input constant across designs.')}</p>
      {([['FROZEN_REUSE',t('复用已冻结 MSA（推荐）','Reuse frozen MSA (recommended)')],['UPLOAD',t('上传本地 .a3m / CSV','Upload local .a3m / CSV')],['STAGE0_FREEZE_EXTERNAL',t('云端自动生成并冻结 MSA','Generate and freeze on the server')],['SINGLE_SEQUENCE',t('单序列试跑','Single-sequence trial')]]).map(([value,name])=>
      <label key={value}><input type="radio" name="msa_mode" checked={mode===value} onChange={()=>setMode(value)}/>{name}</label>)}
      {mode==='UPLOAD'&&<form onSubmit={event=>void prepareInput(event,'msa')}>
        <label>{t('对应构建体','Matching construct')}<select name="construct" required>
          {options.constructs.map(row=><option key={row.id} value={row.id}>{row.type} · {row.positions[0]}–{row.positions.at(-1)}</option>)}
        </select></label>
        <label>{t('A3M 或 CSV','A3M or CSV')}<input type="file" name="alignment" accept=".a3m,.csv" required/></label>
        <button disabled={busy}>{t('验签并冻结对齐','Validate and freeze alignment')}</button>
      </form>}
      <h3>{t('第 3 步：选择待测分子并启动云端 Boltz-2','3 · Select molecules and review a cloud plan')}</h3>
      {!show&&<button onClick={()=>setShow(true)}>{t('选择分子与服务器','Select molecules and server')}</button>}
    </div>}
    {show && options && <form onSubmit={event=>void submit(event)}>
      <label>{t('已探测云服务器','Verified server')}<select name="profile" required value={server} onChange={e=>chooseServer(profiles,e.target.value)}>
        <option value="">{t('请选择','Choose')}</option>{profiles.map(row=><option key={row.id} value={row.id}>{row.name}</option>)}
      </select></label>
      {profiles.length===0&&<p>{t('请先到系统页设置并探测云服务器。','Configure and probe a cloud server in System.')}</p>}
      <label>{t('登记构建体','Registered construct')}<select name="construct" required value={construct} onChange={e=>{setConstruct(e.target.value);if(protocol==='D2')setSeeds(options.constructs.find(r=>r.id===e.target.value)?.construct_role==='OFF_TARGET'?'17,29,43':'17,29,43,53,71')}}>
        <option value="">{t('请选择','Choose')}</option>
        {['PRIMARY_TARGET','OFF_TARGET'].map(role=><optgroup key={role} label={role==='PRIMARY_TARGET'?t('主靶点构建体','Primary constructs'):t('脱靶窗口构建体','Off-target windows')}>
          {options.constructs.filter(r=>r.construct_role===role&&(role==='PRIMARY_TARGET'||r.type!=='full length')).map(row=><option key={row.id} value={row.id}>{row.accession} · {row.gene_symbol} {row.positions[0]}–{row.positions.at(-1)} ({row.positions.length} aa)</option>)}
        </optgroup>)}
      </select></label>
      <label>{t('预测协议','Protocol')}<select name="protocol" disabled={compact} value={compact?'D2':protocol} onChange={e=>setProtocol(e.target.value)}>
        <option value="D2" disabled={!ready}>{t('Full D2 立体化学保护（推荐）','Full D2 stereo safeguards')}</option><option value="STANDARD">Standard Boltz-2</option></select></label>
      {(compact||protocol==='D2')&&!ready&&<p>{t('请先在系统页部署并验签 9 份 D2 原件。','Verify all nine D2 files in System first.')}</p>}
      <div className="actions">
        <button type="button" onClick={()=>select(options.molecules.filter(m=>m.role==='PARENT'||m.role==='REFERENCE').map(m=>m.id))}>{t('勾选主母体与参照','Parents and references')}</button>
        <button type="button" disabled={busy} onClick={()=>void shortlist()}>{t('勾选 SynCraft 智能体推荐 Top 8','Select SynCraft top eight')}</button>
        <button type="button" onClick={()=>select(options.molecules.map(m=>m.id))}>{t('全选','All')}</button>
        <button type="button" onClick={()=>select([])}>{t('清空','Clear')}</button>
      </div>
      <label>{t('已登记分子','Registered molecules')} · {selected.length}<select name="molecules" multiple required size={6} value={selected} onChange={e=>select(Array.from(e.target.selectedOptions,o=>o.value))}>
        {options.molecules.map(row=><option key={row.id} value={row.id}>{row.name} · {row.role==='DERIVATIVE'?(row.edit_origin==='LOCAL_RULE'?t('规则衍生物','Rule derivative'):t('AI 衍生物','AI derivative')):row.role==='PARENT'?t('母体','Parent'):row.role==='REFERENCE'?t('参照','Reference'):t('候选','Candidate')}</option>)}
      </select></label>
      {!compact&&<div className="actions">
        <button type="button" onClick={()=>setSeeds('17,29,43,53,71')}>{t('5 Seeds · 论文标准','5 Seeds · primary')}</button>
        <button type="button" onClick={()=>setSeeds('17,29,43')}>{t('3 Seeds · 脱靶/快速共识','3 Seeds · off-target')}</button>
        <button type="button" onClick={()=>setSeeds('17')}>{t('单 Seed 烟测','Single seed')}</button></div>}
      <label>Seed<input name="seeds" readOnly={compact} value={compact?(off?'17,29,43':'17,29,43,53,71'):seedText} onChange={e=>setSeeds(e.target.value)} pattern="[0-9]+(,\\s*[0-9]+)*" required/></label>
      {mode==='STAGE0_FREEZE_EXTERNAL'&&<p>{disclosure}</p>}
      <label>{t('单任务秒数上限','Per-job seconds limit')}<input name="job_sec" type="number" readOnly={compact} defaultValue={2700} min={60} max={14400} required/></label>
      <label>{t('整卡秒数上限','Plan seconds limit')}<input name="plan_sec" type="number" readOnly={compact} defaultValue={compact?86400:10800} min={60} max={86400} required/></label>
      <button disabled={busy||profiles.length===0||mode==='UPLOAD'||(compact&&(!ready||!allow))}>{t('生成待审批方案','Create draft')}</button>
    </form>}
    {reused&&<p role="status">{t('已找到符合条件的登记结果。请在预测总览查看。','Matching registered results are available in prediction overview.')}</p>}
    {plans.length>0&&<label>{t('已登记方案','Saved plans')}<select value={active?.id||''} onChange={event=>{
      setConfirmedPlan(null);setActive(plans.find(plan=>plan.id===event.target.value)||null);
    }}>
      <option value="">{t('选择方案','Select plan')}</option>{plans.map(plan=><option key={plan.id} value={plan.id}>{plan.status} · {plan.id.slice(0,8)}</option>)}
    </select></label>}
    {active&&<article className="panel">
      <h3 data-plan={active.id} data-status={active.status}>{active.protocol} · {active.status}</h3>
      <p>{active.molecule_ids_json.map(id=>options?.molecules.find(m=>m.id===id)?.name||'—').join(' · ')}</p>
      {active.jobs?.filter(j=>j.status==='RUNNING'&&j.gpu_index!=null).map(j=><strong key={j.id}>GPU {j.gpu_index} · {options?.molecules.find(m=>m.id===j.molecule_id)?.name} · Seed {j.seed} {j.retry_from_gpu!=null?t('已换卡重试','Retried on alternate card'):''} </strong>)}
      <p>{active.construct_window_json.target_accession} {active.construct_window_json.canonical_start}–{active.construct_window_json.canonical_end} · Seed {active.seeds_json.join(', ')}</p>
      {progress&&<>
        <div className={styles.track} role="progressbar" aria-label={t('云端方案进度','Cloud plan progress')}
          aria-valuemin={0} aria-valuemax={100} aria-valuenow={progress.percent}>
          <span style={{width:progress.percent+'%'}}/>
        </div>
        <ol className={styles.steps}>{stages.map((name,i)=><li key={name} data-state={progress.steps[i]}
          aria-current={progress.steps[i]==='active'?'step':undefined}>
          <b aria-hidden>{progress.steps[i]==='done'?'✓':progress.steps[i]==='failed'?'!':i+1}</b> {name}
          {i===2&&active.msa_mode==='SINGLE_SEQUENCE'&&<small>{t('已跳过','Skipped')}</small>}
          {i===2&&active.frozen_msa_sha256&&<small>{t('已冻结','Frozen')}</small>}
          {i===3&&<small>{t('已完成','Completed')} {progress.count} / {progress.total}</small>}
        </li>)}</ol>
        {active.approved_at&&<p>{t(ticking?'已用时长':'总耗时',ticking?'Elapsed':'Total time')} {duration(elapsed)} ·
          {' '}{t('单任务上限','Job limit')} {duration(active.max_job_runtime_sec)} ·
          {' '}{t('整卡剩余','Plan time remaining')} {duration(active.max_plan_runtime_sec-elapsed,true)}</p>}
      </>}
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
      {active.frozen_msa_sha256&&<details className="provenance-drawer"><summary>{t('冻结 MSA · 数据溯源与校验哈希（点击展开）','Frozen MSA · Provenance and checksums')}</summary><code>{active.frozen_msa_sha256}</code></details>}
      <div className={styles.planActions}>
        {active.status==='PROPOSED'&&<button type="button" disabled={busy||(requiresConsent&&confirmedPlan!==active.id)}
          className="primary" onClick={()=>void approve()}>{t('按此范围批准一次','Approve this exact scope once')}</button>}
        {progress?.retryable&&!active.cancel_requested_at&&<button type="button" className="primary" disabled={busy}
          onClick={()=>void retry()}>{t('重试失败任务','Retry failed jobs')}</button>}
        {mayStop&&<button type="button" disabled={busy} onClick={()=>void stop()}>{active.status==='PROPOSED'?
          t('取消草案','Cancel draft'):t('停止云端任务','Stop cloud tasks')}</button>}
      </div>
      {active.cancel_requested_at&&['APPROVED','MSA_FREEZING','RUNNING'].includes(active.status)&&
        <p role="status">{t('正在确认远端任务已停止。','Waiting for confirmation that the remote task stopped.')}</p>}
      {active.jobs?.map(job=><div key={job.id}>
        <p><code>{job.id.slice(0,8)}</code> · {job.job_kind==='MSA_FREEZE'?t('窗口 MSA','Window MSA'):
          (options?.molecules.find(m=>m.id===job.molecule_id)?.name || t('预测','Prediction'))+' · Seed '+job.seed} · {job.status}</p>
        {job.error_code&&<p className={job.error_code==='M3_SSH_TRANSIENT_RETRY'?styles.reconnect:styles.failure}
          role={job.error_code==='M3_SSH_TRANSIENT_RETRY'?'status':'alert'}>{cloudError(job.error_code,en)} <code>{job.error_code}</code></p>}
      </div>)}
      {progress?.analysisFailed&&<p className={styles.failure}>{t('预测已入库，4.0 Å 接触分析尚缺完整回执。','Prediction registered. The 4.0 Å contact receipt is incomplete.')}</p>}
      {progress?.complete&&<div className={styles.complete} role="status">
        <p>✓ {t('预测结果与 4.0 Å 接触分析已入库。暂不继续计算时，请到云平台控制台手动关机，避免持续计费。',
          'Predictions and 4.0 Å contacts are registered. Shut down the rented instance when finished to stop billing.')}</p>
        <Link href={'/binding-predictions?study='+encodeURIComponent(study)+'&bpTab=overview'}>{t('查看结合预测结果','View binding predictions')}</Link>
        {active.jobs?.filter(job=>job.analysis_job_id).map(job=><Link key={job.id} href={'/binding-predictions?study='+encodeURIComponent(study)
          +'&bpTab=residues&bpMethod=HEAVY_ATOM_DISTANCE&bpThreshold=4&bpScope=pair&bpContactJob='+encodeURIComponent(job.analysis_job_id!)}>
          {t('查看 4.0 Å 接触残基','View 4.0 Å contact residues')} · Seed {job.seed}</Link>)}
      </div>}
    </article>}
    {error&&<p role="alert">{error}</p>}
  </section>;
}
