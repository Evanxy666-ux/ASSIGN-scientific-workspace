// Presentation precision only. The raw API values and exported data are unchanged.
const numericFields=new Set(['predicted_IC50_nM','parent_median_nM','derivative_median_nM','derivative_min_nM','derivative_max_nM','parent_value','derivative_value','delta','raw_value','MW','QED','cLogP','TPSA','best_J_RES','score','seed17','seed29','seed43']);
export function formatScientificValue(value:unknown,field:string):string{
 const raw=value===null||value===undefined||String(value).trim()===''?'未记录':String(value);
 if(!numericFields.has(field)||!/^[-+]?(?:\d+\.?\d*|\.\d+)(?:e[-+]?\d+)?$/i.test(raw))return raw;
 const n=Number(raw);if(!Number.isFinite(n))return raw;
 if(n===0)return '0';
 if(Math.abs(n)<0.001||Math.abs(n)>=100000)return n.toExponential(3);
 return n.toLocaleString('en-US',{maximumSignificantDigits:5,useGrouping:false});
}
export function trustedReferenceUrl(value:unknown):string|null{
 if(typeof value!=='string')return null;
 try{const u=new URL(value);return u.protocol==='https:'?u.href:null}catch{return null}
}
