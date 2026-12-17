'use client';
import {useCallback,useEffect,useRef,useState} from 'react';
import {BudgetLine,CredentialLabel,type CredentialStatus as Credential} from './assistant-budget';
import {ApiError,get,post} from './api-client';
import type {Candidate,MoleculeProfile,Translate} from './science-types';

type ProfileData=MoleculeProfile & {highlighted_svg?:string};
type ObjectiveResult={descriptor?:string;unit?:string;parent_value?:number;child_value?:number;status:string};
type Receipt={goal_status?:string;parent?:ProfileData;child?:ProfileData;changed_atoms?:unknown;changed_bonds?:unknown;atom_mapping?:unknown;objective_qualification?:ObjectiveResult;stereo?:unknown};
export type Proposal={proposal_id:string;ordinal:number;status:string;reason?:string;receipt?:Receipt};
export type Generation={id:string;status:string;objective:string;identity_hash:string;model:string;reason?:string;proposal_provenance?:string;response_model?:string;proposals?:Proposal[];usage?:{total_tokens?:number}};
const provider='/providers/deepseek';
const active=(g:Generation)=>['PREPARED','DISPATCHING','SENT','PROCESSING'].includes(g.status);

export function reasonText(reason:string|undefined,t:Translate){
  if(!reason)return '';
  if(reason==='DEEPSEEK_CNY_CAP_EXCEEDED')return t('项目累计模型预算不足，本次未派发。','Insufficient budget. This request was not sent.');
  if(/401|KEY_REQUIRED|CREDENTIAL|INVALID_KEY|AUTHENTICATION/.test(reason))return t('请重新配置本机 DeepSeek Key。','Replace the local DeepSeek key.');
  if(/402|BALANCE|ACCOUNT_UNAVAILABLE/.test(reason))return t('请在 DeepSeek 账户检查余额。','Check your DeepSeek account balance.');
  if(/429|RATE_LIMIT/.test(reason))return t('DeepSeek 已限流。稍后可主动发起新的生成。','DeepSeek rate limited this request. You can start another generation later.');
  if(/MODEL|CONFIGURATION/.test(reason))return t('请检查所选模型和本机会话设置。','Check the selected model and local session settings.');
  if(/SITE|REGION|SCAFFOLD|CORE/.test(reason))return t('母体可编辑区域与本次操作不匹配。','The requested edit is outside the eligible parent region.');
  if(/STEREO|CHIRAL/.test(reason))return t('立体化学保留检查未通过。','The edit failed stereochemistry checks.');
  if(/DUPLICATE/.test(reason))return t('已有相同的化学身份。','This chemical identity is already registered.');
  if(/ATOM|MAP|BOND|VALENCE|FRAGMENT/.test(reason))return t('原子映射、键或分子结构检查未通过。','The edit failed atom mapping, bond or molecular structure checks.');
  if(reason.startsWith('INVALID_PROPOSAL_RATIONALE'))return t('brief_rationale 格式验证失败，尚未进入 RDKit 重构。','Proposal formatting failed at brief_rationale, before RDKit reconstruction.');
  if(/SCHEMA|PROPOSAL|TRUNCATED|TOOL/.test(reason))return t('模型提案未通过格式或完整性检查。','The model proposal failed format or completeness checks.');
  return t('所选范围未通过验证。可在技术详情查看记录。','Validation failed for this scope. See the technical details.');
}

export {CampaignPanel} from './full-loop';

