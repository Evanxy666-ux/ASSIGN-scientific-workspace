// Fields consumed by the frozen preview. The scientific export retains its full original record.
export interface Candidate {
  id: string; selected: boolean; gate: string; tier: string; experimentalValidation: string;
  predictedAffinity: number | null; predictedAffinityRaw: string; bestJres: number;
  anchors: number; anchorTotal: number; reviewFlags: string[];
  identity: {
    status: string; smiles: string; inchikey: string; explicitTetrahedral: number;
    explicitDoubleBond: number; unspecified: number; coordinateQc: string;
  };
  seeds: Array<{
    seed: number; predictedAffinity: number | null; predictedAffinityRaw: string; geometryQc: string;
    remapQc: string; stereoQc: string; headQc: string; usable: string; tier: string; jobId: string;
    attempt: string; sourceType: string; motifQc: string; note: string;
  }>;
  contacts: Array<{
    reference: string; jres: number; jint: number; anchors: number; consensusCoverage: string;
    rawCoverage: string; rawGaps: unknown[]; residues: string[];
  }>;
  developability: Record<'MW'|'cLogP'|'TPSA'|'HBD'|'HBA'|'QED'|'SA_Score'|'Lipinski_violations', number | null>
    & {PAINS: string[]; Brenk: string[]; hERG: string; DILI: string};
}
export interface WorkflowNode {
  id: string; status: string; operation: string; sha256: string; dependencies: string[];
  startedUtc: string; endedUtc: string;
}
export interface Snapshot {
  schemaVersion: 'assign-ui-preview/1'; scope: 'FROZEN_READ_ONLY';
  runId: string; replayStartedUtc: string; replayEndedUtc: string; target: string;
  construct: string; protocol: string; policy: string; evidenceHash: string; sourceManifestHash: string;
  sourceFileCount: number; decisionsMatched: number; current4: string[]; newPredictions: number;
  records: Candidate[]; nodes: WorkflowNode[]; limitations: string[]; report: string;
  artifacts: Array<{name: string; url: string; sha256: string; bytes: number}>;
  events: Array<{sequence: number; node?: string; time_utc: string; event: string; event_hash: string}>;
}
