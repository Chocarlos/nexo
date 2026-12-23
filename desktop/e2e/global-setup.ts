import { chromium, type FullConfig } from "@playwright/test";

export default async function globalSetup(config: FullConfig): Promise<void> {
  const baseURL = config.projects[0]?.use.baseURL;
  if (!baseURL) return;
  const browser = await chromium.launch();
  try {
    const page = await browser.newPage();
    // Dos cargas: la primera puede disparar la optimizacion de dependencias y una recarga.
    for (let attempt = 0; attempt < 2; attempt += 1) {
      await page.goto(`${baseURL}/mock.html`, { waitUntil: "networkidle", timeout: 120_000 });
      await page.locator("#root *").first().waitFor({ timeout: 120_000 });
    }
  } finally {
    await browser.close();
  }
}
