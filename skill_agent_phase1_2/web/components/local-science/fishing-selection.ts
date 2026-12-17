type Identity={version_id:string;identity_hash:string;full_inchikey:string};
type Subject=Identity & {id:string;role:'PARENT'|'CANDIDATE'|'DERIVATIVE'};
type Handoff=Identity & {id:string;research_id:string;returns:{version_id:string;handoff_id:string}[]};

const key=(row:Identity)=>[row.version_id,row.identity_hash,row.full_inchikey].join(':');
const hasReturn=(h:Handoff)=>h.returns.some(r=>r.version_id===h.version_id&&r.handoff_id===h.id);

export function fishingSelection<S extends Subject,H extends Handoff>(
  subjects:S[],items:H[],research:string,version:string|undefined,query:URLSearchParams,
  manualSubject:string,manualHandoff:string,
){
  const available=subjects.filter(s=>!version||s.version_id===version);
  const registered=items.filter(h=>h.research_id===research&&(!version||h.version_id===version));
  const completed=registered.filter(hasReturn);
  const preferred=available.find(s=>s.role==='PARENT');
  function linked(rows:H[]){
    const keys=new Set(rows.map(key));
    const matches=(s:S)=>keys.has(key(s));
    return available.find(s=>s.role==='PARENT'&&matches(s))??available.find(matches);
  }
  function requested(name:'parent'|'derivative'|'candidate'){
    const id=query.get(name);
    return id?available.find(s=>s.id===id||s.identity_hash===id):undefined;
  }
  const subject=available.find(s=>s.id===manualSubject)
    ??linked(completed)??linked(registered)
    ??requested('derivative')??requested('parent')??preferred??requested('candidate')??available[0];
  const scoped=subject?registered.filter(h=>key(h)===key(subject)):[];
  const active=scoped.find(h=>h.id===manualHandoff)??scoped.find(hasReturn)??scoped[0];
  return {available,subject,scoped,active};
}
