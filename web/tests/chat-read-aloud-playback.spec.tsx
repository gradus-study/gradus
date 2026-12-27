// Modified by the Gradus project, 2026.
import { act, render, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, beforeEach, expect, it, vi } from "vitest";
import { PlayAudioButton } from "@/features/chat/messages/ChatMessageList";
import { apiFetch } from "@/core/http/client";
import { initI18n } from "@/i18n/init";
import { recordToasts } from "./helpers/toasts";

vi.mock("@/core/http/client", async (original) => ({
  ...(await original<typeof import("@/core/http/client")>()),
  apiFetch: vi.fn(),
}));
initI18n("en");
/** The answer of the next speech request; the learner's settings leave autoplay off. */
let speak: () => Promise<Response>;
beforeEach(() => {
  speak = () => new Promise(() => {});
  vi.mocked(apiFetch).mockImplementation((url) =>
    new URL(String(url), "http://localhost").pathname === "/api/settings"
      ? Promise.resolve(Response.json({ ui: { voice_autoplay: false } }))
      : speak(),
  );
});
const instances: FakeAudio[] = [];
class FakeAudio {
  src = "";
  pause = vi.fn();
  play = vi.fn().mockResolvedValue(undefined);
  load = vi.fn();
  onended: (() => void) | null = null;
  onerror: (() => void) | null = null;
  constructor(src?: string) {
    this.src = src ?? "";
    instances.push(this);
  }
}
function installAudio() {
  vi.stubGlobal("Audio", FakeAudio);
  Object.defineProperty(URL, "createObjectURL", { configurable: true, value: vi.fn(() => "blob:test") });
  Object.defineProperty(URL, "revokeObjectURL", { configurable: true, value: vi.fn() });
}
afterEach(() => { vi.unstubAllGlobals(); instances.length = 0; });

it("switches between reply buttons without overlapping speech or a first-click prompt", async () => {
  installAudio();
  speak = async () => ({ ok: true, blob: async () => new Blob(["audio"]) } as Response);
  render(<><PlayAudioButton content="First" autoPlayFresh={false} /><PlayAudioButton content="Second" autoPlayFresh={false} /></>);
  const user = userEvent.setup();
  await user.click(screen.getAllByRole("button", { name: "Play aloud" })[0]);
  expect(await screen.findByRole("button", { name: "Stop" })).toBeVisible();
  await user.click(screen.getByRole("button", { name: "Play aloud" }));
  expect(instances).toHaveLength(2);
  expect(instances[0].pause).toHaveBeenCalled();
  expect(instances[1].pause).not.toHaveBeenCalled();
  expect(screen.getAllByRole("button", { name: "Stop" })).toHaveLength(1);
  expect(screen.queryByText(/Automatically read/)).toBeNull();
});

it("unlocks the audio element during the click before speech synthesis resolves", async () => {
  installAudio();
  let resolveFetch!: (resp: Response) => void;
  const fetchBody = new Promise<Response>((yes) => { resolveFetch = yes; });
  speak = () => fetchBody;
  render(<PlayAudioButton content="First" autoPlayFresh={false} />);
  const user = userEvent.setup();
  await user.click(screen.getByRole("button", { name: "Play aloud" }));

  expect(instances).toHaveLength(1);
  expect(instances[0].play).toHaveBeenCalledTimes(1);
  expect(instances[0].src).toContain("data:audio/wav");
  const bytes = Uint8Array.from(atob(instances[0].src.split(",")[1]), (c) => c.charCodeAt(0));
  const wav = new DataView(bytes.buffer);
  expect(wav.getUint32(40, true)).toBeGreaterThan(0);
  expect(bytes.length).toBe(44 + wav.getUint32(40, true));
  expect(URL.createObjectURL).not.toHaveBeenCalled();

  await act(async () => {
    resolveFetch({ ok: true, blob: async () => new Blob(["audio"]) } as Response);
  });

  expect(await screen.findByRole("button", { name: "Stop" })).toBeVisible();
  expect(instances).toHaveLength(1);
  expect(instances[0].load).toHaveBeenCalled();
  expect(instances[0].play).toHaveBeenCalledTimes(2);
  expect(instances[0].src).toBe("blob:test");
});

it("does not play a late response body after leaving the chat", async () => {
  installAudio();
  let resolve!: (blob: Blob) => void;
  const body = new Promise<Blob>((yes) => { resolve = yes; });
  speak = async () => ({ ok: true, blob: () => body } as Response);
  const { unmount } = render(<PlayAudioButton content="First" autoPlayFresh={false} />);
  await userEvent.setup().click(screen.getByRole("button", { name: "Play aloud" }));
  unmount();
  await act(async () => { resolve(new Blob(["audio"])); });
  expect(instances).toHaveLength(1);
  expect(instances[0].pause).toHaveBeenCalled();
  expect(URL.createObjectURL).not.toHaveBeenCalled();
});

it("does not show a late speech error after playback is cancelled", async () => {
  installAudio();
  let resolve!: (body: { detail: string }) => void;
  const body = new Promise<{ detail: string }>((yes) => { resolve = yes; });
  const toasts = recordToasts();
  speak = async () => ({
    ok: false,
    status: 504,
    json: () => body,
  } as Response);
  render(<PlayAudioButton content="First" autoPlayFresh={false} />);
  const user = userEvent.setup();
  const button = screen.getByRole("button", { name: "Play aloud" });
  await user.click(button);
  await user.click(button);
  await act(async () => { resolve({ detail: "Speech synthesis timed out." }); });
  expect(toasts.messages()).toEqual([]);
});
