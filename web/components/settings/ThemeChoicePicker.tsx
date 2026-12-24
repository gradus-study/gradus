// MIT-licensed project file (not derived from DeepTutor sources).
"use client";

import { useEffect } from "react";
import { useTranslation } from "react-i18next";

import {
  ThemePreviewCard,
  type ThemeTile,
} from "@/components/settings/ThemePreviewCard";
import {
  useClarityAppearance,
  useSkin,
  useStoredThemePreference,
} from "@/hooks/useSkin";
import {
  getSystemTheme,
  setClarityAppearance,
  setSkinPreference,
  setTheme,
  type Theme,
} from "@/lib/theme";
import type { ClarityAppearance } from "@/lib/theme-skins";

const CLARITY_CHOICES = ["clarity-light", "clarity-dark", "clarity"] as const;
const RADIX_CHOICES = ["radix-light", "radix-dark", "radix"] as const;
const UPSTREAM_CHOICES = ["light", "snow", "dark", "glass"] as const;

function upstreamTheme(tile: ThemeTile): Theme | null {
  return tile === "light" || tile === "snow" || tile === "dark" || tile === "glass"
    ? tile
    : null;
}

/**
 * One list for every palette. The browser-local skin and each skin's
 * light/dark key are stored separately from the upstream palette, but the user
 * sees a single selection: exactly one tile carries `aria-pressed="true"`.
 */
export function ThemeChoicePicker() {
  const { t } = useTranslation();
  const skin = useSkin();
  const clarity = useClarityAppearance();
  const radix = useClarityAppearance("radix");
  const stored = useStoredThemePreference();

  // The upstream skin can follow the OS with no explicit palette stored, a
  // state that has no tile of its own. Migrate it once to the equivalent tile
  // (Snow on light systems, Dark on dark ones) and persist that, so the
  // selected tile and the painted theme always agree.
  useEffect(() => {
    if (skin === "deeptutor" && (stored === null || stored === "system")) {
      setTheme(getSystemTheme());
    }
  }, [skin, stored]);

  let selected: ThemeTile;
  if (skin === "clarity") {
    selected =
      clarity === "light"
        ? "clarity-light"
        : clarity === "dark"
          ? "clarity-dark"
          : "clarity";
  } else if (skin === "radix") {
    selected = radix === "system" ? "radix" : `radix-${radix}`;
  } else if (stored === "light" || stored === "snow" || stored === "dark" || stored === "glass") {
    selected = stored;
  } else {
    // Only reached for the instant before the migration effect above runs.
    selected = "clarity";
  }

  const choose = (tile: ThemeTile) => {
    if (tile === "radix" || tile === "radix-light" || tile === "radix-dark") {
      const mode: ClarityAppearance =
        tile === "radix-light" ? "light" : tile === "radix-dark" ? "dark" : "system";
      setClarityAppearance(mode, "radix");
      setSkinPreference("radix");
      return;
    }
    if (tile === "clarity" || tile === "clarity-light" || tile === "clarity-dark") {
      const mode: ClarityAppearance =
        tile === "clarity-light" ? "light" : tile === "clarity-dark" ? "dark" : "system";
      setClarityAppearance(mode);
      setSkinPreference("clarity");
      return;
    }
    const theme = upstreamTheme(tile);
    if (!theme) return;
    setTheme(theme);
    setSkinPreference("deeptutor");
  };

  const label = (tile: ThemeTile) => {
    if (tile === "radix-light") return t("Radix Slate + Blue light");
    if (tile === "radix-dark") return t("Radix Slate + Blue dark");
    if (tile === "radix") return t("Radix Slate + Blue");
    if (tile === "clarity-light") return t("Clarity light");
    if (tile === "clarity-dark") return t("Clarity dark");
    if (tile === "clarity") return t("Follow system");
    if (tile === "light") return t("Cream");
    if (tile === "snow") return t("Snow");
    if (tile === "dark") return t("Dark");
    return t("Glass");
  };

  return (
    <div
      role="group"
      aria-label={t("Theme")}
      className="grid grid-cols-2 gap-3 py-3.5 sm:grid-cols-3"
    >
      {[...CLARITY_CHOICES, ...RADIX_CHOICES, ...UPSTREAM_CHOICES].map((tile) => (
        <ThemePreviewCard
          key={tile}
          theme={tile}
          label={label(tile)}
          selected={selected === tile}
          onSelect={choose}
        />
      ))}
    </div>
  );
}

export default ThemeChoicePicker;
