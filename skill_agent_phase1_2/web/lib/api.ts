// These display types and formatters can be used by client components without loading a research dataset.
export type {Candidate, Snapshot, WorkflowNode} from './preview-types';
export function formatNumber(value: number | null, digits = 3): string {
  return value === null || !Number.isFinite(value) ? '未记录' : value.toLocaleString('en-US', { maximumSignificantDigits: digits });
}
export function gateLabel(gate: string): string {
  return ({ PASS: '通过', BOUNDARY_PASS: '边界通过', FAIL: '未通过' } as Record<string,string>)[gate] ?? gate;
}
export function nodeLabel(id: string): string {
  return ({identity:'身份核验','d2-replay':'D2 冻结回放',contacts:'接触共识',admet:'性质注释',evidence:'证据整合',report:'报告组装'} as Record<string,string>)[id] ?? id;
}
export function utcLabel(value: string): string { return value.replace('T',' ').slice(0,19) + ' UTC'; }
