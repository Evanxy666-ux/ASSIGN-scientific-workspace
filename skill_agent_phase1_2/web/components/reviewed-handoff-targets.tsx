'use client';
import {useEffect,useState} from 'react';
import {api,ApiError,mutate} from '@/lib/platform-api';
import {TargetAnnotationBackground} from './target-annotations';
import {WebsiteReviewDocuments} from './website-review-documents';
import {OffTargetReviewDocuments} from './off-target-review-documents';
import {useWorkspaceLanguage} from './workspace-language';

type Resolution={panel:{id:string;research_id:string;payload:{handoff_id:string;status:string;targets:{accession:string}[]}};
  qualification_gate:{existing_qualification_applied:boolean};current_status:string};

export function ReviewedHandoffTargets({study,handoff,verified,qualifiedPanel,onVerify,onResolved}:{study:string;handoff:string;
  verified:boolean;qualifiedPanel:string|null;onVerify:()=>Promise<void>;onResolved:(id:string)=>void}){
  const en=useWorkspaceLanguage().language==='en';
  const [items,setItems]=useState<Resolution[]>([]),[busy,setBusy]=useState(false),[error,setError]=useState('');
  const [revision,reload]=useState(0);
  const path='/drugclip-handoffs/'+encodeURIComponent(handoff);
  useEffect(()=>{
    const c=new AbortController();
    api<{items:Resolution[]}>(path+'/resolve-targets',{signal:c.signal}).then(data=>{
      if(!c.signal.aborted){setItems(data.items.filter(r=>r.panel.research_id===study&&r.panel.payload.handoff_id===handoff));setError('');}
    }).catch(e=>{if(!c.signal.aborted)setError(e.message);});
    return ()=>c.abort();
  },[path,study,handoff,revision,qualifiedPanel]);
  async function check(){
    setBusy(true);setError('');
    try{
      if(!verified)await onVerify();
      else {
        const result=await mutate<Resolution>(path+'/resolve-reviewed-targets',{});
        if(result.panel.research_id!==study||result.panel.payload.handoff_id!==handoff)throw Error(en?'Study binding changed.':'研究绑定已改变。');
        onResolved(result.panel.id);
      }
      reload(r=>r+1);
    }catch(e){
      setError(e instanceof ApiError&&e.detailCode==='APPROVED_PROTEIN_SOURCE_REVIEW_REQUIRED'?
        (en?'An independent review of the protein identity and original structure sources is required.':'请先取得返回蛋白身份与结构原件的独立审核记录。'):
        e instanceof Error?e.message:(en?'Review unavailable.':'核验暂不可用。'));
    }finally{setBusy(false);}
  }
  const exact=items.find(r=>verified&&r.panel.id===qualifiedPanel&&r.qualification_gate.existing_qualification_applied);
  const panels=items.filter(r=>r.panel.payload.status==='SOURCE_TARGET_SELECTED').map((r,i)=>({id:r.panel.id,
    label:r.panel.payload.targets.map(t=>t.accession).join(', ')+' · '+(en?'review ':'审核 ')+(i+1)}));
  return <section className="research-section"><h3>{en?'Returned target qualification':'返回靶点资格'}</h3>
    <p>{verified?(en?'The original website query is verified. Use the reviewed structures and constructs for this return.':'原网站查询归属已核验。请使用本次回传已审核的结构与构建体。'):
      (en?'An independent review must link the submitted molecule, website task and returned file.':'须由独立审核关联提交分子、网站任务及返回文件。')}</p>
    <button className="research-button" disabled={busy} onClick={check}>{verified?(en?'Resolve reviewed targets':'解析已审核靶点'):(en?'Check registered query evidence':'核对已登记的查询证据')}</button>
    {error&&<p role="alert">{error}</p>}
    {!verified&&<WebsiteReviewDocuments key={handoff} path={path} en={en} refresh={onVerify}/>}
    {verified&&<OffTargetReviewDocuments key={study+'/'+handoff} {...{en,study,handoff,panels,qualifiedPanel}}
      onDone={id=>{reload(r=>r+1);onResolved(id);}}/>}
    {exact?.panel.payload.targets.map(t=><TargetAnnotationBackground key={t.accession} research={study} accession={t.accession}/>)}
  </section>;
}
