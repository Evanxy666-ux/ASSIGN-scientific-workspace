import test from 'node:test';
import assert from 'node:assert/strict';
import {createRequire} from 'node:module';
const {configSchema}=createRequire(import.meta.url)('next/dist/server/config-schema');

let generation = 0;
async function config(port) {
  const old=process.env.ASSIGN_LOOPBACK_API_PORT;
  try {
    if (port===undefined) delete process.env.ASSIGN_LOOPBACK_API_PORT;
    else process.env.ASSIGN_LOOPBACK_API_PORT=port;
    const url=new URL('../next.config.mjs',import.meta.url);
    url.searchParams.set('test',String(++generation));
    return (await import(url.href)).default;
  } finally {
    if (old===undefined) delete process.env.ASSIGN_LOOPBACK_API_PORT;
    else process.env.ASSIGN_LOOPBACK_API_PORT=old;
  }
}
test('local science proxy has a bounded two-minute response window',async()=>{
  const c=await config();
  assert.equal(c.experimental.proxyTimeout,120_000);
  assert.equal(configSchema.safeParse(c).success,true);
  assert.equal((await c.rewrites())[0].destination,'http://127.0.0.1:20771/api/v1/:path*');
});
test('candidate uses its own API and retains local content protections',async()=>{
  const c=await config('46771');
  assert.equal((await c.rewrites())[0].destination,'http://127.0.0.1:46771/api/v1/:path*');
  const headers=(await c.headers())[0].headers;
  assert.ok(headers.some(h=>h.key==='X-Frame-Options' && h.value==='DENY'));
});
test('invalid or reserved loopback ports fail closed',async()=>{
  for (const port of ['0','65536','18881','46771/path','user@host:80']) await assert.rejects(config(port));
});
