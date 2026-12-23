// Resolves axe "incomplete" color-contrast results with a measured WCAG 2.x ratio.
// axe reports "incomplete" when it cannot decide the background (an element partially overlaps the text, a
// gradient, ...). This module samples the real rendered stack under the text, composites the layers with the
// foreground and applies the WCAG AA threshold. It never turns an unknown into a pass: samples that are covered
// by another painted element or sit over an image/gradient stay "unresolved" and are reported as such.

import zlib from "node:zlib";

const WHITE = [255, 255, 255, 1];

export function composite(top, bottom) {
  const alpha = top[3] + bottom[3] * (1 - top[3]);
  if (alpha === 0) return [0, 0, 0, 0];
  const channel = (index) => (top[index] * top[3] + bottom[index] * bottom[3] * (1 - top[3])) / alpha;
  return [channel(0), channel(1), channel(2), alpha];
}

export function relativeLuminance([red, green, blue]) {
  const linear = (value) => {
    const unit = value / 255;
    return unit <= 0.04045 ? unit / 12.92 : ((unit + 0.055) / 1.055) ** 2.4;
  };
  return 0.2126 * linear(red) + 0.7152 * linear(green) + 0.0722 * linear(blue);
}

export function contrastRatio(foreground, background) {
  const a = relativeLuminance(foreground);
  const b = relativeLuminance(background);
  return (Math.max(a, b) + 0.05) / (Math.min(a, b) + 0.05);
}

// WCAG: large text is >= 24px, or >= 18.66px (14pt) when bold.
export function requiredRatio(fontSizePx, fontWeight) {
  const bold = Number(fontWeight) >= 700;
  return fontSizePx >= 24 || (bold && fontSizePx >= 18.66) ? 3 : 4.5;
}

// One sample = the layers below the text from the text element down to the root (bottom last).
export function sampleRatio(foreground, opacity, layers) {
  let background = WHITE;
  for (let index = layers.length - 1; index >= 0; index -= 1) background = composite(layers[index].bg, background);
  const visible = [foreground[0], foreground[1], foreground[2], foreground[3] * opacity];
  return contrastRatio(composite(visible, background).slice(0, 3), background.slice(0, 3));
}

export function decide(measure) {
  if (measure.missing) return { status: "unresolved", reason: "element not found" };
  if (measure.hidden) return { status: "unresolved", reason: "element has no rendered box" };
  const required = requiredRatio(measure.fontSize, measure.fontWeight);
  const usable = measure.samples.filter((sample) => !sample.covered && !sample.layers.some((layer) => layer.image));
  if (!usable.length) {
    const covered = measure.samples.every((sample) => sample.covered);
    const coveredBy = [...new Set(measure.samples.map((sample) => sample.coveredBy).filter(Boolean))].slice(0, 3);
    return { status: "unresolved", required, reason: covered ? "covered by another painted element" : "background image or gradient", coveredBy };
  }
  const ratios = usable.map((sample) => sampleRatio(measure.foreground, measure.opacity, sample.layers));
  const ratio = Math.min(...ratios);
  return { status: ratio >= required ? "pass" : "fail", ratio: Math.round(ratio * 100) / 100, required, samples: usable.length, sampled: measure.samples.length };
}

