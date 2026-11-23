import type {Research} from './platform-api';

export function taskUrl(research: string, run = '') {
  const params = new URLSearchParams();
  if (research) params.set('research', research);
  if (run) params.set('run', run);
  return '/tasks/' + (params.size ? '?' + params.toString() : '');
}

export function importUrl(research: string) {
  return '/candidates/?' + new URLSearchParams({research, candidateView:'import'}) + '#screening-import';
}

export function studyName(study: Research, all: Research[]) {
  const display = study.display_name || study.name;
  const duplicates = all.filter(r => (r.display_name || r.name) === display);
  if (duplicates.length < 2) return display;
  const created = (study.created_at || '').slice(0, 16).replace('T', ' ');
  return [display, study.target_accession, created, study.id.slice(0, 8)].filter(Boolean).join(' · ');
}

export function currentStudy() {
  try { return localStorage.getItem('assign.current-study') || ''; } catch { return ''; }
}

export function rememberStudy(id: string) {
  try { if (id) localStorage.setItem('assign.current-study', id); } catch { /* URL remains authoritative. */ }
}

export function scientificHref(path: string, search: string, fromTaskCenter = false) {
  if(!search)return path;
  const source = new URLSearchParams(search);
  const research = source.get('research') || '';
  if (path === '/tasks/') return taskUrl(research);
  const target = fromTaskCenter ? new URLSearchParams() : new URLSearchParams(source);
  if (research) target.set('research', research);
  if (path !== '/candidates/') {
    target.delete('candidateView');
    target.delete('screening');
    target.delete('selectionStage');
  }
  target.delete('before');
  return path + (target.size ? '?' + target.toString() : '');
}

