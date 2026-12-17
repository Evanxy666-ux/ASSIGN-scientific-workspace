const { test } = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const { Module } = require('node:module');
const zlib = require('node:zlib');
const ts = require('typescript');
const { crc } = require('molstar/lib/mol-util/zip/checksum.js');
const file = path.resolve(__dirname, '../lib/report-png.ts');
const compiled = new Module(file, module);
compiled.filename = file;
compiled.paths = module.paths;
compiled._compile(ts.transpileModule(fs.readFileSync(file, 'utf8'), {
  compilerOptions: {module: ts.ModuleKind.CommonJS, target: ts.ScriptTarget.ES2020},
}).outputText, file);
const { compactReportPng, reportPngByteLimit } = compiled.exports;
function chunk(name, body) {
  const out = Buffer.alloc(body.length + 12);
  out.writeUInt32BE(body.length); out.write(name, 4, 'ascii'); body.copy(out, 8);
  out.writeUInt32BE(crc(out, 4, body.length + 4) >>> 0, out.length - 4);
  return out;
}
function segments(buffer) {
  const parts = [];
  for (let i = 8; i < buffer.length;) {
    const n = buffer.readUInt32BE(i), name = buffer.toString('ascii', i+4, i+8);
    const part = buffer.subarray(i, i+n+12);
    assert.equal(crc(part,4,n+4) >>> 0, part.readUInt32BE(n+8));
    parts.push([name,part]); i+=n+12;
  }
  return parts;
}
const copyBuffer = b => Uint8Array.from(b).buffer;
test('small captures retain their original bytes and hash', async () => {
  const small = copyBuffer(Buffer.from('unchanged')); assert.equal(await compactReportPng(small), small);
});
test('large multi-IDAT capture preserves every scanline and all other PNG chunks', async () => {
  const header = Buffer.alloc(13); header.writeUInt32BE(3200); header.writeUInt32BE(2500,4); header[8]=8; header[9]=0;
  const scanlines=Buffer.alloc(3201*2500), packed=zlib.deflateSync(scanlines,{level:0});
  const source=Buffer.concat([Buffer.from('89504e470d0a1a0a','hex'),chunk('IHDR',header),
    chunk('tEXt',Buffer.from('source\0fixture')),chunk('IDAT',packed.subarray(0,4096)),
    chunk('IDAT',packed.subarray(4096)),chunk('IEND',Buffer.alloc(0))]);
  const result=Buffer.from(await compactReportPng(copyBuffer(source))); assert.ok(result.length<=reportPngByteLimit);
  const parts=segments(result); assert.deepEqual(parts.filter(p=>p[0]!=='IDAT'), segments(source).filter(p=>p[0]!=='IDAT'));
  assert.deepEqual(zlib.inflateSync(parts.find(p=>p[0]==='IDAT')[1].subarray(8,-4)),scanlines);
  const damaged=Buffer.from(source); damaged[damaged.length-1]^=1;
  await assert.rejects(compactReportPng(copyBuffer(damaged)),/INVALID_FRAME_PNG/);
});
