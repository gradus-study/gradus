// MIT-licensed project file (not derived from DeepTutor sources).
import { cleanup, render } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import { TmPageBar } from "@/features/ui-layout/tm/TmPageBar";
import { installViewport } from "./helpers/viewport";

const state = vi.hoisted(() => ({ pathname: "/learning", mobile: false }));

vi.mock("next/navigation", () => ({
  usePathname: () => state.pathname,
}));
// The screen width, read through the real useDevice.
installViewport(() => state.mobile);

beforeEach(() => {
  state.pathname = "/learning";
  state.mobile = false;
});

afterEach(() => {
  cleanup();
});

describe("TmPageBar", () => {
  it("renders the desktop bar on an ordinary page", () => {
    const { container } = render(<TmPageBar />);
    expect(container.querySelector(".dt-page-bar.tm-topbar")).not.toBeNull();
  });

  it("renders nothing on a reader route", () => {
    state.pathname = "/learning/reader/synth-lighthouse-notes";
    const { container } = render(<TmPageBar />);
    expect(container.firstChild).toBeNull();
  });

  it("keeps the bar for a path that only shares the reader prefix", () => {
    state.pathname = "/learning/readers";
    const { container } = render(<TmPageBar />);
    expect(container.querySelector(".dt-page-bar.tm-topbar")).not.toBeNull();
  });
});
