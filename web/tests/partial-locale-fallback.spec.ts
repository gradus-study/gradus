// Modified by the Gradus project, 2026.
import { expect, it } from "vitest";

import { ensureLanguage, initI18n } from "@/i18n/init";

it("uses English copy for a key missing from a partial locale", async () => {
  const i18n = initI18n("en");
  i18n.addResourceBundle(
    "partial",
    "app",
    { "common.cancel": "Annuler" },
    true,
    true,
  );
  await i18n.changeLanguage("partial");

  expect(i18n.t("common.cancel")).toBe("Annuler");
  expect(i18n.t("common.save")).toBe("Save");

  i18n.removeResourceBundle("partial", "app");
});

it("uses Japanese copy when a translation exists", async () => {
  const i18n = initI18n("ja");
  await ensureLanguage("ja");
  await i18n.changeLanguage("ja");

  expect(i18n.t("common.save")).toBe("保存");
});
