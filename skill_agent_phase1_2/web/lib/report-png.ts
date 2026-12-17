import { crc } from 'molstar/lib/mol-util/zip/checksum.js';

// Capture.png_base64 leaves 8 KiB of the 4 MiB request for frame metadata.
export const reportPngByteLimit = ((4 * 1024 * 1024 - 8192) / 4) * 3;

export async function compactReportPng(source: ArrayBuffer): Promise<ArrayBuffer> {
  if (source.byteLength <= reportPngByteLimit) return source;
  const bytes = new Uint8Array(source);
  const data = new DataView(source);
  const idat = 0x49444154;
  const segments: BlobPart[] = [];
  let first = -1, last = -1;
  if (data.getUint32(0) !== 0x89504e47 || data.getUint32(4) !== 0x0d0a1a0a ||
      data.getUint32(12) !== 0x49484452 || data.getUint32(16) !== 3200 || data.getUint32(20) !== 2500) {
    throw new Error('INVALID_FRAME_PNG');
  }
  for (let offset = 8; offset < bytes.length;) {
    if (offset + 12 > bytes.length) throw new Error('INVALID_FRAME_PNG');
    const length = data.getUint32(offset);
    const end = offset + length + 12;
    if (end > bytes.length || (crc(bytes, offset + 4, length + 4) >>> 0) !== data.getUint32(end - 4)) {
      throw new Error('INVALID_FRAME_PNG');
    }
    if (data.getUint32(offset + 4) === idat) {
      if (first < 0) first = offset;
      else if (last !== offset) throw new Error('NONCONTIGUOUS_FRAME_PNG');
      segments.push(bytes.subarray(offset + 8, end - 4));
      last = end;
    }
    offset = end;
  }
  if (first < 0) throw new Error('MISSING_FRAME_PNG_DATA');

  // Recompress the original filtered scanlines. No rasterization, filtering, or color conversion.
  const stream = new Blob(segments).stream()
    .pipeThrough(new DecompressionStream('deflate'))
    .pipeThrough(new CompressionStream('deflate'));
  const payload = new Uint8Array(await new Response(stream).arrayBuffer());
  const chunk = new Uint8Array(payload.length + 12);
  const header = new DataView(chunk.buffer);
  header.setUint32(0, payload.length);
  header.setUint32(4, idat);
  chunk.set(payload, 8);
  header.setUint32(chunk.length - 4, crc(chunk, 4, payload.length + 4) >>> 0);
  if (chunk.length >= last - first) return source;
  return new Blob([bytes.subarray(0, first), chunk, bytes.subarray(last)]).arrayBuffer();
}
