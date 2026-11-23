'use client';
import {useState} from 'react';
import {websiteObservationKeys,type WebsiteFacts,type WebsiteObservation} from '@/lib/discovery-workflow';
import {useWorkspaceLanguage} from './workspace-language';

const questions={
 upload_record_visible:['网站保留上传记录','The website shows the upload record'],
 task_id_visible:['网站显示任务编号','The website shows a task ID'],
 query_structure_visible:['网站显示本次查询结构','The query structure is visible'],
 execution_record_visible:['可以查看执行记录','The execution record is visible'],
 original_results_downloadable:['可以下载原始结果','The original results can be downloaded'],
 original_receipt_capturable:['可以保存回执或网页记录','The original receipt or page record can be saved'],
} as const;

export function DrugclipWebsitePreflight({current,busy,record}:{current?:WebsiteObservation|null;busy:boolean;record:(facts:WebsiteFacts)=>void}){
 const {language}=useWorkspaceLanguage(),en=language==='en';
 const [upload,setUpload]=useState<WebsiteFacts['upload_format']>(current?.fields.upload_format??'UNCONFIRMED');
 const [returned,setReturned]=useState<WebsiteFacts['return_format']>(current?.fields.return_format??'UNCONFIRMED');
 const [checks,setChecks]=useState<Partial<Record<typeof websiteObservationKeys[number],boolean>>>(current?.fields??{});
 const complete=websiteObservationKeys.every(key=>typeof checks[key]==='boolean');
 function submit(e:React.FormEvent){
  e.preventDefault();
  if(!complete||busy)return;
  const facts=Object.fromEntries(websiteObservationKeys.map(key=>[key,checks[key]])) as Pick<WebsiteFacts,typeof websiteObservationKeys[number]>;
  record({...facts,upload_format:upload,return_format:returned});
 }
 return <details className="research-limitations"><summary>{en?'Review DrugCLIP website before upload':'上传前核查 DrugCLIP 网站'}</summary>
  <form className="research-native-form" onSubmit={submit}>
   <p>{en?'Record the formats and evidence visible on the website. The website task and original results must later be matched to this exact query.':'请记录网站实际显示的格式和证据。回传时仍须核对网站任务、查询分子与原始结果的对应关系。'}</p>
   <label>{en?'Accepted upload format':'网站接收的上传格式'}<select value={upload} onChange={e=>setUpload(e.target.value as typeof upload)}><option value="UNCONFIRMED">{en?'Unconfirmed':'尚未确认'}</option><option>SDF</option><option value="OTHER">{en?'Another format':'其他格式'}</option></select></label>
   <label>{en?'Available result format':'网站提供的返回格式'}<select value={returned} onChange={e=>setReturned(e.target.value as typeof returned)}><option value="UNCONFIRMED">{en?'Unconfirmed':'尚未确认'}</option><option>CSV</option><option value="OTHER">{en?'Another format':'其他格式'}</option></select></label>
   {websiteObservationKeys.map(key=><label key={key}>{questions[key][en?1:0]}<select value={checks[key]===undefined?'':String(checks[key])} onChange={e=>setChecks({...checks,[key]:e.target.value===''?undefined:e.target.value==='true'})}><option value="">{en?'Select an observation':'请选择观察结果'}</option><option value="true">{en?'Yes':'是'}</option><option value="false">{en?'No':'否'}</option></select></label>)}
   {(upload!=='SDF'||returned!=='CSV'||checks.original_results_downloadable===false)&&<p className="research-warning">{en?'This handoff requires SDF input and downloadable original CSV results. Check the current website formats before submitting.':'本次交接需要网站接收 SDF 并提供可下载的原始 CSV。提交前请确认格式。'}</p>}
   <button className="research-button" type="submit" disabled={!complete||busy}>{en?'Record website observation':'登记网站观察'}</button>
   {current&&<p role="status">{current.format_status==='MATCHES_LOCAL_HANDOFF'?(en?'Saved. Website formats match the registered handoff.':'已登记。网站格式与本次交接一致。'):(en?'Saved. The site formats or result availability require review.':'已登记。网站格式或结果下载条件仍需复核。')}</p>}
  </form></details>;
}
