// MIT-licensed project file (not derived from DeepTutor sources).
// An open page moves to a newly deployed build by itself.
import { act, cleanup, fireEvent, render, screen } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import { useFreshPage, type FreshPageOptions } from "@/features/chat/controllers/useFreshPage";
import { newerBuild, reloadForBuild, reportPageRefused } from "@/lib/page-build";

vi.mock("@/lib/page-build", async (importOriginal) => {
  const actual = await importOriginal<typeof import("@/lib/page-build")>();
  return { ...actual, newerBuild: vi.fn(() => actual.newerBuild("old")) };
});

const reload = vi.fn();
let served = "new";
let hidden = false;

const told = vi.fn();
const S1 = { key: "s1", saved: true, isStreaming: false, sendFailed: false };
type PageProps = Partial<FreshPageOptions> & { children?: React.ReactNode };
function Page({ children, ...props }: PageProps) {
  const { messageSent } = useFreshPage({
    conversation: S1,
    isBusy: () => false,
    atEnd: true,
    refusedMessageSaved: true,
    onOutdated: told,
    ...props,
  });
  return (
    <>
      <nav data-app-sidebar>
        <button>Conversation 2</button>
        <input aria-label="Title" />
      </nav>
      <main>
        {children}
        <p>An answer</p>
        <button>Learning mode</button>
        <iframe title="Animation" />
        <div data-main-composer>
          <textarea aria-label="Message" />
          <button data-send-message onClick={messageSent}>Send</button>
        </div>
      </main>
    </>
  );
}

const pass = (ms: number) => act(async () => void (await vi.advanceTimersByTimeAsync(ms)));
async function look(away: boolean) {
  hidden = away;
  await act(async () => void document.dispatchEvent(new Event("visibilitychange")));
}

beforeEach(() => {
  vi.useFakeTimers();
  sessionStorage.clear();
  served = "new";
  hidden = false;
  reload.mockClear();
  told.mockClear();
  vi.stubGlobal("fetch", async () => Response.json({ build: served }));
  vi.spyOn(document, "hidden", "get").mockImplementation(() => hidden);
  vi.stubGlobal("location", { ...window.location, reload });
});
afterEach(() => {
  cleanup();
  vi.useRealTimers();
  vi.unstubAllGlobals();
  vi.restoreAllMocks();
});

describe("a newly deployed build", () => {
  it("is loaded once the tab has been in the background for a moment", async () => {
    render(<Page />);
    await look(true);
    await pass(5_000);
    expect(reload).not.toHaveBeenCalled();
    await pass(10_000);
    expect(reload).toHaveBeenCalledTimes(1);
  });

  it("does not interrupt a learner who is looking, or who left mid-reply", async () => {
    const { rerender } = render(<Page />);
    await look(false);
    await pass(60_000);
    rerender(<Page atEnd={false} />);
    await look(true);
    await pass(60_000);
    expect(reload).not.toHaveBeenCalled();
    // However long it lasts: the place in the transcript would be lost.
    await pass(60 * 60_000);
    expect(reload).not.toHaveBeenCalled();
  });

  it.each([
    ["something is running", { isBusy: () => true }],
    ["another editor has text", { children: <textarea defaultValue="edited question" /> }],
    [
      "an answer is being typed in the transcript",
      { children: <div data-chat-scroll-root><input defaultValue="x = 2" /></div> },
    ],
    ["something is recording", { children: <i data-keep-page /> }],
  ])("waits while %s", async (_, props) => {
    const { rerender } = render(<Page {...props} />);
    await look(true);
    await pass(60 * 60_000);
    expect(reload).not.toHaveBeenCalled();
    rerender(<Page isBusy={() => false}>{null}</Page>);
    await pass(5_000);
    expect(reload).toHaveBeenCalledTimes(1);
  });

  it("does not wait for the composer, which saves its own draft, or the reader's page field", async () => {
    render(
      <Page>
        <div data-main-composer>
          <textarea defaultValue="restored draft" />
        </div>
        <input aria-label="Page" defaultValue="40" />
      </Page>,
    );
    await look(true);
    await pass(20_000);
    expect(reload).toHaveBeenCalledTimes(1);
  });

  it("is not loaded again when the reload brought the old page back", async () => {
    render(<Page />);
    await look(true);
    await pass(20_000);
    cleanup();
    render(<Page />);
    await look(true);
    await pass(20_000);
    expect(reload).toHaveBeenCalledTimes(1);
  });

  it("is not seen in the same build, an unknown answer or a failed request", async () => {
    served = "old";
    expect(await newerBuild()).toBeNull();
    vi.stubGlobal("fetch", async () => new Response("<html>"));
    expect(await newerBuild()).toBeNull();
    vi.stubGlobal("fetch", async () => Promise.reject(new TypeError("redirected to login")));
    expect(await newerBuild()).toBeNull();
  });
});

