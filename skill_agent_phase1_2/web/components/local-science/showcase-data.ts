export const LOCKED_ASSIGN_TITLE='ASSIGN: Agent-aSsisted, Structure-Informed and reference-Guided computational screeNing of small molecules';
export const INTRO_SEEN='assign.showcase.intro.seen.v4';
export const VIDEO_ROOT='/api/v1/showcase';
export type Mode='intro15'|'full75';
export const duration=(m:Mode)=>m==='intro15'?15000:75000;
export function autoIntro(path:string,search:string,reduced:boolean,seen:string|null){
  const q=new URLSearchParams(search);
  return path==='/'&&!reduced&&seen!=='1'&&!q.has('study')&&!q.has('research')&&q.get('view')!=='tools'
    &&!['source','version','task','run','candidate','pose','reference','tools','parent','derivative','construct'].some(key=>q.has(key));
}
export const acts=[
  [0,'Structure-guided screening','From Vast Chemical Space to Auditable Structural Hypotheses'],
  [15,'One workspace, six research steps','Multi-Target Architecture · Six-Step Linear Research Workflow'],
  [24,'Chemical identity and structural references','Canonical Identity QC · Literature Leads & Experimental PDB Anchors'],
  [34,'Prediction and consensus','Cloud Boltz-2 3D Poses · 4.0 Å Reference Overlap & Residue Contacts'],
  [46,'Exploratory targets and molecular editing','Target-Fishing Parent Lock · SynCraft Editing & Round-2 Re-Evaluation'],
  [56,'Manuscripts and source evidence','Unified Report Center · Fact-Locked Journal-Grade Illustrated Manuscripts'],
  [67,'Provenance and experimental priorities','End-to-End SHA-256 Auditable · Nominated Probes Pending Experimental Validation'],
] as const;
export const actAt=(ms:number)=>acts.reduce((i,[start],index)=>ms>=start*1000?index:i,0);
export const boundary='Computational probes pending validation';
export const validation='Nominated Computational Probes Pending Experimental Validation';
export const repo='github.com/Evanxy666-ux/ASSIGN-scientific-workspace';
const storyboard=[
  [15,'directory','WORKSPACE','Directory','Multi-target hub',['ROR1   ·   Q01973','P2Y14R   ·   Q15391','ADRB2   ·   P07550','CA2   ·   P00918']],
  [18.25,'cases','CASE LIBRARY','Case library','Research cases',['ROR1   /   P2Y14R','ADRB2   /   CA2']],
  [20.75,'pipeline','P2Y14R   /   Q15391','Six-step pipeline','One study',['①  Screening','②  Literature and references','③  Prediction and contacts','④  Target hypotheses','⑤  SynCraft and ADMET','⑥  Nominations and reports']],
  [24,'screening','01   /   IDENTITY','Chemical identity','Identity QC',['Stereochemistry and structure QC']],
  [28.5,'literature','02   /   LITERATURE','Literature lead','Evidence',['Literature and structural provenance']],
  [31.25,'reference','02   /   REFERENCE','Reference','PDB entry',['Canonical residue mapping']],
  [34,'wizard','03   /   BOLTZ-2','Structure prediction','1 → 2 → 3',['Prepare sequence', 'Define inputs', 'Review plan']],
  [37.7,'pose','03   /   POSE','Predicted pose','Structure',['Pending experimental validation']],
  [42,'prediction','03   /   CONTACTS','Pocket contacts','Residues',['Predicted contact geometry']],
  [46,'fishing','04   /   FISHING','Target hypotheses','Target fishing',['Target Hypotheses Only', 'WORKFLOW_FIXTURE', 'Illustrative workflow']],
  [49.5,'design','05   /   SYNCRAFT','Molecular editing','Parent and derivatives',['Structure and property comparison']],
  [52.5,'admet','05   /   COMPARISON','Property trade-offs','ADMET',['Predicted properties']],
  [56,'library','06   /   REPORTS','Report library','Manuscripts',['Revision and language']],
  [59,'reports','06   /   ARTICLE','Manuscript','Article',['ASSIGN / RESEARCH ARTICLE']],
  [61,'figure1','06   /   FIGURES','Figures','Evidence',['Screening to predicted properties']],
  [64,'table','06   /   TABLE 1','Comparison','Nominations',['Table 1', 'Computational probes pending validation']],
  [65.5,'appendix','06   /   TABLE S1','Provenance','Supplementary Table S1',['SHA-256 · Artifact digests']],
] as const;
export const plateNames=[...storyboard.map(s=>s[1]),'figure2','figure3','figure4','molecule','figure5','figure6','figure7'];
export type Facts={
  parent:string;child:string;rows:number;unique:number;lead:string;reference:string;
  ic50:string|null;jaccard:string|null;plip:string|null;retention:string|null;childPlip:string|null;
  polished:boolean;columns:number;appendix:number;figures:number[];rule:boolean;endpoints:number;
};
export const shotIndex=(t:number)=>storyboard.reduce((i,s,k)=>t>=s[0]?k:i,0);
export function shotAt(t:number,f?:Facts){
  const i=shotIndex(t);
  const [start,plate,step,name,big,items]=storyboard[i];
  const common={start,plate,step,length:(storyboard[i+1]?.[0]??67)-start,act:actAt(start*1000)};
  function shot(label:string,headline:string,...lines:(string|null)[]){
    return {...common,label,headline,lines:lines.filter((x):x is string=>!!x)};
  }
  if(f)switch(plate){
    case 'screening':return shot(name,f.rows+' → '+f.unique,f.rows+' source rows',f.unique+' unique RDKit identities','Stereochemistry and structure QC');
    case 'literature':return shot(name,f.lead,'P2Y14R   ·   Q15391','Literature and structural provenance');
    case 'reference':return shot(name,'PDB  '+f.reference,'Public structural anchor','Canonical residue mapping');
    case 'pose':return shot(name,f.parent,f.ic50&&'Predicted IC50-like: '+f.ic50+' nM',f.jaccard&&'4.0 Å reference Jaccard: '+f.jaccard,'Predicted pose · Pending validation');
    case 'prediction':return shot(name,f.plip?f.plip+'   PLIP':'Contacts',f.plip&&f.plip+' registered PLIP contacts','Predicted contact geometry',f.jaccard&&'4.0 Å · Jaccard '+f.jaccard);
    case 'fishing':return f.figures.length===7?shot(name,f.parent,'100 pockets → 85 proteins','3 domain windows · Hypotheses only'):shot(name,f.parent,...items);
    case 'design':return shot(f.rule?'Rule-based edit':'SynCraft edit',f.child,f.parent+' → '+f.child,f.rule?'Structure QC':'Round 2 structure prediction');
    case 'admet':return shot(name,f.retention?f.retention+'%':'ADMET',f.retention&&'Parent contacts retained',f.childPlip&&f.childPlip+' PLIP contacts',f.endpoints+' ADMET predictions');
    case 'library':return shot(name,'EN / ZH','Deterministic report',f.polished?'DeepSeek editing · Facts locked':null,f.polished?'fact_lock = PASSED':null);
    case 'reports':return shot(name,f.polished?'Facts locked':'Deterministic report','ASSIGN / RESEARCH ARTICLE','Single evidence snapshot');
    case 'figure1':return shot(name,'Figures '+f.figures.join(' · '),'1400 × 960   /   '+f.figures.length+' main figures',...items);
    case 'table':return shot(name,f.columns+' columns',...items);
    case 'appendix':return shot(name,f.appendix+' rows','Supplementary Table S1',...items);
  }
  return shot(name,big,...items);
}
