// Visual contract of the theme layer: 4 palettes x 2 layouts x 2 viewports x routes,
// zero-pixel diff against __baseline__ (captured before the change under test).
import {
  LAYOUTS,
  PALETTES,
  PUBLIC_ROUTES,
  VIEWPORTS,
  expect,
  preparePage,
  settle,
  snapshotName,
  test,
} from "./support";

for (const viewport of VIEWPORTS) {
  for (const palette of PALETTES) {
    for (const layout of LAYOUTS) {
      for (const route of PUBLIC_ROUTES) {
        const name = snapshotName(route, palette.name, layout, viewport.name);
        test(`${name}`, async ({ page }) => {
          await page.setViewportSize({ width: viewport.width, height: viewport.height });
          await preparePage(page, palette, layout);
          await page.goto(route, { waitUntil: "load" });
          await settle(page);
          await expect(page).toHaveScreenshot(`${name}.png`, { fullPage: false });
        });
      }
    }
  }
}
