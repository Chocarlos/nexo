// Flujos E2E del renderer sobre el mock (sin sidecar) en claro y oscuro, con auditoria axe.
// Los flujos funcionales y la auditoria axe van en tests SEPARADOS: una violacion axe no
// puede ocultar una regresion funcional (antes el test.fail de axe cortaba el flujo).
import AxeBuilder from "@axe-core/playwright";
import { expect, test, type Page } from "@playwright/test";
import { KNOWN_AXE, type AxeScreen } from "./knownAxe";

const themes = ["light", "dark"] as const;
type Theme = (typeof themes)[number];
const shots = "e2e/__screenshots__";

async function openMock(page: Page, theme: Theme): Promise<void> {
  await page.emulateMedia({ colorScheme: theme, reducedMotion: "reduce" });
  await page.addInitScript((mode) => {
    localStorage.setItem("nexo.desktop.prefs.v1", JSON.stringify({ themeMode: mode }));
  }, theme);
  await page.goto("/mock.html");
  await expect(page.locator("html")).toHaveAttribute("data-theme", theme);
}

const SCREENS: Record<AxeScreen, (page: Page) => Promise<void>> = {
  inicio: async (page) => {
    await expect(page.locator("#prompt-home")).toBeVisible();
  },
  "conversacion-plan": async (page) => {
    await page.getByTitle("Subir la cobertura de la CLI", { exact: true }).click();
    await page.getByRole("button", { name: "Plan", exact: true }).first().click();
    await expect(page.getByText("Escribir tests", { exact: true })).toBeVisible();
  },
  bandeja: async (page) => {
    await page.locator("nav.rail").getByRole("button", { name: /^Bandeja de aprobaciones/u }).click();
    await expect(page.getByRole("heading", { name: "Bandeja de aprobaciones" }).first()).toBeVisible();
  },
  "ajustes-apariencia": async (page) => {
    await page.locator("nav.rail").getByRole("button", { name: "Ajustes" }).click();
    await expect(page.getByRole("heading", { name: "Apariencia" })).toBeVisible();
  },
  paleta: async (page) => {
    await page.keyboard.press("Control+k");
    await expect(page.getByRole("dialog", { name: "Paleta de comandos" })).toBeVisible();
    await expect(page.getByRole("combobox", { name: "Buscar acciones y conversaciones" })).toBeFocused();
  },
};

/** Clave estable de una violacion: `regla selector`. */
function violationKeys(violations: Awaited<ReturnType<AxeBuilder["analyze"]>>["violations"]): string[] {
  return violations
    .filter((violation) => violation.impact === "serious" || violation.impact === "critical")
    .flatMap((violation) => violation.nodes.map((node) => `${violation.id} ${node.target.join(" ")}`))
    .sort();
}