// Runs in the page. Colours are normalised through a canvas so any CSS colour syntax (oklch, color-mix, ...) works.
function collectInPage(selector) {
  const probe = document.createElement("canvas").getContext("2d", { willReadFrequently: true });
  const rgba = (css) => {
    probe.clearRect(0, 0, 1, 1);
    probe.fillStyle = "#000";
    probe.fillStyle = css;
    probe.fillRect(0, 0, 1, 1);
    const data = probe.getImageData(0, 0, 1, 1).data;
    return [data[0], data[1], data[2], data[3] / 255];
  };
  const element = document.querySelector(selector);
  if (!element) return { missing: true };
  const rect = element.getBoundingClientRect();
  if (rect.width < 1 || rect.height < 1) return { hidden: true };
  const style = getComputedStyle(element);
  let opacity = 1;
  for (let node = element; node; node = node.parentElement) opacity *= Number(getComputedStyle(node).opacity);
  // SVG paints with fill: text colour comes from fill, and shapes under the text are backgrounds through fill.
  const isSvg = (node) => node instanceof SVGElement;
  const isSvgText = (node) => isSvg(node) && /^(text|tspan|textPath)$/u.test(node.tagName);
  const backgroundOf = (node, computed) => {
    if (!isSvg(node)) return rgba(computed.backgroundColor);
    if (isSvgText(node) || node instanceof SVGSVGElement || !computed.fill || computed.fill === "none") return [0, 0, 0, 0];
    const fill = rgba(computed.fill);
    return [fill[0], fill[1], fill[2], fill[3] * Number(computed.fillOpacity)];
  };
  const painted = (node) => {
    const computed = getComputedStyle(node);
    return backgroundOf(node, computed)[3] > 0 || computed.backgroundImage !== "none" || /^(img|canvas|video)$/iu.test(node.tagName);
  };
  const points = [[0.5, 0.5], [0.15, 0.5], [0.85, 0.5], [0.5, 0.2], [0.5, 0.8]];
  const samples = points.map(([fx, fy]) => {
    const x = rect.left + rect.width * fx;
    const y = rect.top + rect.height * fy;
    const stack = document.elementsFromPoint(x, y);
    const own = stack.findIndex((node) => node === element || element.contains(node));
    if (own < 0) return { covered: true, layers: [] };
    const cover = stack.slice(0, own).find(painted);
    const covered = !!cover;
    const coveredBy = cover ? `${cover.tagName.toLowerCase()}${typeof cover.className === "string" && cover.className.trim() ? `.${cover.className.trim().split(/\s+/u).slice(0, 2).join(".")}` : ""}` : "";
    const layers = stack.slice(own).map((node) => {
      const computed = getComputedStyle(node);
      return { bg: backgroundOf(node, computed), image: computed.backgroundImage !== "none" };
    });
    return { covered, coveredBy, layers };
  });
  const foreground = rgba(isSvg(element) ? style.fill : style.color);
  return { foreground, fontSize: parseFloat(style.fontSize), fontWeight: style.fontWeight, opacity, samples };
}

// WCAG pixel estimate: the strongest ink pixel against the dominant colour. Anti-aliasing can hide the true stroke
// colour, so a ratio just under the threshold is "borderline" (kept visible in the report) instead of a failure.
export function classifyPixelRatio(ratio, required) {
  if (ratio >= required) return "pass";
  return ratio >= required * 0.88 ? "borderline" : "fail";
}

// Minimal PNG decoder for Playwright screenshots (8-bit RGB/RGBA, non-interlaced). Decoding happens in Node because
// the packaged app's CSP blocks fetch() of data: URLs inside the page.
export function decodePng(buffer) {
  const signature = Buffer.from([0x89, 0x50, 0x4e, 0x47, 0x0d, 0x0a, 0x1a, 0x0a]);
  if (buffer.length < 8 || !buffer.subarray(0, 8).equals(signature)) throw new Error("not a PNG");
  let offset = 8;
  let width = 0;
  let height = 0;
  let depth = 0;
  let type = 0;
  let interlace = 0;
  const idat = [];
  while (offset + 12 <= buffer.length) {
    const length = buffer.readUInt32BE(offset);
    const kind = buffer.toString("ascii", offset + 4, offset + 8);
    const body = buffer.subarray(offset + 8, offset + 8 + length);
    if (kind === "IHDR") {
      width = body.readUInt32BE(0);
      height = body.readUInt32BE(4);
      depth = body[8];
      type = body[9];
      interlace = body[12];
    } else if (kind === "IDAT") idat.push(body);
    else if (kind === "IEND") break;
    offset += 12 + length;
  }
  if (depth !== 8 || (type !== 2 && type !== 6) || interlace !== 0) {
    throw new Error(`unsupported PNG (depth ${depth}, colour type ${type}, interlace ${interlace})`);
  }
  const channels = type === 6 ? 4 : 3;
  const stride = width * channels;
  const raw = zlib.inflateSync(Buffer.concat(idat));
  const data = Buffer.alloc(width * height * 4);
  const previous = Buffer.alloc(stride);
  const current = Buffer.alloc(stride);
  for (let y = 0; y < height; y += 1) {
    const filter = raw[y * (stride + 1)];
    const line = raw.subarray(y * (stride + 1) + 1, (y + 1) * (stride + 1));
    for (let x = 0; x < stride; x += 1) {
      const left = x >= channels ? current[x - channels] : 0;
      const up = previous[x];
      const upLeft = x >= channels ? previous[x - channels] : 0;
      let value = line[x];
      if (filter === 1) value += left;
      else if (filter === 2) value += up;
      else if (filter === 3) value += (left + up) >> 1;
      else if (filter === 4) {
        const estimate = left + up - upLeft;
        const toLeft = Math.abs(estimate - left);
        const toUp = Math.abs(estimate - up);
        const toUpLeft = Math.abs(estimate - upLeft);
        value += toLeft <= toUp && toLeft <= toUpLeft ? left : toUp <= toUpLeft ? up : upLeft;
      } else if (filter !== 0) throw new Error(`unsupported PNG filter ${filter}`);
      current[x] = value & 255;
    }
    for (let x = 0; x < width; x += 1) {
      const target = (y * width + x) * 4;
      data[target] = current[x * channels];
      data[target + 1] = current[x * channels + 1];
      data[target + 2] = current[x * channels + 2];
      data[target + 3] = channels === 4 ? current[x * channels + 3] : 255;
    }
    current.copy(previous);
  }
  return { width, height, data };
}

