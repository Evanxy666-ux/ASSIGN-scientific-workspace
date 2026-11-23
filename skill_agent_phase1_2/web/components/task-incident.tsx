type Incident = { stage: string; playbook_id: string | null };

const nextSteps: Record<string, [string, string]> = {
  "original-job-observation": [
    "调度器核对原任务的提交回执。在确认前会保留原预留。",
    "The scheduler checks the original submission receipt and holds its reservation until confirmed."
  ],
  "bounded-query-observation": [
    "调度器按查询时限核对原任务的状态。可在最近活动中查看后续回执。",
    "The scheduler checks the original task within the query deadline. Follow-up receipts appear in recent activity."
  ],
  "verify-cpu-amendment": [
    "请查看后处理证据。系统会按当前科研维护权限核验补充结果。",
    "Review the postprocessing evidence. Supplemental results require validation under the applicable scientific maintenance policy."
  ],
  "staging-reobserve": [
    "输入传输检查遇到临时问题。系统在已有等待次数内核对原传输回执。",
    "The input transfer check encountered a temporary issue. The system checks the original transfer receipt within its retry limit."
  ]
};

export function TaskIncident({ incident, zh }: { incident?: Incident | null; zh: boolean }) {
  if (!incident) return null;
  const text = incident.playbook_id && nextSteps[incident.playbook_id];
  return <p className="muted">
    {zh ? "最近异常记录 · " : "Last incident · "}
    {text ? text[zh ? 0 : 1] : zh ? "请查看该任务的证据与最近活动。" : "Review this task’s evidence and recent activity."}
  </p>;
}