export function AiEditing({base,version,candidate,t,onSaved}:{onSaved:()=>void;base:string;version:string;candidate:Candidate;t:Translate}){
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
        if(live.current){await load();onSaved();}
        return;
      }
      if(hasKey)await configure();
      if(action==='configure')return;
      if(!live.current)return;
      const body={version_id:version,identity_hash:candidate.identity_hash,objective:objective.trim(),model,candidate_count:count,...(previous?{previous_generation_id:previous}:{})};
      const fingerprint=JSON.stringify(body);
      if(pending.current?.fingerprint!==fingerprint)pending.current={fingerprint,id:crypto.randomUUID()};
      const result=await post<Generation>(path,body,pending.current.id);
      if(live.current){setRows(old=>[result,...old.filter(x=>x.id!==result.id)]);await load();onSaved();}
    }catch(e){if(live.current){setError(issue(e));await load().catch(()=>{});}}
    finally{locked.current=false;if(live.current)setBusy(false);}
  }
  const last=rows[0];
  const ready=!busy&&!loading&&!processing&&objective.trim().length>0&&(hasKey||credential?.configured)&&(!replacing||hasKey);
  const canEditKey=!credential?.configured||replacing;
  return <section className="ai-editor panel" data-testid="ai-editor"><h3>{t('AI 辅助分子改构','AI-assisted molecular editing')}</h3>
    {credential?.cny_budget&&<BudgetLine budget={credential.cny_budget} en={t('zh','en')==='en'}/>}
    <p><strong>{candidate.mol_id}</strong> · {t('当前母体','Selected parent')}</p>
    <div className="fields">{canEditKey&&<label>DeepSeek API Key<input ref={keyInput} type="password" autoComplete="off" spellCheck={false} maxLength={512} onChange={e=>setHasKey(Boolean(e.target.value.trim()))}/></label>}
    <div className="actions">{canEditKey&&<button type="button" disabled={!hasKey||busy||loading} onClick={()=>void run('configure')}>{credential?.storage_mode==='LOCAL_DPAPI_PERSISTENT'?t('保存并记住本机 Key','Save key on this computer'):t('保存本次会话','Save session key')}</button>}
    {credential?.configured&&<><CredentialLabel status={credential} en={t('zh','en')==='en'}/>
      <button type="button" disabled={busy} onClick={()=>{forgetInput();setReplacing(value=>!value);}}>{replacing?t('取消更换','Cancel replacement'):t('更换 Key','Replace key')}</button>
      <button type="button" disabled={busy} onClick={()=>{if(window.confirm(t('彻底清除本机保存的 DeepSeek Key？','Clear the DeepSeek key saved on this computer?')))void run('clear');}}>{t('彻底清除','Clear saved key')}</button>
    </>}</div></div>
    <label>{t('优化目标','Optimization objective')}<textarea maxLength={500} value={objective} onChange={e=>setObjective(e.target.value)} placeholder={t('例如，保留骨架及立体构型，探索降低 cLogP 的外围改构','For example, preserve the scaffold and stereochemistry while exploring lower cLogP.')}/></label>
    <details><summary>{t('生成设置','Generation settings')}</summary><div className="fields"><label>{t('模型','Model')}<select value={model} onChange={e=>setModel(e.target.value)}><option value="deepseek-flash">DeepSeek Flash</option><option value="deepseek-v4-pro">DeepSeek Pro</option></select></label>
    <label>{t('候选数','Proposals')}<select value={count} onChange={e=>setCount(Number(e.target.value))}>{[1,2,3].map(n=><option key={n}>{n}</option>)}</select></label></div></details>
    <p>{t('点击生成，将向 DeepSeek 发送该母体的结构、可编辑区域和目标，并使用你的账户。','Generate sends this parent structure, its permitted regions and your objective to DeepSeek using your account.')}</p>
    {last?.status==='UNKNOWN'&&<p role="status">{t('上一次结果无法确认，可能已计费。只有主动重新生成才会发送新请求。','The previous outcome is unknown and may have been billed. Only a new generation sends another request.')}</p>}
    <button className="primary" type="button" data-testid="generate-proposal" disabled={!ready} onClick={()=>void run('generate',last?.id)}>{processing?t('生成处理中','Generation in progress'):last?t('发起新的生成','Start a new generation'):t('生成','Generate')}</button>
    {error&&<p role="alert">{error==='LOAD'||error==='NETWORK'?t('暂时无法读取生成状态。请刷新以查看已保存的请求。','Generation status is unavailable. Refresh to review saved requests.'):reasonText(error,t)}</p>}
    {rows.filter(g=>g.status==='PROCESSING').map(g=><button key={g.id} type="button" disabled={busy} onClick={()=>void run('resume',g.id)}>{t('继续本地化学验证','Resume local validation')}</button>)}
  </section>;
}
