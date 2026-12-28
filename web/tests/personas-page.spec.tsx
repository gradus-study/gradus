// MIT-licensed project file (not derived from DeepTutor sources).
//
// The persona page: one large dialog for create/edit, read-only
// built-in presets with 复制为我的, a single default persona, and no id or
// English slug anywhere on screen.

import { fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { beforeEach, expect, it, vi } from "vitest";

import zhApp from "@/locales/zh/app.json";
import PersonasSection from "@/components/space/PersonasSection";

const catalog = zhApp as Record<string, string>;

function translate(key: string, vars?: Record<string, unknown>) {
  const template = catalog[key] ?? key;
  if (!vars) return template;
  return template.replace(/\{\{\s*([\w]+)\s*\}\}/g, (_, name: string) =>
    String(vars[name] ?? ""),
  );
}

const api = vi.hoisted(() => ({
  list: vi.fn(),
  defaultId: vi.fn(),
  detail: vi.fn(),
  create: vi.fn(),
  update: vi.fn(),
  remove: vi.fn(),
  setDefault: vi.fn(),
}));

vi.mock("react-i18next", () => ({
  useTranslation: () => ({ t: translate, i18n: { language: "zh" } }),
}));
vi.mock("next/navigation", () => ({
  usePathname: () => "/space/personas",
}));
vi.mock("next/dynamic", () => ({
  default: () =>
    function RenderedBody({ content }: { content: string }) {
      return <div data-testid="persona-body">{content}</div>;
    },
}));
vi.mock("@/lib/personas-api", () => ({
  listPersonas: (...args: unknown[]) => api.list(...args),
  getDefaultPersona: (...args: unknown[]) => api.defaultId(...args),
  getPersona: (...args: unknown[]) => api.detail(...args),
  createPersona: (...args: unknown[]) => api.create(...args),
  updatePersona: (...args: unknown[]) => api.update(...args),
  deletePersona: (...args: unknown[]) => api.remove(...args),
  setDefaultPersona: (...args: unknown[]) => api.setDefault(...args),
}));

const builtIn = {
  name: "teacher",
  display_name: "teacher",
  description: "Patient Socratic tutor",
  source: "admin" as const,
  read_only: true,
};
const mine = {
  name: "persona-9f2c1d",
  display_name: "错题陪练",
  description: "盯着错题追问的学长",
  source: "user" as const,
  read_only: false,
};

beforeEach(() => {
  api.list.mockResolvedValue([builtIn, mine]);
  api.defaultId.mockResolvedValue("");
  api.detail.mockResolvedValue({
    name: "teacher",
    display_name: "启发式导师",
    description: "用提问引导你思考，不直接给答案",
    content: "---\nname: teacher\n---\n\n# 先问再说\n",
    source: "admin",
    read_only: true,
  });
  api.create.mockResolvedValue(mine);
  api.update.mockResolvedValue(mine);
  api.remove.mockResolvedValue(undefined);
  api.setDefault.mockImplementation(async (name: string) => name);
});

it("titles the page 人设 and never shows the generated id", async () => {
  let resolveList!: (items: Array<typeof builtIn | typeof mine>) => void;
  api.list.mockReturnValueOnce(
    new Promise<Array<typeof builtIn | typeof mine>>((resolve) => {
      resolveList = resolve;
    }),
  );
  render(<PersonasSection />);

  expect(await screen.findByRole("heading", { level: 1, name: "人设" })).toBeInTheDocument();
  expect(screen.queryByText("错题陪练")).not.toBeInTheDocument();
  resolveList([builtIn, mine]);
  expect(await screen.findByText("错题陪练")).toBeInTheDocument();
  // Built-in presets are shown with their Chinese name, not the slug.
  expect(screen.getByText("启发式导师")).toBeInTheDocument();
  expect(screen.queryByText("teacher")).not.toBeInTheDocument();
  expect(screen.queryByText(/persona-9f2c1d/)).not.toBeInTheDocument();
});

it("creates a persona from the dialog with free text and no templates", async () => {
  render(<PersonasSection />);
  await screen.findByText("错题陪练");

  fireEvent.click(screen.getByRole("button", { name: "新建人设" }));
  expect(screen.getByRole("heading", { name: "新建人设" })).toBeInTheDocument();

  fireEvent.change(screen.getByLabelText("名称"), { target: { value: "慢一点" } });
  fireEvent.change(screen.getByLabelText("简介"), {
    target: { value: "陪你慢慢学的学长" },
  });
  fireEvent.change(screen.getByLabelText("人设"), {
    target: { value: "从不催促，喜欢用生活里的例子打比方。" },
  });
  fireEvent.click(screen.getByRole("button", { name: "保存" }));

  await waitFor(() =>
    expect(api.create).toHaveBeenCalledWith({
      name: "慢一点",
      description: "陪你慢慢学的学长",
      content: "从不催促，喜欢用生活里的例子打比方。",
    }),
  );
});

it("opens my persona in the same dialog and saves the edited name", async () => {
  api.detail.mockResolvedValueOnce({
    name: mine.name,
    display_name: mine.display_name,
    description: mine.description,
    content: "# 追问\n",
    source: "user",
    read_only: false,
  });
  render(<PersonasSection />);
  await screen.findByText("错题陪练");

  fireEvent.click(screen.getByRole("button", { name: "编辑人设: 错题陪练" }));
  expect(await screen.findByRole("heading", { name: "编辑人设" })).toBeInTheDocument();
  const name = screen.getByLabelText("名称");
  expect(name).toHaveValue("错题陪练");

  fireEvent.change(name, { target: { value: "错题陪练（旧）" } });
  fireEvent.click(screen.getByRole("button", { name: "保存" }));

  await waitFor(() =>
    expect(api.update).toHaveBeenCalledWith("persona-9f2c1d", {
      description: mine.description,
      content: "# 追问\n",
      display_name: "错题陪练（旧）",
    }),
  );
});

it("copies a built-in persona into a prefilled draft named 副本", async () => {
  render(<PersonasSection />);
  await screen.findByText("启发式导师");

  fireEvent.click(screen.getByRole("button", { name: "复制为我的" }));
  expect(await screen.findByRole("heading", { name: "新建人设" })).toBeInTheDocument();
  expect(screen.getByLabelText("名称")).toHaveValue("启发式导师（副本）");
  // The body is copied without the frontmatter block, so the id never shows.
  expect(screen.getByLabelText("人设")).toHaveValue("# 先问再说\n");

  fireEvent.click(screen.getByRole("button", { name: "保存" }));
  await waitFor(() =>
    expect(api.create).toHaveBeenCalledWith(
      expect.objectContaining({ name: "启发式导师（副本）" }),
    ),
  );
});

it("shows the read-only dialog for a built-in persona", async () => {
  render(<PersonasSection />);
  await screen.findByText("启发式导师");

  fireEvent.click(screen.getByRole("button", { name: "查看人设: 启发式导师" }));
  const dialog = await screen.findByRole("dialog");
  expect(within(dialog).getByRole("heading", { name: "启发式导师" })).toBeInTheDocument();
  expect(within(dialog).queryByRole("button", { name: "保存" })).not.toBeInTheDocument();
  expect(within(dialog).getByRole("button", { name: "复制为我的" })).toBeInTheDocument();
});

it("sets one persona as the default and badges it", async () => {
  render(<PersonasSection />);
  await screen.findByText("启发式导师");
  expect(screen.queryByText("默认")).not.toBeInTheDocument();

  const builtInCard = screen.getByText("启发式导师").closest("li")!;
  fireEvent.click(within(builtInCard).getByRole("button", { name: "设为默认" }));

  await waitFor(() => expect(api.setDefault).toHaveBeenCalledWith("teacher"));
  expect(await screen.findByText("默认")).toBeInTheDocument();
  // The same star now offers the way back and is filled while default.
  const clear = within(builtInCard).getByRole("button", { name: "取消默认" });
  expect(clear).toHaveAttribute("aria-pressed", "true");
  expect(clear.querySelector("svg")).toHaveAttribute("fill", "currentColor");
  // Only the default card loses its 设为默认 action.
  expect(screen.getAllByRole("button", { name: "设为默认" })).toHaveLength(1);
});

it("clears the default from the default card, built-in or not", async () => {
  api.defaultId.mockResolvedValue("teacher");
  render(<PersonasSection />);
  await screen.findByText("启发式导师");
  expect(screen.getByText("默认")).toBeInTheDocument();

  const builtInCard = screen.getByText("启发式导师").closest("li")!;
  const clear = within(builtInCard).getByRole("button", { name: "取消默认" });
  expect(clear).toHaveAttribute("aria-pressed", "true");
  fireEvent.click(clear);

  await waitFor(() => expect(api.setDefault).toHaveBeenCalledWith(""));
  await waitFor(() => expect(screen.queryByText("默认")).not.toBeInTheDocument());
  expect(screen.getAllByRole("button", { name: "设为默认" })).toHaveLength(2);
});

it("deletes my persona only after the confirmation", async () => {
  render(<PersonasSection />);
  await screen.findByText("错题陪练");
  const mineCard = screen.getByText("错题陪练").closest("li")!;

  fireEvent.click(within(mineCard).getByRole("button", { name: "更多操作" }));
  fireEvent.click(screen.getByRole("menuitem", { name: "删除" }));
  expect(await screen.findByText("删除人设？")).toBeInTheDocument();
  expect(api.remove).not.toHaveBeenCalled();

  const confirm = screen.getByRole("alertdialog");
  fireEvent.click(within(confirm).getByRole("button", { name: "删除" }));

  await waitFor(() => expect(api.remove).toHaveBeenCalledWith("persona-9f2c1d"));
});

it("replaces the text-button bar with icon actions on the right", async () => {
  render(<PersonasSection />);
  await screen.findByText("错题陪练");
  const builtInCard = screen.getByText("启发式导师").closest("li")!;
  const mineCard = screen.getByText("错题陪练").closest("li")!;

  const expectIconButton = (card: HTMLElement, label: string) => {
    const button = within(card).getByRole("button", { name: label });
    // Icon only: no visible label text, and a 32px hit area.
    expect(button.textContent).toBe("");
    expect(button.querySelector("svg")).not.toBeNull();
    expect(button).toHaveClass("h-8", "w-8");
  };

  // Built-in: star + copy. Mine: star + edit + "⋯".
  expectIconButton(builtInCard, "设为默认");
  expectIconButton(builtInCard, "复制为我的");
  expect(
    within(builtInCard).queryByRole("button", { name: "编辑" }),
  ).not.toBeInTheDocument();
  expect(
    within(builtInCard).queryByRole("button", { name: "更多操作" }),
  ).not.toBeInTheDocument();

  expectIconButton(mineCard, "设为默认");
  expectIconButton(mineCard, "编辑");
  expectIconButton(mineCard, "更多操作");
  expect(
    within(mineCard).queryByRole("button", { name: "复制为我的" }),
  ).not.toBeInTheDocument();

  // The footer bar and its divider are gone.
  expect(builtInCard.querySelector("[class*='border-t']")).toBeNull();
  expect(mineCard.querySelector("[class*='border-t']")).toBeNull();
});

it("offers Copy and Delete in my persona's ⋯ menu", async () => {
  render(<PersonasSection />);
  await screen.findByText("错题陪练");
  const mineCard = screen.getByText("错题陪练").closest("li")!;

  fireEvent.click(within(mineCard).getByRole("button", { name: "更多操作" }));
  const menu = screen.getByRole("menu", { name: "更多操作" });
  expect(within(menu).getByRole("menuitem", { name: "复制" })).toBeInTheDocument();
  expect(within(menu).getByRole("menuitem", { name: "删除" })).toBeInTheDocument();
  // Opening the menu is an icon click, not a card click.
  expect(screen.queryByRole("dialog")).not.toBeInTheDocument();
  expect(api.detail).not.toHaveBeenCalled();
});

it("keeps the card body as the dialog trigger while icons act on their own", async () => {
  render(<PersonasSection />);
  await screen.findByText("启发式导师");
  const builtInCard = screen.getByText("启发式导师").closest("li")!;

  // A star click sets the default and must not open the viewer.
  fireEvent.click(within(builtInCard).getByRole("button", { name: "设为默认" }));
  await waitFor(() => expect(api.setDefault).toHaveBeenCalledWith("teacher"));
  expect(screen.queryByRole("dialog")).not.toBeInTheDocument();

  // The rest of the card still opens the read-only dialog.
  fireEvent.click(
    within(builtInCard).getByRole("button", { name: "查看人设: 启发式导师" }),
  );
  expect(await screen.findByRole("dialog")).toBeInTheDocument();
});

it("asks before throwing away an unsaved edit", async () => {
  render(<PersonasSection />);
  await screen.findByText("错题陪练");

  fireEvent.click(screen.getByRole("button", { name: "新建人设" }));
  fireEvent.change(screen.getByLabelText("名称"), { target: { value: "写了一半" } });
  fireEvent.click(screen.getByRole("button", { name: "取消" }));

  expect(await screen.findByText("放弃修改？")).toBeInTheDocument();
  fireEvent.click(screen.getByRole("button", { name: "继续编辑" }));
  expect(screen.getByRole("heading", { name: "新建人设" })).toBeInTheDocument();
});
