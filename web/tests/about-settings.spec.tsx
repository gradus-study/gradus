import { render, screen } from "@testing-library/react";
import { afterEach, expect, it, vi } from "vitest";

import AboutSettingsSection from "@/features/settings/sections/AboutSettingsSection";

vi.mock("react-i18next", () => ({
  useTranslation: () => ({ t: (key: string) => key }),
}));

afterEach(() => {
  vi.unstubAllEnvs();
  vi.unstubAllGlobals();
});

it("shows product, version, license and the DeepTutor credit without any request or outside link", () => {
  vi.stubEnv("NEXT_PUBLIC_APP_VERSION", "0.2.4");
  const fetchSpy = vi.fn();
  vi.stubGlobal("fetch", fetchSpy);

  render(<AboutSettingsSection />);

  expect(screen.getByText("Gradus Web v0.2.4")).toBeInTheDocument();
  expect(screen.getByText(/Own code is MIT/)).toBeInTheDocument();
  expect(
    screen.getByText("DeepTutor by HKUDS, under Apache-2.0"),
  ).toBeInTheDocument();
  expect(screen.queryByRole("link")).toBeNull();
  expect(fetchSpy).not.toHaveBeenCalled();
});

it("tells students who can see their conversations and where the content goes", () => {
  render(<AboutSettingsSection />);

  const notice = screen.getByRole("region", { name: "Before you use Gradus" });
  expect(notice).toHaveTextContent(/Administrators may see your conversations/);
  expect(notice).toHaveTextContent(/sent to third-party services/);
});
