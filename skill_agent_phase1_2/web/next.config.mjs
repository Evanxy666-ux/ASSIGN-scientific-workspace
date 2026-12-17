import {dirname} from 'node:path';
import {fileURLToPath} from 'node:url';

const root = dirname(fileURLToPath(import.meta.url));
const apiPort = process.env.ASSIGN_LOOPBACK_API_PORT || '20771';
if (!/^\d{4,5}$/.test(apiPort) || Number(apiPort) < 1024 || Number(apiPort) > 65535 ||
    ['19770','19771','18770', '18771', '18881', '18882', '18883'].includes(apiPort)) {
  throw new Error('Choose an isolated local CPU API port.');
}
export default {
  poweredByHeader: false,
  outputFileTracingRoot: root,
  turbopack: {root},
  images: {unoptimized: true},
  experimental: {proxyClientMaxBodySize: '8mb', proxyTimeout: 120_000},
  async rewrites() {
    return [{source: '/api/v1/:path*', destination: `http://127.0.0.1:${apiPort}/api/v1/:path*`}];
  },
  async headers() {
    return [{source: '/:path*', headers: [
      {key:'X-Content-Type-Options',value:'nosniff'},
      {key:'Referrer-Policy',value:'no-referrer'},
      {key:'X-Frame-Options',value:'DENY'},
      {key:'Content-Security-Policy',value:"frame-ancestors 'none'; object-src 'none'; base-uri 'self'; form-action 'self'"}
    ]}];
  }
};
