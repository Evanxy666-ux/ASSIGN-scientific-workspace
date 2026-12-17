export type EvidenceAgent = 'project' | 'contact' | 'research' | 'assistant';

export type EvidenceSource = { href: string; label: string; kind?: string; id?: string; sha256?: string; threshold?: number };
export type EvidenceContext = { studyId: string; runId: string; agentKind: EvidenceAgent; datasetVersion: string; view?: string };
export type ComparisonLocation = EvidenceContext & { ref: string; threshold: number };

export const uuid = /^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$/;
export const digest = /^[0-9a-f]{64}$/;
const thresholds = [3.5, 4, 4.5, 5];
function validVersion(c: EvidenceContext) { return digest.test(c.datasetVersion) || (c.agentKind==='assistant' && c.view==='live' && c.datasetVersion==='live'); }
const sourcePatterns = {
  assistant: /^sources\/\d{1,4}\/\d{1,4}$/,
  project: /^sources\/\d{1,4}\/\d{1,4}$/,
  contact: /^sources\/[\w.-]{1,96}$/,
  research: /^(?:reviewed\/)?(?:sources|evidence)\/[\w.-]{1,120}$/
};

export function sourcePath(context: EvidenceContext, ref: string): string | null {
  if (!uuid.test(context.studyId) || !uuid.test(context.runId) || !Object.prototype.hasOwnProperty.call(sourcePatterns, context.agentKind) ||
      !sourcePatterns[context.agentKind].test(ref)) return null;
  const api = '/api/v1/researches/' + context.studyId + '/cpu/';
  if (context.agentKind === 'assistant') return api+'assistant/runs/'+context.runId+'/'+ref;
  if (context.agentKind === 'research') {
    const reviewed = ref.startsWith('reviewed/');
    return api + 'research-agent/' + (reviewed ? 'reviewed/' : '') + 'runs/' + context.runId + '/' + ref.replace(/^reviewed\//, '');
  }
  return api + (context.agentKind === 'project' ? 'project-agent' : 'contact-agent') + '/runs/' + context.runId + '/' + ref;
}

export function sourceRef(context: EvidenceContext, href: string): string | null {
  if (!href.startsWith('/api/v1/') || /[%?#\\]/.test(href)) return null;
  const parts = href.split('/runs/' + context.runId + '/');
  if (parts.length !== 2) return null;
  const ref = (parts[0].endsWith('/reviewed') ? 'reviewed/' : '') + parts[1];
  return sourcePath(context, ref) === href ? ref : null;
}

export function distanceThreshold(source: EvidenceSource): number | null {
  if (/PLIP/i.test(source.label)) return null;
  const pairKind=['pair','contacts','comparison','distance','pair_evidence','contact_pair','HEAVY_ATOM_DISTANCE'].includes(source.kind??'');
  if (source.kind && !pairKind) return null;
  if (pairKind && source.threshold!==undefined) return thresholds.includes(source.threshold)?source.threshold:null;
  if (!/(重原子距离|距离比较|配对原件|接触比较|heavy.atom distance|distance comparison|contact comparison)/i.test(source.label)) return null;
  const match = source.label.match(/(?:^|[^\d.])(\d+(?:\.\d+)?)\s*(?:Å|ångström)/i);
  const threshold = source.threshold ?? (match ? Number(match[1]) : NaN);
  return thresholds.includes(threshold) ? threshold : null;
}

export function comparisonLink(context: EvidenceContext, source: EvidenceSource): string | null {
  const ref = sourceRef(context, source.href);
  const threshold = distanceThreshold(source);
  const view=context.view || (context.agentKind==='project' ? 'original-project' : '');
  if (!ref || threshold === null || !validVersion(context) || !view) return null;
  return '/interactions?' + new URLSearchParams({ study: context.studyId, structureTab:'comparison', threshold: String(threshold),
    fromAgentRun: context.runId, agentKind: context.agentKind, evidenceRef:ref, evidenceView:view, datasetVersion:context.datasetVersion });
}

export function parseComparison(params: URLSearchParams): ComparisonLocation | null {
  const keys = ['study','fromAgentRun','agentKind','threshold','evidenceRef','datasetVersion','evidenceView'];
  if (keys.some(key => params.getAll(key).length !== 1)) return null;
  const agentKind = params.get('agentKind') as EvidenceAgent;
  const loc = {studyId:params.get('study')!,runId:params.get('fromAgentRun')!,agentKind,ref:params.get('evidenceRef')!,
    datasetVersion:params.get('datasetVersion')!,view:params.get('evidenceView')!,threshold:Number(params.get('threshold'))};
  return sourcePath(loc,loc.ref) && validVersion(loc) && thresholds.includes(loc.threshold) &&
    /^[\w-]{1,32}$/.test(loc.view) ? loc : null;
}

export function returnToAgent(context: EvidenceContext): string {
  const p=new URLSearchParams({study:context.studyId});
  if(context.agentKind==='assistant') { p.set('assistantRun',context.runId); return '/research-agent?'+p; }
  if(context.agentKind==='project') p.set('projectRun',context.runId);
  else { p.set('agentRun',context.runId); if(context.agentKind==='contact' && context.view) p.set('agentCase',context.view); }
  p.set('mode',{project:'progress',research:'evidence',contact:'contact'}[context.agentKind]);
  return '/research-agent?'+p;
}
