import assert from 'node:assert/strict';
import test from 'node:test';
import {readFile} from 'node:fs/promises';
import {createRequire} from 'node:module';

const ts=createRequire(import.meta.url)('typescript');
const source=await readFile(new URL('../lib/native-fullscreen.ts',import.meta.url),'utf8');
const {outputText}=ts.transpileModule(source,{compilerOptions:{module:ts.ModuleKind.ESNext,target:ts.ScriptTarget.ES2020}});
const {enterNativeFullscreen}=await import('data:text/javascript;base64,'+Buffer.from(outputText).toString('base64'));

test('a resolved request selects native mode only when the same element enters fullscreen',async()=>{
  const doc={fullscreenEnabled:true,fullscreenElement:null};
  const target={requestFullscreen:async()=>{}};
  assert.equal(await enterNativeFullscreen(target,doc),false);
  target.requestFullscreen=async()=>{doc.fullscreenElement=target;};
  assert.equal(await enterNativeFullscreen(target,doc),true);
});

test('disabled, rejected and stalled requests leave the viewport fallback available',async()=>{
  const doc={fullscreenEnabled:false,fullscreenElement:null};
  let calls=0;
  const target={requestFullscreen:async()=>{calls++;throw Error('unavailable');}};
  assert.equal(await enterNativeFullscreen(target,doc),false);
  assert.equal(calls,0);
  doc.fullscreenEnabled=true;
  assert.equal(await enterNativeFullscreen(target,doc),false);
  assert.equal(calls,1);
  target.requestFullscreen=()=>new Promise(()=>{});
  assert.equal(await enterNativeFullscreen(target,doc,5),false);
});
