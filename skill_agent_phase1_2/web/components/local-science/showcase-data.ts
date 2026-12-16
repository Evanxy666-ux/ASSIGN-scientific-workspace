export const LOCKED_ASSIGN_TITLE='ASSIGN: Agent-aSsisted, Structure-Informed and reference-Guided computational screeNing of small molecules';
export const INTRO_SEEN='assign.showcase.intro.seen.v3';
export const VIDEO_ROOT='/api/v1/showcase';
export type Mode='intro15'|'full75';
export const duration=(m:Mode)=>m==='intro15'?15000:75000;
export function autoIntro(path:string,search:string,reduced:boolean,seen:string|null){
  const q=new URLSearchParams(search);
  return path==='/'&&!reduced&&seen!=='1'&&!q.has('study')&&!q.has('research')&&q.get('view')!=='tools'
    &&!['source','version','task','run','candidate','pose','reference','tools','parent','derivative','construct'].some(key=>q.has(key));
}
export const acts=[
  [0,'从海量化学空间到可审计的结构假说','From Vast Chemical Space to Auditable Structural Hypotheses'],
  [15,'跨靶点通用架构 · 六步清晰科研闭环','Multi-Target Architecture · Six-Step Linear Research Workflow'],
  [24,'规范化学身份质控 · 文献先导物与 PDB 实验结构锚定','Canonical Identity QC · Literature Leads & Experimental PDB Anchors'],
  [34,'云端 Boltz-2 结构预测 · 4.0 Å 参考重叠与残基接触','Cloud Boltz-2 3D Poses · 4.0 Å Reference Overlap & Residue Contacts'],
  [46,'靶点反钓定母体 · SynCraft 化学改构与二轮结构复算','Target-Fishing Parent Lock · SynCraft Editing & Round-2 Re-Evaluation'],
  [56,'单一科研报告中心 · 数据锁定的期刊级中英双语图文报告','Unified Report Center · Fact-Locked Journal-Grade Illustrated Manuscripts'],
  [67,'全链路 SHA-256 可审计 · 计算驱动但以实验验证为终局','End-to-End SHA-256 Auditable · Nominated Probes Pending Experimental Validation'],
] as const;
export const actAt=(ms:number)=>acts.reduce((i,[start],index)=>ms>=start*1000?index:i,0);
export const boundary='待实验验证的计算提名候选分子';
export const validation='Nominated Computational Probes Pending Experimental Validation';
export const repo='github.com/Evanxy666-ux/ASSIGN-scientific-workspace';
const storyboard=[
  [15,'directory','WORKSPACE','研究目录','跨靶点研究空间',['ROR1   ·   Q01973','P2Y14R   ·   Q15391','ADRB2   ·   P07550','CA2   ·   P00918']],
  [18.25,'cases','CASE LIBRARY','案例库','从靶点到问题',['ROR1   /   P2Y14R','ADRB2   /   CA2']],
  [20.75,'pipeline','P2Y14R   /   Q15391','六步工作流','同一研究上下文',['①  筛选入库','②  文献与参考结构','③  结合预测与口袋分析','④  靶点反钓与定母体','⑤  SynCraft 与 ADMET','⑥  实验提名与科研报告']],
  [24,'screening','01   /   IDENTITY','化学身份质控','去重与核验',['立体化学与结构核验']],
  [28.5,'literature','02   /   LITERATURE','文献先导物','化学证据',['文献记录与结构溯源']],
  [31.25,'reference','02   /   REFERENCE','实验参考结构','结构锚点',['规范残基映射']],
  [34,'wizard','03   /   BOLTZ-2','云端结构预测','1 → 2 → 3',['准备序列', '设置输入', '核对方案']],
  [37.7,'pose','03   /   POSE','预测结合构象','结构视图',['计算预测 · 待实验验证']],
  [42,'prediction','03   /   CONTACTS','口袋接触图谱','残基比较',['基于预测结构的几何分析']],
  [46,'fishing','04   /   FISHING','待验证靶点线索','靶点反钓',['Target Hypotheses Only', 'WORKFLOW_FIXTURE', '流程验证示例']],
  [49.5,'design','05   /   SYNCRAFT','化学改构','母体与衍生物',['结构与性质对比']],
  [52.5,'admet','05   /   COMPARISON','多维性质权衡','ADMET',['计算性质预测']],
  [56,'library','06   /   REPORTS','历史报告库','科研报告',['成文版本与语言']],
  [59,'reports','06   /   ARTICLE','研究手稿','图文报告',['ASSIGN / RESEARCH ARTICLE']],
  [61,'figure1','06   /   FIGURES','研究图组','图文对照',['从筛选漏斗到性质对比']],
  [64,'table','06   /   TABLE 1','多维比较','实验提名',['中文三线表', '待实验验证的计算提名候选分子']],
  [65.5,'appendix','06   /   TABLE S1','数据溯源','附录表 S1',['SHA-256 · 逐项可复核']],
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
    case 'screening':return shot(name,f.rows+' → '+f.unique,f.rows+' 条原始记录',f.unique+' 个规范 RDKit 身份','立体化学与结构核验');
    case 'literature':return shot(name,f.lead,'P2Y14R   ·   Q15391','文献记录与结构溯源');
    case 'reference':return shot(name,'PDB  '+f.reference,'公开结构锚点','规范残基映射');
    case 'pose':return shot(name,f.parent,f.ic50&&'预测 IC50-like: '+f.ic50+' nM',f.jaccard&&'4.0 Å 参考 Jaccard: '+f.jaccard,'预测构象 · 待实验验证');
    case 'prediction':return shot(name,f.plip?f.plip+'   PLIP':'残基接触',f.plip&&f.plip+' 项已登记 PLIP 相互作用','基于预测结构的几何分析',f.jaccard&&'4.0 Å · Jaccard '+f.jaccard);
    case 'fishing':return f.figures.length===7?shot(name,f.parent,'100 个口袋 → 85 个蛋白','3 个多结构域窗口 · 探索性假说'):shot(name,f.parent,...items);
    case 'design':return shot(f.rule?'本地规则改构':'AI 辅助化学改构',f.child,f.parent+' → '+f.child,f.rule?'本地重构 · 结构核验':'二轮结构预测与复算');
    case 'admet':return shot(name,f.retention?f.retention+'%':'ADMET',f.retention&&'母体接触保留率',f.childPlip&&f.childPlip+' 项 PLIP 相互作用',f.endpoints+' 项 ADMET 预测');
    case 'library':return shot(name,'中英双语','确定性本地成文',f.polished?'DeepSeek 学术论文润色 · 数据已锁':null,f.polished?'fact_lock = PASSED':null);
    case 'reports':return shot(name,f.polished?'数据已锁':'确定性成文','ASSIGN / RESEARCH ARTICLE','同一事实快照 · 图文贯穿');
    case 'figure1':return shot(name,'图 '+f.figures.join(' · '),'1400 × 960   /   '+f.figures.length+' 张主图',...items);
    case 'table':return shot(name,f.columns+' 列',...items);
    case 'appendix':return shot(name,f.appendix+' 行','附录表 S1',...items);
  }
  return shot(name,big,...items);
}
