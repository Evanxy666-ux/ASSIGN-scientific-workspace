export type CloudJob = {
  id: string; status: string; seed: number; job_kind: string; molecule_id?: string;
  imported_prediction_run_id?: string; error_code?: string; analysis_job_id?: string;
  analysis_status?: string; package_sha256?: string; remote_pid?: number; gpu_index?: number; retry_from_gpu?: number;
};

type ProgressPlan = {
  status: string; msa_mode: string; frozen_msa_sha256: string | null; jobs?: CloudJob[];
  seeds_json: number[]; molecule_ids_json: string[];
};
const terminal = new Set(['COMPLETED','FAILED','CANCELLED','PARTIAL']);
export const activePlans = new Set(['APPROVED','MSA_FREEZING','RUNNING']);

function jobStage(job: CloudJob) {
  if (job.status === 'QUEUED') return 0;
  if (['UPLOADING','SUBMITTING_IN_FLIGHT'].includes(job.status)) return 1;
  if (job.job_kind === 'MSA_FREEZE') return 2;
  if (['COLLECTING'].includes(job.status)) return 4;
  if (['COMMITTING','ANALYZING','COMPLETED'].includes(job.status)) return 5;
  if (terminal.has(job.status) || job.status === 'RECONCILE') {
    if (job.imported_prediction_run_id) return 5;
    if (job.error_code === 'M3_INPUT_PACKAGE_COMPILE_FAILED' || !job.package_sha256 && !job.remote_pid) return 0;
    return job.remote_pid ? 3 : 1;
  }
  return 3;
}

export function cloudProgress(plan: ProgressPlan) {
  const jobs = plan.jobs ?? [];
  const predictions = jobs.filter(job => job.job_kind === 'PREDICTION');
  const count = predictions.filter(job => job.status === 'COMPLETED').length;
  const total = plan.seeds_json.length * plan.molecule_ids_json.length;
  const complete = plan.status === 'COMPLETED' && total > 0 && count === total
    && predictions.every(job => job.imported_prediction_run_id && job.analysis_status === 'COMPLETED');
  const analysisPending = predictions.some(job => job.status === 'COMPLETED' && job.analysis_status === 'PENDING');
  const settled = !!plan.jobs && terminal.has(plan.status) && jobs.every(job => terminal.has(job.status)) && !analysisPending;
  const retryable = jobs.some(job => ['FAILED','RECONCILE'].includes(job.status));
  const problem = jobs.find(job => ['FAILED','RECONCILE'].includes(job.status));
  const current = problem ?? jobs.find(job => !terminal.has(job.status) && job.status !== 'QUEUED')
    ?? jobs.find(job => job.status === 'QUEUED') ?? jobs.find(job => job.status === 'CANCELLED');
  const index = current ? jobStage(current) : plan.status === 'COMPLETED' ? 5 : 0;
  const analysisFailed = plan.status === 'COMPLETED' && !complete && settled;
  const failed = !!problem || ['FAILED','PARTIAL'].includes(plan.status) || analysisFailed;
  const cancelled = !failed && (plan.status === 'CANCELLED' || current?.status === 'CANCELLED');
  const msaReady = !!plan.frozen_msa_sha256 || plan.msa_mode === 'SINGLE_SEQUENCE';
  const steps = Array.from({length:6}, (_, step) => {
    if (complete || step < index || (step === 2 && msaReady)) return 'done';
    if (step !== index) return 'waiting';
    if (failed) return 'failed';
    if (cancelled) return 'cancelled';
    return plan.status === 'PROPOSED' ? 'waiting' : 'active';
  });
  return {steps, percent:Math.floor(steps.filter(step => step === 'done').length * 100 / 6),
    count, total, complete, settled, retryable, analysisFailed};
}

export function duration(seconds: number, hours=false) {
  const s = Math.max(0, Math.floor(seconds));
  const pad = (n:number) => String(n).padStart(2,'0');
  return (hours ? pad(Math.floor(s/3600))+':' : '') + pad(hours ? Math.floor(s/60)%60 : Math.floor(s/60))+':'+pad(s%60);
}
