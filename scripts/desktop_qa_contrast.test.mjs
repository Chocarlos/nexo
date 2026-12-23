import assert from "node:assert/strict";
import test from "node:test";
import { classifyPixelRatio, composite, contrastRatio, decide, relativeLuminance, requiredRatio, sampleRatio } from "./desktop_qa_contrast.mjs";

const black = [0, 0, 0, 1];
const white = [255, 255, 255, 1];

test("WCAG reference ratios", () => {
  assert.equal(Math.round(contrastRatio(black, white) * 100) / 100, 21);
  assert.equal(contrastRatio(white, white), 1);
  // #767676 on white is the documented 4.54:1 AA boundary for normal text.
  assert.equal(Math.round(contrastRatio([118, 118, 118], white) * 100) / 100, 4.54);
  assert.equal(relativeLuminance(white), 1);
  assert.equal(relativeLuminance(black), 0);
});

test("large text uses the 3:1 threshold and bold needs 18.66px", () => {
  assert.equal(requiredRatio(16, 400), 4.5);
  assert.equal(requiredRatio(24, 400), 3);
  assert.equal(requiredRatio(18.66, 700), 3);
  assert.equal(requiredRatio(18, 700), 4.5);
});

test("translucent layers composite over the layers below them", () => {
  const [r, g, b, a] = composite([0, 0, 0, 0.5], white);
  assert.deepEqual([Math.round(r), Math.round(g), Math.round(b), a], [128, 128, 128, 1]);
  assert.deepEqual(composite([0, 0, 0, 0], white), white);
  // A transparent stack falls back to the white canvas.
  assert.equal(Math.round(sampleRatio(black, 1, [{ bg: [0, 0, 0, 0] }]) * 10) / 10, 21);
});

test("decide passes, fails and refuses to guess", () => {
  const base = { foreground: black, fontSize: 14, fontWeight: "400", opacity: 1 };
  const solid = (bg) => ({ covered: false, layers: [{ bg, image: false }] });
  assert.equal(decide({ ...base, samples: [solid(white)] }).status, "pass");
  assert.equal(decide({ ...base, foreground: [150, 150, 150, 1], samples: [solid(white)] }).status, "fail");
  assert.equal(decide({ ...base, samples: [{ covered: true, layers: [] }] }).status, "unresolved");
  assert.equal(decide({ ...base, samples: [{ covered: false, layers: [{ bg: white, image: true }] }] }).status, "unresolved");
  assert.equal(decide({ missing: true }).status, "unresolved");
  // One bad sample is enough to fail the element even when the others pass.
  assert.equal(decide({ ...base, samples: [solid(white), solid([30, 30, 30, 1])] }).status, "fail");
});

test("element opacity lowers the effective contrast", () => {
  const faded = decide({ foreground: black, fontSize: 14, fontWeight: "400", opacity: 0.4, samples: [{ covered: false, layers: [{ bg: white, image: false }] }] });
  assert.equal(faded.status, "fail");
});

test("pixel estimate keeps near-threshold ratios visible instead of failing them", () => {
  assert.equal(classifyPixelRatio(4.6, 4.5), "pass");
  assert.equal(classifyPixelRatio(4.2, 4.5), "borderline");
  assert.equal(classifyPixelRatio(3.5, 4.5), "fail");
  assert.equal(classifyPixelRatio(2.7, 3), "borderline");
});

// --- Node-side pixel measurement (the packaged app's CSP blocks fetch() of data: URLs inside the page) ---
import zlib from "node:zlib";
import { analyzePixels, decodePng } from "./desktop_qa_contrast.mjs";

const SIGNATURE = Buffer.from([0x89, 0x50, 0x4e, 0x47, 0x0d, 0x0a, 0x1a, 0x0a]);
function chunk(type, body) {
  const length = Buffer.alloc(4);
  length.writeUInt32BE(body.length);
  const kind = Buffer.from(type, "ascii");
  const crc = Buffer.alloc(4);
  crc.writeUInt32BE(zlib.crc32(Buffer.concat([kind, body])) >>> 0);
  return Buffer.concat([length, kind, body, crc]);
}
function encodePng(width, height, rgba, filter) {
  const stride = width * 4;
  const rows = [];
  for (let y = 0; y < height; y += 1) {
    const line = rgba.subarray(y * stride, (y + 1) * stride);
    const previous = y ? rgba.subarray((y - 1) * stride, y * stride) : Buffer.alloc(stride);
    const out = Buffer.alloc(stride);
    for (let x = 0; x < stride; x += 1) {
      const left = x >= 4 ? line[x - 4] : 0;
      const up = previous[x];
      const upLeft = x >= 4 ? previous[x - 4] : 0;
      let predictor = 0;
      if (filter === 1) predictor = left;
      else if (filter === 2) predictor = up;
      else if (filter === 3) predictor = (left + up) >> 1;
      else if (filter === 4) {
        const estimate = left + up - upLeft;
        const [a, b, c] = [Math.abs(estimate - left), Math.abs(estimate - up), Math.abs(estimate - upLeft)];
        predictor = a <= b && a <= c ? left : b <= c ? up : upLeft;
      }
      out[x] = (line[x] - predictor) & 255;
    }
    rows.push(Buffer.concat([Buffer.from([filter]), out]));
  }
  const header = Buffer.alloc(13);
  header.writeUInt32BE(width, 0);
  header.writeUInt32BE(height, 4);
  header[8] = 8;
  header[9] = 6;
  return Buffer.concat([SIGNATURE, chunk("IHDR", header), chunk("IDAT", zlib.deflateSync(Buffer.concat(rows))), chunk("IEND", Buffer.alloc(0))]);
}
function pattern(width, height) {
  const data = Buffer.alloc(width * height * 4);
  for (let index = 0; index < data.length; index += 1) data[index] = (index * 37 + (index >> 3) * 11) & 255;
  return data;
}

test("decodePng restores every PNG scanline filter", () => {
  const original = pattern(13, 7);
  for (const filter of [0, 1, 2, 3, 4]) {
    const decoded = decodePng(encodePng(13, 7, original, filter));
    assert.equal(decoded.width, 13);
    assert.equal(decoded.height, 7);
    assert.ok(decoded.data.equals(original), `filter ${filter}`);
  }
});

test("decodePng rejects what it cannot decode instead of guessing", () => {
  assert.throws(() => decodePng(Buffer.from("no es un png")), /not a PNG/u);
  const palette = encodePng(2, 2, Buffer.alloc(16), 0);
  palette[25] = 3; // IHDR colour type 3 (palette)
  assert.throws(() => decodePng(palette), /unsupported PNG/u);
});

test("analyzePixels measures the strongest ink against the dominant background", () => {
  const width = 12;
  const height = 6;
  const data = Buffer.alloc(width * height * 4, 255); // white page
  for (const x of [3, 4, 5, 6]) {
    const target = (2 * width + x) * 4;
    data[target] = data[target + 1] = data[target + 2] = 0; // black text pixels
  }
  const result = analyzePixels({ data });
  assert.equal(Math.round(result.ratio), 21);
  assert.equal(result.ink, 4);
  assert.deepEqual(result.background, [255, 255, 255]);
  assert.equal(analyzePixels({ data: Buffer.alloc(width * height * 4, 255) }).ink, 0);
});
