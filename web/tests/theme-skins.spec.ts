// MIT-licensed project file (not derived from DeepTutor sources).
import { beforeEach, describe, expect, it } from "vitest";
import {
  DEFAULT_SKIN,
  initializeSkin,
  readStoredSkin,
  setSkin,
  SKIN_ATTRIBUTE,
  SKIN_STORAGE_KEY,
  SKINS,
} from "@/lib/theme-skins";

beforeEach(() => {
  localStorage.clear();
  document.documentElement.removeAttribute(SKIN_ATTRIBUTE);
});

describe("theme skin initialization and persistence", () => {
  it("defaults to clarity and writes data-skin onto <html>", () => {
    expect(DEFAULT_SKIN).toBe("clarity");
    expect(SKINS).toEqual(["clarity", "deeptutor", "radix"]);

    const active = initializeSkin();
    expect(active).toBe("clarity");
    expect(document.documentElement.getAttribute(SKIN_ATTRIBUTE)).toBe("clarity");
  });

  it("persists a chosen skin under deeptutor-skin and falls back on unknown values", () => {
    setSkin("radix");
    expect(localStorage.getItem(SKIN_STORAGE_KEY)).toBe("radix");
    expect(document.documentElement.getAttribute(SKIN_ATTRIBUTE)).toBe("radix");
    expect(readStoredSkin()).toBe("radix");

    localStorage.setItem(SKIN_STORAGE_KEY, "nonexistent-skin");
    expect(initializeSkin()).toBe("clarity");
    expect(document.documentElement.getAttribute(SKIN_ATTRIBUTE)).toBe("clarity");
  });
});
