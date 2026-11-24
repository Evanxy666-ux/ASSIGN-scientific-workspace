'use client';
import {useCallback,useEffect,useRef,useState} from 'react';
import {ApiError,get,post} from './api-client';
import type {Candidate,MoleculeProfile,Translate} from './science-types';

type Credential={configured:boolean;expires_at?:string|null};
type ProfileData=MoleculeProfile & {highlighted_svg?:string};
type ObjectiveResult={descriptor?:string;unit?:string;parent_value?:number;child_value?:number;status:string};
type Receipt={goal_status?:string;parent?:ProfileData;child?:ProfileData;changed_atoms?:unknown;changed_bonds?:unknown;atom_mapping?:unknown;objective_qualification?:ObjectiveResult;stereo?:unknown};
type Proposal={proposal_id:string;ordinal:number;status:string;reason?:string;receipt?:Receipt};
type Generation={id:string;status:string;objective:string;identity_hash:string;model:string;reason?:string;proposal_provenance?:string;response_model?:string;proposals?:Proposal[];usage?:{total_tokens?:number}};
const provider='/providers/deepseek';
const active=(g:Generation)=>['PREPARED','DISPATCHING','SENT','PROCESSING'].includes(g.status);

function reasonText(reason:string|undefined,t:Translate){
  if(!reason)return '';
  if(/401|KEY_REQUIRED|CREDENTIAL|INVALID_KEY|AUTHENTICATION/.test(reason))return t('请重新配置本次会话的 Key。','Replace the key for this session.');
  if(/402|BALANCE|ACCOUNT_UNAVAILABLE/.test(reason))return t('请在 DeepSeek 账户检查余额。','Check your DeepSeek account balance.');
  if(/429|RATE_LIMIT/.test(reason))return t('DeepSeek 已限流。稍后可主动发起新的生成。','DeepSeek rate limited this request. You can start another generation later.');
  if(/MODEL|CONFIGURATION/.test(reason))return t('请检查所选模型和本机会话设置。','Check the selected model and local session settings.');
  if(/SITE|REGION|SCAFFOLD|CORE/.test(reason))return t('母体可编辑区域与本次操作不匹配。','The requested edit is outside the eligible parent region.');
  if(/STEREO|CHIRAL/.test(reason))return t('立体化学保留检查未通过。','The edit failed stereochemistry checks.');
  if(/DUPLICATE/.test(reason))return t('已有相同的化学身份。','This chemical identity is already registered.');
  if(/ATOM|MAP|BOND|VALENCE|FRAGMENT/.test(reason))return t('原子映射、键或分子结构检查未通过。','The edit failed atom mapping, bond or molecular structure checks.');
  if(/SCHEMA|PROPOSAL|TRUNCATED|TOOL/.test(reason))return t('模型提案未通过格式或完整性检查。','The model proposal failed format or completeness checks.');
  return t('所选范围未通过验证。可在技术详情查看记录。','Validation failed for this scope. See the technical details.');
}

