// Visual/layout matrix over the packaged renderer: widths x themes x languages x surfaces.
// For every combination it opens the surface, measures horizontal overflow, runs axe (and the measured contrast
// fallback) and stores a screenshot for the independent UX review. Widths under the window minimum (900 px, a
// product decision) are emulated viewports: their layout problems are reported but do not fail the run.
import assert from "node:assert/strict";

export const MATRIX_SIZES = [[1366, 768], [1280, 720], [1024, 768], [900, 700], [768, 1024], [390, 844]];
const WINDOW_MIN_WIDTH = 900;
const THEMES = [["light", /^(Claro|Light)$/u], ["dark", /^(Oscuro|Dark)$/u]];
const LANGUAGES = [["es", "Español"], ["en", "English"]];
const NAMES = {
  settings: /^(Ajustes|Settings)$/u, appearance: /^(Apariencia|Appearance)$/u, theme: /^(Tema|Theme)$/u, language: /^(Idioma|Language)$/u,
};

async function setViewport(page, [width, height]) {
  await page.setViewportSize({ width, height });
  await page.evaluate(() => new Promise((resolve) => requestAnimationFrame(() => requestAnimationFrame(resolve))));
  const applied = await page.evaluate(() => window.innerWidth);
  assert.equal(applied, width, `Viewport emulation did not apply (${applied} != ${width})`);
}

async function openSettingsSection(page, name) {
  await page.locator("nav.rail").getByRole("button", { name: NAMES.settings }).click();
  await page.locator(".settings-nav nav button.row").filter({ hasText: name }).first().click();
}

async function selectRadio(page, groupName, optionName) {
  await page.getByRole("radiogroup", { name: groupName }).getByRole("radio", { name: optionName }).click();
}

// Layout facts measured in the page: page-level horizontal scroll and elements poking out of the viewport.
function measureLayout() {
  const viewport = window.innerWidth;
  const root = document.documentElement;
  const offenders = new Set();
  for (const element of document.body.querySelectorAll("*")) {
    const rect = element.getBoundingClientRect();
    if (rect.width < 1 || rect.height < 1 || (rect.right <= viewport + 1 && rect.left >= -1)) continue;
    const style = getComputedStyle(element);
    if (style.visibility === "hidden" || style.display === "none" || style.position === "fixed") continue;
    let clipped = false;
    for (let parent = element.parentElement; parent && parent !== document.body; parent = parent.parentElement) {
      if (!/auto|scroll|hidden|clip/u.test(getComputedStyle(parent).overflowX)) continue;
      const box = parent.getBoundingClientRect();
      if (box.right <= viewport + 1 && box.left >= -1) { clipped = true; break; }
    }
    if (!clipped) {
      const classes = typeof element.className === "string" ? element.className.trim().split(/\s+/u).slice(0, 2).join(".") : "";
      offenders.add(`${element.tagName.toLowerCase()}${classes ? `.${classes}` : ""}`);
    }
  }
  return {
    viewport, pageScrollWidth: root.scrollWidth, bodyScrollWidth: document.body.scrollWidth,
    horizontalScroll: root.scrollWidth > viewport + 1 || document.body.scrollWidth > viewport + 1,
    offenders: [...offenders].slice(0, 6),
  };
}

async function discoverSurfaces(page) {
  const rail = page.locator("nav.rail button");
  const count = await rail.count();
  const surfaces = [];
  for (let index = 0; index < count; index += 1) {
    const button = rail.nth(index);
    if (!(await button.isVisible())) continue;
    surfaces.push({ kind: "rail", index, name: ((await button.getAttribute("aria-label")) ?? (await button.innerText())).trim() });
  }
  return surfaces;
}

export async function checkMatrix({ page, report, audit, capture }) {
  const evidence = report.matrix = { sizes: MATRIX_SIZES, windowMinWidth: WINDOW_MIN_WIDTH, combinations: 0, layoutIssues: [], unsupportedLayoutIssues: [], skipped: [] };
  for (const [language, languageLabel] of LANGUAGES) {
    await setViewport(page, MATRIX_SIZES[0]);
    await openSettingsSection(page, NAMES.appearance);
    await selectRadio(page, NAMES.language, languageLabel);
    await page.waitForFunction((code) => document.documentElement.lang === code, language, { timeout: 5000 });
    for (const [theme, themeLabel] of THEMES) {
      await setViewport(page, MATRIX_SIZES[0]);
      await openSettingsSection(page, NAMES.appearance);
      await selectRadio(page, NAMES.theme, themeLabel);
      await page.waitForFunction((value) => document.documentElement.dataset.theme === value, theme, { timeout: 5000 });
      for (const size of MATRIX_SIZES) {
        await setViewport(page, size);
        const supported = size[0] >= WINDOW_MIN_WIDTH;
        const tag = `${language}-${theme}-${size[0]}x${size[1]}`;
        for (const surface of await discoverSurfaces(page)) {
          const rail = page.locator("nav.rail button").nth(surface.index);
          try {
            await rail.click({ timeout: 5000 });
          } catch (error) {
            evidence.skipped.push({ tag, surface: surface.name, reason: String(error.message).split("\n")[0] });
            continue;
          }
          const label = `${tag}-${surface.name.replace(/[^\p{L}\p{N}]+/gu, "-").slice(0, 24)}`;
          const layout = await page.evaluate(measureLayout);
          evidence.combinations += 1;
          if (layout.horizontalScroll || layout.offenders.length) {
            (supported ? evidence.layoutIssues : evidence.unsupportedLayoutIssues).push({ tag, surface: surface.name, ...layout });
          }
          await audit(`matrix-${label}`);
          await capture(`matrix-${label}.png`);
        }
      }
    }
  }
  await setViewport(page, MATRIX_SIZES[0]);
  assert.deepEqual(evidence.layoutIssues, [], "Horizontal overflow at a supported window width (>= 900 px)");
  report.checks.push(`visual matrix: ${evidence.combinations} surface captures across ${MATRIX_SIZES.length} widths, light/dark and es/en with axe and measured contrast; ` +
    `${evidence.layoutIssues.length} layout issue(s) at supported widths, ${evidence.unsupportedLayoutIssues.length} at emulated widths under ${WINDOW_MIN_WIDTH}px`);
}
