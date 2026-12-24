// MIT-licensed project file (not derived from DeepTutor sources).
//
// The two older persona surfaces: the reading composer's picker and the
// classic composer tray name a persona by its display name, search it by that
// name, and never print the id it is stored under.

import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import type { ReactNode } from "react";
import { beforeEach, expect, it, vi } from "vitest";

import AnswerModeMenu from "@/components/chat/home/AnswerModeMenu";
import PersonaPicker from "@/components/chat/PersonaPicker";

const api = vi.hoisted(() => ({ list: vi.fn() }));

vi.mock("react-i18next", () => ({
  useTranslation: () => ({ t: (key: string) => key }),
}));
vi.mock("@/lib/personas-api", () => ({
  listPersonas: (...args: unknown[]) => api.list(...args),
}));
vi.mock("next/link", () => ({
  default: ({ href, children }: { href: string; children: ReactNode }) => (
    <a href={href}>{children}</a>
  ),
}));
// The shell and header are chrome (motion, resource reuse); what is under test
// is the list between them.
vi.mock("@/components/common/PickerShell", () => ({
  default: ({ open, children }: { open: boolean; children: ReactNode }) =>
    open ? <div role="dialog">{children}</div> : null,
}));
vi.mock("@/components/common/PickerHeader", () => ({
  default: ({ title }: { title: string }) => <h2>{title}</h2>,
}));

const mine = {
  name: "persona-1a2b3c4d5e",
  display_name: "错题陪练",
  description: "盯着错题追问的学长",
  source: "user" as const,
  read_only: false,
};

beforeEach(() => {
  api.list.mockReset();
  api.list.mockResolvedValue([mine]);
});

it("names and searches personas in the picker by their display name", async () => {
  render(
    <PersonaPicker open initialPersona={null} onClose={() => {}} onApply={() => {}} />,
  );

  expect(await screen.findByText("错题陪练")).toBeInTheDocument();
  expect(screen.queryByText("persona-1a2b3c4d5e")).not.toBeInTheDocument();

  const search = screen.getByPlaceholderText("Search personas by name or description");
  fireEvent.change(search, { target: { value: "错题" } });
  expect(screen.getByText("错题陪练")).toBeInTheDocument();

  fireEvent.change(search, { target: { value: "persona-1a2b" } });
  expect(screen.queryByText("错题陪练")).not.toBeInTheDocument();
});

it("offers the default persona, not 'no persona', as the picker's first choice", async () => {
  render(
    <PersonaPicker open initialPersona={null} onClose={() => {}} onApply={() => {}} />,
  );

  expect(await screen.findByText("shell.persona.defaultDescription")).toBeInTheDocument();
  expect(screen.queryByText("No persona")).not.toBeInTheDocument();
});

it("names the current voice in the composer tray, not its id", async () => {
  const onChange = vi.fn();
  render(<AnswerModeMenu placement="down" persona={{ value: mine.name, onChange }} />);

  await waitFor(() =>
    expect(screen.getByRole("button", { name: /错题陪练/ })).toBeInTheDocument(),
  );
  expect(screen.queryByText("persona-1a2b3c4d5e")).not.toBeInTheDocument();

  fireEvent.click(screen.getByRole("button", { name: /Preferences/ }));
  expect(await screen.findByRole("option", { name: /错题陪练/ })).toBeInTheDocument();
  expect(screen.getByText("shell.persona.defaultDescription")).toBeInTheDocument();
});
