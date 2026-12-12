// Receives only server-generated comparison SVG. No URL, path or arbitrary file input.
'use strict';
const sharp = require('sharp');
const chunks=[];
let size=0;
process.stdin.on('data',chunk=>{
  size+=chunk.length;
  if(size>4*1024*1024) process.exit(2);
  chunks.push(chunk);
});
process.stdin.on('end',async()=>{
  try {
    sharp.concurrency(1);
    const png=await sharp(Buffer.concat(chunks),{density:220,limitInputPixels:32000000})
      .resize({width:3000,height:3000,fit:'inside'}).png().toBuffer();
    process.stdout.write(png);
  } catch { process.exitCode=1; }
});
