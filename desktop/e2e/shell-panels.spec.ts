// Renderer mock: geometria y foco reales del navegador, sin Electron ni sidecar.
import { expect, test } from "@playwright/test";
import type { BridgeEvent } from "../src/shared/protocol";

for (const theme of ["light", "dark"] as const) {
  test.describe(`Shell paneles · ${theme}`, () => {
    test.beforeEach(async ({ page }) => {
      await page.emulateMedia({ colorScheme: theme, reducedMotion: "reduce" });
      await page.addInitScript((themeMode) => {
        localStorage.setItem("nexo.desktop.prefs.v1", JSON.stringify({ themeMode, motion: "reduced", firstRunDismissed: true }));
      }, theme);
      await page.goto("/mock.html");
      await page.getByTitle("Subir la cobertura de la CLI", { exact: true }).click();
      await page.keyboard.press("Control+p");
    });

    test("panel derecho ajustable mantiene el transcript visible y anuncia el ancho recortado", async ({ page }) => {
      const separator = page.getByRole("separator", { name: "Ancho del panel lateral" });
      await expect(separator).toBeVisible();
      await separator.focus();
      await page.keyboard.press("End");
      const panel = page.locator(".pane");
      const wide = Math.round((await panel.boundingBox())!.width);
      expect(wide).toBeGreaterThanOrEqual(320);
      expect(wide).toBeLessThanOrEqual(720);
      expect((await page.locator(".conv-main").boundingBox())!.width).toBeGreaterThanOrEqual(419);
      await page.setViewportSize({ width: 1180, height: 1000 });
      await expect(separator).toHaveAttribute("aria-valuenow", "432");
      await expect(separator).toHaveAttribute("aria-valuetext", "432 píxeles");
      expect(Math.round((await panel.boundingBox())!.width)).toBe(432);
      expect((await page.locator(".conv-main").boundingBox())!.width).toBeGreaterThanOrEqual(419);
      await page.setViewportSize({ width: 1440, height: 1000 });
      await expect.poll(async () => Math.round((await panel.boundingBox())!.width)).toBe(wide);
    });

    test("a 900px el panel es cajon sin separador y Esc restaura el foco sin perder el borrador", async ({ page }) => {
      // La mision de cobertura esta ejecutandose y deshabilita el compositor.
      // Este probe necesita una conversacion idle, sin modificar el mock ni sus permisos.
      await page.getByTitle("Renombre chatbot → nexo", { exact: true }).click();
      // El bridge del mock es noop: entregar el historial por su puerto de eventos
      // publico, como haria el sidecar, para completar la hidratacion pendiente.
      await page.evaluate(() => {
        const demo = (window as unknown as { __demo: { store: { getState(): { applyEvent(event: BridgeEvent): void } } } }).__demo;
        demo.store.getState().applyEvent({ type: "conversation.history", conversation_id: "rename", messages: [] });
      });
      const draft = page.locator(".conv-composer textarea");
      await expect(draft).toBeEditable();
      await draft.fill("Borrador que debe sobrevivir al cambio de ancho");
      await page.setViewportSize({ width: 900, height: 900 });
      await expect(page.getByRole("separator")).toHaveCount(0);
      await draft.focus();
      await page.keyboard.press("Control+p");
      await expect(page.locator(".pane")).toBeVisible();
      const box = (await page.locator(".pane").boundingBox())!;
      expect(box.x).toBeGreaterThanOrEqual(0);
      expect(box.x + box.width).toBeLessThanOrEqual(900);
      await page.keyboard.press("Escape");
      await expect(page.locator(".pane")).toBeHidden();
      await expect(draft).toBeFocused();
      await expect(draft).toHaveValue("Borrador que debe sobrevivir al cambio de ancho");
    });
  });
}
