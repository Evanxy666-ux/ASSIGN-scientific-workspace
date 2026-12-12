export const LOCKED_ASSIGN_TITLE='ASSIGN: Agent-aSsisted, Structure-Informed and reference-Guided computational screeNing of small molecules';
export const INTRO_SEEN='assign.showcase.intro.seen.v1';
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
  [34,'云端 Boltz-2 结构预测 · 4.0 Å 参考重叠与 PLIP 接触图谱','Cloud Boltz-2 3D Poses · 4.0 Å Reference Overlap & PLIP Contacts'],
  [46,'靶点反钓定母体 · SynCraft 化学改构与二轮结构复算','Target-Fishing Parent Lock · SynCraft Editing & Round-2 Re-Evaluation'],
  [56,'单一科研报告中心 · 数据锁定的期刊级中英双语图文报告','Unified Report Center · Fact-Locked Journal-Grade Illustrated Manuscripts'],
  [67,'全链路 SHA-256 可审计 · 计算驱动但以实验验证为终局','End-to-End SHA-256 Auditable · Nominated Probes Pending Experimental Validation'],
] as const;
export const actAt=(ms:number)=>acts.reduce((i,[start],index)=>ms>=start*1000?index:i,0);
export const boundary='待实验验证的计算提名候选分子';
export const validation='Nominated Computational Probes Pending Experimental Validation';
export const repo='github.com/Evanxy666-ux/ASSIGN-scientific-workspace';
export const shots=[
  [15,'directory','WORKSPACE','研究目录','跨靶点研究空间',['ROR1   ·   Q01973','P2Y14R   ·   Q15391','ADRB2   ·   P07550','CA2   ·   P00918']],
  [18.25,'cases','CASE LIBRARY','案例库','从靶点到问题',['ROR1   /   P2Y14R','ADRB2   /   CA2']],
  [20.75,'pipeline','P2Y14R   /   Q15391','六步工作流','同一研究上下文',['①  筛选入库','②  文献与参考结构','③  结合预测与口袋分析','④  靶点反钓与定母体','⑤  SynCraft 与 ADMET','⑥  实验提名与科研报告']],
  [24,'screening','01   /   IDENTITY','化学身份质控','14 → 13',['14 条原始记录','13 个规范 RDKit 身份','立体化学与结构核验']],
  [28.5,'literature','02   /   LITERATURE','文献先导物','PPTN',['P2Y14R   ·   Q15391','文献记录与结构溯源']],
  [31.25,'reference','02   /   REFERENCE','实验参考结构','PDB  9J0I',['公开结构锚点','规范残基映射']],
  [34,'wizard','03   /   BOLTZ-2','云端结构预测','1 → 2 → 3',['Paratera-4090','冻结 MSA · 同源复算','复用已保存结果']],
  [37.7,'pose','03   /   POSE','预测结合构象','89380218',['预测 IC50-like: 293.9 nM','Predicted IC50-like','4.0 Å 参考 Jaccard: 0.5517']],
  [42,'prediction','03   /   CONTACTS','口袋接触图谱','15   PLIP',['15 项已登记 PLIP 相互作用','基于预测结构的几何分析','9J0I 参考 · 4.0 Å / 0.5517']],
  [46,'fishing','04   /   FISHING','待验证靶点线索','89380218',['Target Hypotheses Only','WORKFLOW_FIXTURE','流程验证示例 · 固定母体']],
  [49.5,'design','05   /   SYNCRAFT','AI 辅助化学改构','89380218-SC1',['89380218 → 89380218-SC1','二轮结构预测与复算']],
  [52.5,'admet','05   /   COMPARISON','多维性质权衡','88.89%',['母体接触保留率','14 项 PLIP 相互作用','41 项 ADMET 预测']],
  [56,'library','06   /   REPORTS','历史报告库','中英双语',['确定性本地成文','DeepSeek 学术论文润色 · 数据已锁','fact_lock = PASSED']],
  [59,'reports','06   /   ARTICLE','研究手稿','数据已锁',['ASSIGN / RESEARCH ARTICLE','同一事实快照 · 图文贯穿']],
  [61,'figure1','06   /   FIGURES','研究图组','01 – 04',['1400 × 960   /   四张主图','从筛选漏斗到性质对比']],
  [64,'table','06   /   TABLE 1','多维比较','18 列',['中文三线表','待实验验证的计算提名候选分子']],
  [65.5,'appendix','06   /   TABLE S1','数据溯源','110 行',['附录表 S1','SHA-256 · 逐项可复核']],
] as const;
export const plateNames=[...shots.map(s=>s[1]),'figure2','figure3','figure4','molecule','featured'];