function Profile({label,profile}:{label:string;profile?:ProfileData}){
  if(!profile)return null;
  const depiction=profile.highlighted_svg??profile.svg;
  return <figure><figcaption>{label}</figcaption>{depiction&&<img className="mol-image" width="245" height="150" alt={label} src={'data:image/svg+xml;charset=utf-8,'+encodeURIComponent(depiction)}/>}<small className="mono">{profile.identity?.canonical_isomeric_smiles}</small></figure>;
}
function Goal({result,t}:{result?:ObjectiveResult;t:Translate}){
  if(!result?.descriptor)return <p>{t('优化目标仍为待验证假设。','The optimization objective remains a hypothesis.')}</p>;
  return <p>{result.descriptor} · {result.parent_value} → {result.child_value} {result.unit==='Da'?'Da':''} · {result.status==='DESCRIPTOR_GOAL_MET'?t('达到描述符目标','Descriptor goal met'):t('未达到描述符目标','Descriptor goal not met')}</p>;
}
export function AiEditing({base,version,candidate,t}:{base:string;version:string;candidate:Candidate;t:Translate}){
  const path=base+'/syncraft/generations';
  const keyInput=useRef<HTMLInputElement>(null), locked=useRef(false), pending=useRef<{fingerprint:string;id:string}|null>(null);
  const [credential,setCredential]=useState<Credential|null>(null),[objective,setObjective]=useState(''),[model,setModel]=useState('deepseek-flash'),[count,setCount]=useState(1);
  const [rows,setRows]=useState<Generation[]>([]),[busy,setBusy]=useState(false),[loading,setLoading]=useState(true),[error,setError]=useState(''),[hasKey,setHasKey]=useState(false),[replacing,setReplacing]=useState(false);
  const live=useRef(false);
  const load=useCallback(async()=>{
    const [cred,history]=await Promise.all([get<Credential>(provider+'/status'),get<{items:Generation[]}>(path+'?version_id='+encodeURIComponent(version))]);
    if(live.current){setCredential(cred);setRows(history.items.filter(x=>x.identity_hash===candidate.identity_hash));setLoading(false);}
  },[path,version,candidate.identity_hash]);
  useEffect(()=>{live.current=true;load().catch(()=>{if(live.current){setError('LOAD');setLoading(false);}});return()=>{live.current=false;};},[load]);
  useEffect(()=>{
    if(!credential?.expires_at)return;
    const timer=setTimeout(()=>{void load().catch(()=>{});},Math.max(0,Date.parse(credential.expires_at)-Date.now())+100);
    return ()=>clearTimeout(timer);
  },[credential?.expires_at,load]);
  const processing=rows.some(active);
  useEffect(()=>{if(!processing)return;const timer=setInterval(()=>{void load().catch(()=>{});},2500);return()=>clearInterval(timer);},[processing,load]);
  function forgetInput(){if(keyInput.current)keyInput.current.value='';setHasKey(false);}
  async function configure(){
    const value=keyInput.current?.value.trim();
    if(!value)throw new Error('KEY_REQUIRED');
    try{
      const cred=await post<Credential>(provider+'/configure',{key:value},crypto.randomUUID());
      if(live.current){setCredential(cred);setReplacing(false);}
    }finally{forgetInput();}
  }
  function issue(e:unknown){return e instanceof ApiError?e.code:e instanceof TypeError?'NETWORK':'UNAVAILABLE';}
  async function run(action:'configure'|'clear'|'generate'|'resume',previous?:string){
    if(locked.current||loading)return;
    locked.current=true;setBusy(true);setError('');
    try{
      if(action==='clear'){const cred=await post<Credential>(provider+'/clear',{},crypto.randomUUID());forgetInput();if(live.current){setCredential(cred);setReplacing(false);}return;}
      if(action==='resume'&&previous){
        await post<Generation>(path+'/'+encodeURIComponent(previous)+'/resume-local',{},crypto.randomUUID());
        if(live.current)await load();
        return;
      }
      if(hasKey)await configure();
      if(action==='configure')return;
      if(!live.current)return;
      const body={version_id:version,identity_hash:candidate.identity_hash,objective:objective.trim(),model,candidate_count:count,...(previous?{previous_generation_id:previous}:{})};
      const fingerprint=JSON.stringify(body);
      if(pending.current?.fingerprint!==fingerprint)pending.current={fingerprint,id:crypto.randomUUID()};
      const result=await post<Generation>(path,body,pending.current.id);
      if(live.current){setRows(old=>[result,...old.filter(x=>x.id!==result.id)]);await load();}
    }catch(e){if(live.current){setError(issue(e));await load().catch(()=>{});}}
    finally{locked.current=false;if(live.current)setBusy(false);}
  }
  const last=rows[0];
  const ready=!busy&&!loading&&!processing&&objective.trim().length>0&&(hasKey||credential?.configured)&&(!replacing||hasKey);
  const canEditKey=!credential?.configured||replacing;
  return <section className="ai-editor panel" data-testid="ai-editor"><h3>{t('AI 辅助分子改构','AI-assisted molecular editing')}</h3>
    <p><strong>{candidate.mol_id}</strong> · {t('当前母体','Selected parent')}</p>
    <div className="fields">{canEditKey&&<label>DeepSeek API Key<input ref={keyInput} type="password" autoComplete="off" spellCheck={false} maxLength={512} onChange={e=>setHasKey(Boolean(e.target.value.trim()))}/></label>}
    <div className="actions">{canEditKey&&<button type="button" disabled={!hasKey||busy||loading} onClick={()=>void run('configure')}>{t('配置 Key','Configure key')}</button>}
    {credential?.configured&&<><span>{t('当前会话已配置','Configured for this session')}</span><button type="button" disabled={busy} onClick={()=>setReplacing(true)}>{t('更换','Replace key')}</button><button type="button" disabled={busy} onClick={()=>void run('clear')}>{t('清除','Clear key')}</button></>}</div></div>
    <label>{t('优化目标','Optimization objective')}<textarea maxLength={500} value={objective} onChange={e=>setObjective(e.target.value)} placeholder={t('例如，保留骨架及立体构型，探索降低 cLogP 的外围改构','For example, preserve the scaffold and stereochemistry while exploring lower cLogP.')}/></label>
    <details><summary>{t('生成设置','Generation settings')}</summary><div className="fields"><label>{t('模型','Model')}<select value={model} onChange={e=>setModel(e.target.value)}><option value="deepseek-flash">DeepSeek Flash</option><option value="deepseek-v4-pro">DeepSeek Pro</option></select></label>
    <label>{t('候选数','Proposals')}<select value={count} onChange={e=>setCount(Number(e.target.value))}>{[1,2,3].map(n=><option key={n}>{n}</option>)}</select></label></div></details>
    <p>{t('点击生成，将向 DeepSeek 发送该母体的结构、可编辑区域和目标，并使用你的账户。','Generate sends this parent structure, its permitted regions and your objective to DeepSeek using your account.')}</p>
    {last?.status==='UNKNOWN'&&<p role="status">{t('上一次结果无法确认，可能已计费。只有主动重新生成才会发送新请求。','The previous outcome is unknown and may have been billed. Only a new generation sends another request.')}</p>}
    <button className="primary" type="button" data-testid="generate-proposal" disabled={!ready} onClick={()=>void run('generate',last?.id)}>{processing?t('生成处理中','Generation in progress'):last?t('发起新的生成','Start a new generation'):t('生成','Generate')}</button>
    {error&&<p role="alert">{error==='LOAD'||error==='NETWORK'?t('暂时无法读取生成状态。请刷新以查看已保存的请求。','Generation status is unavailable. Refresh to review saved requests.'):reasonText(error,t)}</p>}
    {rows.map(g=><article key={g.id} className="report" data-testid="ai-generation"><h4>{g.objective}</h4><p>{g.response_model??g.model} · {({PROCESSING:t('正在进行本地化学验证','Validating chemistry locally'),PREPARED:t('已准备','Prepared'),DISPATCHING:t('已发送，等待响应','Waiting for response'),UNKNOWN:t('结果未知','Outcome unknown'),FAILED:t('生成失败','Generation failed'),COMPLETED:t('生成已结束','Generation finished')} as Record<string,string>)[g.status]??g.status} {g.usage?.total_tokens!=null?' · '+g.usage.total_tokens+' tokens':''}</p>
    {g.proposal_provenance&&<p>{t('提案来源','Proposal source')} · {g.proposal_provenance}</p>}
    {g.status==='PROCESSING'&&<button type="button" disabled={busy} onClick={()=>void run('resume',g.id)}>{t('继续本地化学验证','Resume local validation')}</button>}
    {g.reason&&<p>{reasonText(g.reason,t)}</p>}{g.proposals?.map((p,i)=><section key={p.proposal_id??i}><strong>{t('提案','Proposal')} {i+1}</strong> · {p.status==='REJECTED'?t('化学验证未通过','Rejected'):p.status==='DUPLICATE'?t('已有身份','Existing identity'):t('已通过本地化学验证','Passed local chemical QC')}
    {p.reason&&<p>{reasonText(p.reason,t)}</p>}{p.receipt&&<><div className="fields"><Profile label={t('母体','Parent')} profile={p.receipt.parent}/><Profile label={t('衍生物','Derivative')} profile={p.receipt.child}/></div><Goal result={p.receipt.objective_qualification} t={t}/><p>{t('预测 IC50-like 未计算','Predicted IC50-like has not been computed.')}</p></>}
    <details><summary>{t('科研详情','Scientific details')}</summary><pre style={{whiteSpace:'pre-wrap'}}>{JSON.stringify({reason:p.reason,atom_mapping:p.receipt?.atom_mapping,changed_atoms:p.receipt?.changed_atoms,changed_bonds:p.receipt?.changed_bonds,objective:p.receipt?.objective_qualification},null,2)}</pre></details></section>)}</article>)}</section>;
}