const click = (name: string) => fireEvent.click(screen.getByRole("button", { name }));
const write = (label = "Message") =>
  fireEvent.input(screen.getByLabelText(label), { target: { value: "why?" } });

describe("a page the learner has touched", () => {
  async function leave() {
    await look(true);
    await pass(60_000);
  }

  it.each<[string, () => unknown]>([
    ["chose something", () => click("Learning mode")],
    ["wrote a message", () => write()],
    ["is renaming a conversation", () => write("Title")],
    [
      "picked with the arrow keys",
      () => fireEvent.keyDown(screen.getByRole("button", { name: "Learning mode" }), { key: "ArrowDown" }),
    ],
    [
      "used an animation, whose events stay in its frame",
      () => {
        screen.getByTitle("Animation").focus();
        fireEvent.blur(window);
      },
    ],
  ])("stays when the learner %s", async (_, touch) => {
    render(<Page />);
    touch();
    await leave();
    expect(reload).not.toHaveBeenCalled();
  });

  it("does not count scrolling or switching tabs", async () => {
    render(<Page />);
    const text = screen.getByText("An answer");
    fireEvent.wheel(text);
    fireEvent.touchMove(text);
    fireEvent.scroll(text);
    fireEvent.pointerDown(text);
    for (const key of ["PageDown", "ArrowUp", " ", "Alt", "Tab"]) fireEvent.keyDown(text, { key });
    fireEvent.keyDown(text, { key: "l", ctrlKey: true });
    await leave();
    expect(reload).toHaveBeenCalledTimes(1);
  });

  it("starts over when another conversation is opened", async () => {
    const { rerender } = render(<Page />);
    click("Learning mode");
    click("Conversation 2");
    rerender(<Page conversation={{ ...S1, key: "s2" }} />);
    await leave();
    expect(reload).toHaveBeenCalledTimes(1);
  });

  it("stays when the choice itself made the new draft, or the server only saved it", async () => {
    const draft = { ...S1, key: "draft_1", saved: false };
    const { rerender } = render(<Page conversation={draft} />);
    click("Learning mode");
    rerender(<Page conversation={{ ...draft, key: "draft_2" }} />);
    rerender(<Page conversation={{ ...S1, boundFromKey: "draft_2" }} />);
    await leave();
    expect(reload).not.toHaveBeenCalled();
  });

  it("starts over when a message is sent, not when sending failed", async () => {
    const { rerender } = render(<Page />);
    click("Learning mode");
    click("Send");
    rerender(<Page conversation={{ ...S1, isStreaming: true }} />);
    rerender(<Page conversation={{ ...S1, sendFailed: true }} />);
    await leave();
    expect(reload).not.toHaveBeenCalled();
    await look(false);
    click("Send");
    rerender(<Page conversation={{ ...S1, isStreaming: true }} />);
    rerender(<Page />);
    await leave();
    expect(reload).toHaveBeenCalledTimes(1);
  });

  it("stays when a turn starts without the composer, as a queued message or a retry does", async () => {
    const { rerender } = render(<Page />);
    click("Learning mode");
    rerender(<Page conversation={{ ...S1, isStreaming: true }} />);
    rerender(<Page />);
    await leave();
    expect(reload).not.toHaveBeenCalled();
  });

  it("stays when something was chosen while the reply was written", async () => {
    const { rerender } = render(<Page conversation={{ ...S1, isStreaming: true }} />);
    click("Learning mode");
    rerender(<Page />);
    await leave();
    expect(reload).not.toHaveBeenCalled();
  });
});