for (const theme of themes) {
  test.describe(`Flujos 4A · tema ${theme}`, () => {
    test.beforeEach(async ({ page }) => openMock(page, theme));

    test("Inicio y atajos globales Ctrl+B y Ctrl+,", async ({ page }) => {
      await expect(page.getByRole("heading", { level: 1 })).toBeVisible();
      await expect(page.locator("#prompt-home")).toBeVisible();
      const sidebar = page.getByRole("complementary", { name: "Conversaciones" });
      const wasVisible = await sidebar.isVisible();
      await page.keyboard.press("Control+b");
      if (wasVisible) await expect(sidebar).toBeHidden();
      else await expect(sidebar).toBeVisible();
      await page.keyboard.press("Control+b");
      if (wasVisible) await expect(sidebar).toBeVisible();
      else await expect(sidebar).toBeHidden();
      await page.keyboard.press("Control+,");
      await expect(page.getByRole("heading", { name: "Apariencia" })).toBeVisible();
    });

    test("abrir conversación desde la barra lateral y navegar pestañas del panel", async ({ page }) => {
      await page.getByTitle("Subir la cobertura de la CLI", { exact: true }).click();
      await page.getByRole("button", { name: "Plan", exact: true }).first().click();
      await expect(page.getByText(/Llevar la cobertura en proceso/iu)).toBeVisible();
      await expect(page.getByText("Escribir tests", { exact: true })).toBeVisible();
      for (const tab of ["Cambios", "Terminal", "Archivos", "Plan", "Capas"]) {
        const button = page.getByRole("button", { name: tab, exact: true }).first();
        await button.click();
        await expect(button).toHaveAttribute("aria-pressed", "true");
      }
      await page.screenshot({ path: `${shots}/${theme}-panel.png`, fullPage: true });
    });

    test("paleta global: Ctrl+K, filtrar sin acentos, Enter navega y Esc devuelve el foco", async ({ page }) => {
      await SCREENS.paleta(page);
      const field = page.getByRole("combobox", { name: "Buscar acciones y conversaciones" });
      await field.pressSequentially("revision");
      await expect(page.getByRole("option").first()).toContainText("Revisión y worktrees");
      await page.keyboard.press("Enter");
      await expect(page.getByRole("dialog", { name: "Paleta de comandos" })).toBeHidden();
      await expect(page.getByRole("heading", { name: "Revisión" }).first()).toBeVisible();
      // Esc cierra y el foco vuelve a quien lo tenia: el boton de la lupa de la barra superior.
      const trigger = page.getByRole("button", { name: "Abrir la paleta de comandos" });
      await trigger.focus();
      await trigger.click();
      await expect(page.getByRole("dialog", { name: "Paleta de comandos" })).toBeVisible();
      await page.keyboard.press("Escape");
      await expect(page.getByRole("dialog", { name: "Paleta de comandos" })).toBeHidden();
      await expect(trigger).toBeFocused();
    });

    test("separador de la barra lateral: teclado, persistencia y restablecer", async ({ page }) => {
      const sidebar = page.getByRole("complementary", { name: "Conversaciones" });
      const separator = page.getByRole("separator", { name: "Ancho de la barra lateral" });
      await expect(separator).toBeVisible();
      const initial = Math.round((await sidebar.boundingBox())!.width);
      await separator.focus();
      await page.keyboard.press("ArrowRight");
      await page.keyboard.press("ArrowRight");
      await expect.poll(async () => Math.round((await sidebar.boundingBox())!.width)).toBe(initial + 32);
      await expect(separator).toHaveAttribute("aria-valuenow", String(initial + 32));
      // Persiste: tras recargar conserva el ancho elegido.
      await page.reload();
      await expect.poll(async () => Math.round((await page.getByRole("complementary", { name: "Conversaciones" }).boundingBox())!.width)).toBe(initial + 32);
      const again = page.getByRole("separator", { name: "Ancho de la barra lateral" });
      await again.focus();
      await page.keyboard.press("Enter");
      await expect.poll(async () => Math.round((await page.getByRole("complementary", { name: "Conversaciones" }).boundingBox())!.width)).toBe(initial);
    });

    test("separador de la barra lateral: arrastre con el raton", async ({ page }) => {
      const sidebar = page.getByRole("complementary", { name: "Conversaciones" });
      const separator = page.getByRole("separator", { name: "Ancho de la barra lateral" });
      const initial = Math.round((await sidebar.boundingBox())!.width);
      const box = (await separator.boundingBox())!;
      const x = box.x + box.width / 2;
      const y = box.y + box.height / 2;
      await page.mouse.move(x, y);
      await page.mouse.down();
      await page.mouse.move(x + 60, y, { steps: 6 });
      await page.mouse.up();
      await expect.poll(async () => Math.round((await sidebar.boundingBox())!.width)).toBe(initial + 60);
    });

    test("Bandeja: filtros de aprobación", async ({ page }) => {
      await SCREENS.bandeja(page);
      const patches = page.getByRole("radio", { name: /Parches/iu });
      await patches.click();
      await expect(patches).toHaveAttribute("aria-checked", "true");
    });

    test("Ajustes > Apariencia: tema, densidad y acento", async ({ page }) => {
      await SCREENS["ajustes-apariencia"](page);
      await page.getByRole("radio", { name: "Compacta" }).click();
      await page.getByRole("radio", { name: "Índigo" }).click();
      await page.getByRole("radio", { name: "Oscuro", exact: true }).click();
      await expect(page.locator("html")).toHaveAttribute("data-theme", "dark");
      await expect(page.locator("html")).toHaveAttribute("data-density", "compact");
      await expect(page.locator("html")).toHaveAttribute("data-accent", "indigo");
    });

    for (const screen of Object.keys(SCREENS) as AxeScreen[]) {
      test(`axe serious/critical · ${screen}`, async ({ page }) => {
        await SCREENS[screen](page);
        await page.screenshot({ path: `${shots}/${theme}-${screen}.png`, fullPage: true });
        const results = await new AxeBuilder({ page }).withTags(["wcag2a", "wcag2aa", "wcag21a", "wcag21aa"]).analyze();
        const actual = violationKeys(results.violations);
        const known = KNOWN_AXE[theme][screen];
        const unknown = actual.filter((key) => !known.includes(key));
        test.info().annotations.push({ type: "axe", description: actual.join("\n") || "sin violaciones serious/critical" });
        // Fallo conocido y documentado (regla + selector en knownAxe.ts) => test.fail.
        // Una violacion NUEVA no se marca como esperada y rompe la suite; si se arreglan
        // todas las conocidas, el test pasa «inesperadamente» y obliga a limpiar la lista.
        test.fail(known.length > 0 && unknown.length === 0, known.join("\n"));
        expect(unknown, `Violaciones axe nuevas:\n${unknown.join("\n")}`).toEqual([]);
        expect(actual, actual.join("\n")).toEqual([]);
      });
    }
  });
}
