import {existsSync} from 'node:fs';
import {join} from 'node:path';
import type { NextConfig } from 'next';
const platformDist = process.env.ASSIGN_WEB_DIST || '.next-platform';
const platformMode = process.env.ASSIGN_WEB_MODE === 'platform';
const apiPort = process.env.ASSIGN_LOOPBACK_API_PORT || '19771';
const acceptanceProfile = process.env.NEXT_PUBLIC_ASSIGN_ACCEPTANCE_PROFILE || 'local-review';
if (!['research', 'local-review'].includes(acceptanceProfile)) throw new Error('INVALID_ACCEPTANCE_PROFILE');
if (!/^[1-9][0-9]{0,4}$/.test(apiPort) || Number(apiPort)>65535) throw new Error('INVALID_LOCAL_API_PORT');
if (!/^\.next-platform(?:-[A-Za-z0-9_-]+)?$/.test(platformDist)) throw new Error('INVALID_LOCAL_BUILD_DIRECTORY');
// Historical object routes exist only when this build can serve actual data.
const frozenRoutes=platformMode||existsSync(join(process.cwd(),'public','data','snapshot.json'));
const config: NextConfig = {
  pageExtensions: [...(frozenRoutes?['frozen.tsx']:[]),...(platformMode?['tsx','ts','jsx','js']:['tsx','jsx'])],
  env: {
    NEXT_PUBLIC_ASSIGN_MODE: platformMode ? 'platform' : 'preview',
    NEXT_PUBLIC_ASSIGN_ACCEPTANCE_PROFILE: acceptanceProfile,
  },
  skipTrailingSlashRedirect: platformMode,
  // The local reverse proxy must flush each SSE event, including small updates.
  // Registered chart rendering can exceed the default 30s proxy response window.
  // The API offloads rendering; keep this local response wait explicitly bounded.
  ...(platformMode ? { compress: false, experimental: { proxyTimeout: 120000 } } : {}),
  outputFileTracingRoot: process.cwd(),
  turbopack: { root: process.cwd() },
  ...(platformMode
    ? { distDir: platformDist }
    : { output: 'export' as const }),
  trailingSlash: true,
  poweredByHeader: false,
  images: { unoptimized: true },
  ...(platformMode ? { async rewrites() { return {beforeFiles:[{source:'/runs/:runId([0-9a-fA-F-]{36})/',destination:'/research/?run=:runId'},{ source: '/api/v1/:path*', destination: `http://127.0.0.1:${apiPort}/api/v1/:path*` }],afterFiles:[],fallback:[]}; } } : {}),
};
export default config;