describe("servers that offer different builds in turn", () => {
  const MINUTE = 60_000;

  it("reload a page at most once in ten minutes, and once for each build", () => {
    expect(reloadForBuild("b", 100 * MINUTE)).toBe(true);
    expect(reloadForBuild("a", 105 * MINUTE)).toBe(false);
    expect(reloadForBuild("a", 111 * MINUTE)).toBe(true);
    expect(reloadForBuild("b", 200 * MINUTE)).toBe(false);
    expect(reloadForBuild("a", 300 * MINUTE)).toBe(false);
    expect(reloadForBuild("c", 400 * MINUTE)).toBe(true);
  });
});

describe("a part of the old build that the server no longer has", () => {
  async function loseScript(src = "/_next/static/chunks/1.js") {
    const script = document.createElement("script");
    script.type = "text/plain";
    script.src = src;
    document.head.append(script);
    await act(async () => void script.dispatchEvent(new Event("error")));
    await pass(0);
    script.remove();
  }

  it("reloads right away", async () => {
    render(<Page />);
    await loseScript();
    expect(reload).toHaveBeenCalledTimes(1);
  });

  it("tells the learner, once, when something would be lost", async () => {
    const { rerender } = render(<Page isBusy={() => true} />);
    await loseScript();
    rerender(<Page />);
    click("Learning mode");
    await loseScript();
    await pass(30_000);
    expect(reload).not.toHaveBeenCalled();
    expect(told).toHaveBeenCalledTimes(1);
  });

  it("tells the learner when a reload just brought the old build back", async () => {
    render(<Page />);
    await loseScript();
    await loseScript();
    expect(reload).toHaveBeenCalledTimes(1);
    expect(told).toHaveBeenCalledTimes(1);
  });

  it.each([
    ["reloads an untouched page", false],
    ["tells the learner on a touched page", true],
  ])("%s that the missing part took down", async (_, touched) => {
    render(<Page />);
    if (touched) click("Learning mode");
    const lost = loseScript();
    cleanup();
    await lost;
    expect(reload).toHaveBeenCalledTimes(touched ? 0 : 1);
    expect(told).toHaveBeenCalledTimes(touched ? 1 : 0);
  });

  it("changes nothing in the same build or for other scripts", async () => {
    render(<Page />);
    await loseScript("https://example.org/a.js");
    served = "old";
    await loseScript();
    expect(reload).not.toHaveBeenCalled();
  });
});

describe("a refused protocol", () => {
  const refuse = () => act(async () => void expect(reportPageRefused()).toBe(true));

  it("reloads once the unsent message is saved, without a notice", async () => {
    const { rerender } = render(<Page refusedMessageSaved={null} />);
    await refuse();
    expect(reload).not.toHaveBeenCalled();
    rerender(<Page refusedMessageSaved />);
    expect(reload).toHaveBeenCalledTimes(1);
    expect(told).not.toHaveBeenCalled();
  });

  it.each([
    ["reloads when the learner only wrote and sent it", false],
    ["tells the learner when a choice was made before it", true],
  ])("%s", async (_, chose) => {
    const { rerender } = render(<Page />);
    if (chose) click("Learning mode");
    write();
    click("Send");
    rerender(<Page conversation={{ ...S1, isStreaming: true }} refusedMessageSaved={null} />);
    await refuse();
    rerender(<Page conversation={{ ...S1, sendFailed: true }} />);
    expect(reload).toHaveBeenCalledTimes(chose ? 0 : 1);
    expect(told).toHaveBeenCalledTimes(chose ? 1 : 0);
  });

  it("tells the learner when the message would be lost", async () => {
    render(<Page refusedMessageSaved={false} />);
    await refuse();
    await refuse();
    expect(reload).not.toHaveBeenCalled();
    expect(told).toHaveBeenCalledTimes(1);
  });

  it("tells the learner when a reload did not help", async () => {
    render(<Page />);
    await refuse();
    cleanup();
    render(<Page />);
    await refuse();
    expect(reload).toHaveBeenCalledTimes(1);
    expect(told).toHaveBeenCalledTimes(1);
  });
});
