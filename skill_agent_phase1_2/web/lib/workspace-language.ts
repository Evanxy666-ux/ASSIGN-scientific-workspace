export const languages = ['zh-CN', 'en'] as const;
export type Language = typeof languages[number];
export function availableLanguage(value: string | null): Language | null {
  return languages.find(item => value === item) ?? null;
}
export const languageKey = 'assign.workspace.language';
type Label = readonly [string, string];
const labels = {
  workspace:['研究工作区','Research workspace'], screening:['筛选与候选','Screening & candidates'], molecular:['分子证据','Molecular evidence'],
  fishing:['脱靶与通路','Off-target & pathways'], syncraft:['分子优化','Molecular optimization'], reports:['报告与证据','Reports & evidence'],
  expert:['专家与系统','Expert & system'], overview:['研究概览','Research overview'], literature:['文献与参考物','Literature & leads'],
  candidates:['候选分子','Candidates'], interactions:['预测结构与接触','Predicted structures & contacts'], admet:['ADMET 与开发性','ADMET & developability'],
  nominations:['实验候选提名','Experimental nominations'], 'target-fishing':['脱靶与通路','Off-target & pathways'],
  skip:['跳至研究内容','Skip to research'], menu:['打开导航','Open navigation'], close:['关闭导航','Close navigation'], nav:['科研导航','Research navigation'],
  foot:['可追溯的科研证据','Traceable scientific evidence'], predictionLimit:['预测结果尚待实验验证。','Predictions require experimental validation.'],
  language:['界面语言','Interface language'], research:['研究','Research'], identity:['分子身份','Molecular identity'], evidence:['查看分子证据','View molecular evidence'],
  choose:['选择进入优化','Select for optimization'], candidatesIntro:['根据本次筛选证据选择母体，并记录纳入理由。','Choose parent molecules from the screening evidence and record your selection.'],
  selectStudy:['选择研究','Select a study'], loading:['正在读取研究记录…','Loading research records…'], loadIssue:['暂时无法读取研究记录。','Research records could not be loaded.'],
  historic:['打开已有筛选与预测记录','Open existing screening and prediction records'], retry:['重新读取','Reload'], source:['筛选记录','Screening record'],
  selectSource:['选择本次筛选记录','Choose a screening record'], emptyStudy:['当前没有研究。','No studies are registered.'], emptySource:['这项研究尚无可用于母体优选的正式筛选记录。','This study has no registered screening result available for parent selection.'],
  stage:['优选阶段','Selection stage'], early:['早期优选','Early selection'], informed:['脱靶证据优选','Off-target evidence review'],
  earlyLimit:['尚未评价的脱靶风险未知。','Off-target risk is unknown where assessments are missing.'],
  lateLimit:['脱靶结果仅在已核验的靶点和计算范围内解释。','Interpret off-target evidence within the qualified target and protocol.'],
  eligible:['筛选合格','Screening eligible'], editable:['已确认可改构','Verified editable'], selected:['已选母体','Selected parents'],
  unverified:['可改构性待核验','Editability unverified'], ineligible:['筛选资格不足','Screening ineligible'],
  setup:['选择设置','Selection settings'], mode:['选择方式','Selection mode'], manual:['人工选择','Manual'], recommended:['平台推荐','Recommended'], hybrid:['锁定并推荐','Hybrid'],
  objective:['优选目标','Prioritization objective'], balanced:['均衡优化','Balanced optimization'], targetPriority:['优先主靶证据','Target evidence priority'],
  opportunity:['开发性优化机会','Developability opportunity'], diversity:['化学结构多样性','Chemical diversity'], count:['目标母体数','Requested parents'],
  recommend:['生成推荐','Recommend parents'], working:['处理中…','Working…'], results:['筛选结果','Screening results'], chooseRow:['选择母体','Select parent'],
  lock:['锁定母体','Lock parent'], evidenceDetails:['证据与适用范围','Evidence & applicability'], selectReason:['选择或调整的理由','Selection or override rationale'],
  saved:['选择已登记','Selection recorded'], save:['登记选择','Record selection'], pending:['尚未登记','Unsaved selection'],
  none:['此筛选记录没有候选母体。','This screening record contains no candidate parents.'],
  zero:['选择零个母体可结束本次优化筛选。','Select zero parents to close this selection without optimization.'],
  insufficient:['当前合格且可比较的母体不足。','Too few eligible and comparable parents.'],
  invalidLocks:['锁定的母体不满足当前资格或数量。','The locked parents exceed the count or do not qualify.'],
  invalidCount:['母体数量必须是范围内的非负整数。','Enter a whole number within the available range.'],
  change:['筛选依据已改变，请重新读取后选择。','The screening evidence changed. Reload before selecting.'],
  error:['操作未完成，请核查输入或重新读取。','The operation could not be completed. Check inputs or reload.'],
  chosen:['已推荐','Recommended'], notChosen:['未推荐','Not recommended'], pareto:['Pareto 层级','Pareto front'],
  neighbour:['最近结构相似度','Nearest structure similarity'], uncertainty:['对数值扰动敏感','Sensitive to numerical perturbations'],
  stableCount:['扰动情景入选次数','Selections across perturbation scenarios'], noInference:['登记选择后，计算仍需组合授权。','Compute authorization follows selection in the portfolio.'],
  provenance:['可追溯记录','Traceability'], scientificId:['稳定身份','Stable identity'], snapshot:['证据快照','Evidence snapshot'], rules:['推荐规则','Recommendation rule'],
  noMetrics:['尚无可用于本次优选的指标。','No metrics are available for this selection.'], why:['依据','Rationale'], missing:['缺失','Missing'],
  saveRequired:['请先生成当前设置的推荐。','Generate a recommendation for these settings first.'], structure:['分子结构','Molecular structure'], index:['记录','Record'],
  conflict:['更新冲突，请读取最新选择。','Another decision was recorded. Reload the latest selection.'], notEditable:['仅可选择已确认可改构的合格母体。','Only eligible parents with verified editability can be selected.'],
  evidenceTab:['筛选与预测证据','Screening evidence'], selectionTab:['母体优选','Parent selection'],
  metric:['指标','Metric'], value:['数值','Value'], qualify:['适用性','Qualification'], notAvailable:['暂无有效数据','No qualified data'],
  data:['研究数据','Study data'], detail:['查看详情','View details'], collected:['筛选批次','Screening collection'],
  alternatives:['可能替代母体','Possible alternatives'], checked:['已记录','Registered'], unknown:['未核验','Unverified'],
} satisfies Record<string, Label>;
export type LabelKey = keyof typeof labels;
export function label(language: Language, key: LabelKey) { return labels[key][language === 'en' ? 1 : 0]; }
