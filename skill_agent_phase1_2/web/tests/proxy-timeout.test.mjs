import test from 'node:test';
import assert from 'node:assert/strict';
import fs from 'node:fs';
import vm from 'node:vm';
import ts from 'typescript';
import {createRequire} from 'node:module';
const require=createRequire(import.meta.url);
const {configSchema}=require('next/dist/server/config-schema');
function config(mode,port){
 const module={exports:{}};
 const code=ts.transpileModule(fs.readFileSync(new URL('../next.config.ts',import.meta.url),'utf8'),{compilerOptions:{module:ts.ModuleKind.CommonJS,target:ts.ScriptTarget.ES2020}}).outputText;
 vm.runInNewContext(code,{exports:module.exports,require,process:{env:{ASSIGN_WEB_MODE:mode,ASSIGN_LOOPBACK_API_PORT:port},cwd:()=>'/synthetic/web'}});
 return module.exports.default;
}
test('platform proxy uses a finite two-minute response window accepted by installed Next schema',async()=>{
 const c=config('platform');
 assert.equal(c.experimental?.proxyTimeout,120000);
 assert.equal(configSchema.safeParse(c).success,true);
 const rewrites=await c.rewrites();
 assert.ok(rewrites.beforeFiles.some(r=>r.destination==='http://127.0.0.1:18771/api/v1/:path*'));
});
test('historical static preview keeps its prior output and proxy defaults',()=>{
 const c=config('preview');assert.equal(c.output,'export');assert.equal(c.experimental?.proxyTimeout,undefined);
 assert.equal(configSchema.safeParse(c).success,true);
});
test('independent instances can select only a numeric loopback API port',async()=>{
 const rewrites=await config('platform','18881').rewrites();
 assert.ok(rewrites.beforeFiles.some(r=>r.destination==='http://127.0.0.1:18881/api/v1/:path*'));
 for(const bad of ['0','65536','18881/route','user@host:80'])assert.throws(()=>config('platform',bad));
});
