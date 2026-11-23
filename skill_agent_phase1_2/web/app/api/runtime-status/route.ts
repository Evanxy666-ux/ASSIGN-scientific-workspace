import { readFile } from 'node:fs/promises';
import { basename, dirname, resolve } from 'node:path';
import { decodeRuntimeHealth, unknownRuntimeHealth } from '@/lib/runtime-readiness';

export const runtime = 'nodejs';
export const dynamic = 'force-dynamic';
export const revalidate = 0;

// The production launcher always starts in PROJECT/skill_agent_phase1_2/web.
// Neither request input nor an environment path may select a different snapshot.
const webRoot = process.cwd();
const trustedWorkingDirectory = basename(webRoot) === 'web' && basename(dirname(webRoot)) === 'skill_agent_phase1_2';
const snapshotPath = resolve(webRoot, '..', '..', 'assign_runs', 'platform', 'runtime-health.json');
// The launcher pins this process to an immutable build directory. A release
// pointer describes a desired release, not necessarily the process serving HTTP.
const buildDirectory = process.env.ASSIGN_WEB_DIST;
const buildIdPath = buildDirectory && /^\.next-platform(?:-[A-Za-z0-9_-]+)?$/.test(buildDirectory)
  ? resolve(webRoot, buildDirectory, 'BUILD_ID') : null;
const headers = {'Cache-Control': 'no-store, max-age=0', 'Pragma': 'no-cache', 'X-Content-Type-Options': 'nosniff'};

function loopbackHost(host: string | null): boolean {
  if (!host) return false;
  const match = /^(localhost|127\.0\.0\.1|\[::1\])(?::([0-9]{1,5}))?$/i.exec(host);
  return !!match && (!match[2] || Number(match[2]) > 0 && Number(match[2]) <= 65535);
}

export async function GET(request: Request): Promise<Response> {
  if (!loopbackHost(request.headers.get('host')) || !loopbackHost(new URL(request.url).host)) {
    return Response.json({...unknownRuntimeHealth('LOOPBACK_REQUIRED'), productionBuild: null}, {status: 403, headers});
  }
  if (process.env.ASSIGN_WEB_MODE !== 'platform') {
    return Response.json({...unknownRuntimeHealth('PLATFORM_MODE_REQUIRED'), productionBuild: null}, {status: 404, headers});
  }
  if (!trustedWorkingDirectory) return Response.json({...unknownRuntimeHealth('INVALID_RUNTIME_ROOT'), productionBuild: null}, {headers});
  const [health, productionBuild] = await Promise.all([readHealth(), readProductionBuild()]);
  return Response.json({...health, productionBuild}, {headers});
}

async function readHealth() {
  try {
    const text = await readFile(snapshotPath, 'utf8');
    return text.length <= 65_536 ? decodeRuntimeHealth(JSON.parse(text)) : unknownRuntimeHealth('INVALID_SNAPSHOT');
  } catch {
    // A missing/rotating file, permission failure and invalid JSON all fail closed.
    return unknownRuntimeHealth('STATUS_UNAVAILABLE');
  }
}

async function readProductionBuild(): Promise<string | null> {
  if (!buildIdPath) return null;
  try {
    const text = await readFile(buildIdPath, 'utf8');
    const id = text.trim();
    return text.length <= 256 && /^[A-Za-z0-9_-]{1,128}$/.test(id) ? id : null;
  } catch {
    return null;
  }
}