// Strongest ink pixel against the dominant colour of an RGBA image (see classifyPixelRatio for the approximation).
export function analyzePixels({ data }) {
  const buckets = new Map();
  for (let index = 0; index < data.length; index += 4) {
    const key = ((data[index] >> 3) << 10) | ((data[index + 1] >> 3) << 5) | (data[index + 2] >> 3);
    const bucket = buckets.get(key) ?? { count: 0, r: 0, g: 0, b: 0 };
    bucket.count += 1;
    bucket.r += data[index];
    bucket.g += data[index + 1];
    bucket.b += data[index + 2];
    buckets.set(key, bucket);
  }
  const dominant = [...buckets.values()].sort((a, b) => b.count - a.count)[0];
  if (!dominant) return { error: "empty screenshot" };
  const background = [dominant.r / dominant.count, dominant.g / dominant.count, dominant.b / dominant.count];
  let best = 1;
  let ink = 0;
  let strongest = background;
  for (let index = 0; index < data.length; index += 4) {
    const pixel = [data[index], data[index + 1], data[index + 2]];
    const ratio = contrastRatio(pixel, background);
    if (ratio >= 1.5) ink += 1;
    if (ratio > best) {
      best = ratio;
      strongest = pixel;
    }
  }
  return { ratio: best, ink, background: background.map(Math.round), foreground: strongest, pixels: data.length / 4 };
}

async function resolveWithPixels(page, selector, required) {
  const locator = page.locator(selector).first();
  if (!(await locator.count())) return { status: "unresolved", reason: "element not found for the pixel measurement" };
  await locator.scrollIntoViewIfNeeded({ timeout: 2000 }).catch(() => {});
  const image = await locator.screenshot({ animations: "disabled", timeout: 5000 }).catch(() => null);
  if (!image) return { status: "unresolved", reason: "element screenshot unavailable" };
  let measured;
  try {
    measured = analyzePixels(decodePng(image));
  } catch (error) {
    return { status: "unresolved", reason: String(error.message ?? error) };
  }
  if (measured.error) return { status: "unresolved", reason: measured.error };
  if (measured.ink < 3) return { status: "unresolved", reason: "no ink pixels in the rendered element" };
  const ratio = Math.round(measured.ratio * 100) / 100;
  return { status: classifyPixelRatio(ratio, required), method: "pixels", ratio, required, ink: measured.ink, background: measured.background, foreground: measured.foreground };
}

export async function resolveContrastIncomplete(page, incompleteNodes) {
  const resolutions = [];
  for (const entry of incompleteNodes.filter(({ id }) => id === "color-contrast")) {
    for (const node of entry.nodes) {
      const selector = Array.isArray(node.target) ? node.target[node.target.length - 1] : String(node.target);
      if (typeof selector !== "string" || selector.includes(">>>")) {
        resolutions.push({ target: node.target, status: "unresolved", reason: "selector crosses a frame or shadow root" });
        continue;
      }
      const measure = await page.evaluate(collectInPage, selector).catch((error) => ({ error: String(error) }));
      let resolution = measure.error ? { status: "unresolved", reason: measure.error } : decide(measure);
      if (resolution.status === "unresolved" && resolution.required) {
        const pixels = await resolveWithPixels(page, selector, resolution.required);
        resolution = pixels.status === "unresolved"
          ? { ...resolution, pixelReason: pixels.reason }
          : { ...pixels, layers: resolution.reason, coveredBy: resolution.coveredBy };
      }
      resolutions.push({ target: node.target, ...resolution });
    }
  }
  return resolutions;
}
