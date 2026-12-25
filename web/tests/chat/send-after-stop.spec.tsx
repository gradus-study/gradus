// MIT-licensed project file (not derived from DeepTutor sources).
import { act, renderHook } from "@testing-library/react";
import { expect, it, vi } from "vitest";

import { useSendAfterStop } from "@/features/chat/controllers/useSendAfterStop";

function open() {
  let settle!: (isFree: boolean) => void;
  const send = vi.fn();
  const hook = renderHook(({ conversation }) => useSendAfterStop({
    prepareSend: () => new Promise<boolean>((resolve) => (settle = resolve)),
    conversation,
    sendRef: { current: send },
  }), { initialProps: { conversation: 1 } });
  act(() => void hook.result.current.wait({ asMessage: true }));
  expect(hook.result.current.waiting).toBe(true);
  return { ...hook, send, settle: (isFree: boolean) => act(async () => settle(isFree)) };
}

it("sends once the other version has stopped", async () => {
  const { result, send, settle } = open();
  await settle(true);
  expect(send).toHaveBeenCalledExactlyOnceWith({ asMessage: true });
  expect(result.current.waiting).toBe(false);
});

it("sends nothing when it has not stopped", async () => {
  const { result, send, settle } = open();
  await settle(false);
  expect(send).not.toHaveBeenCalled();
  expect(result.current.waiting).toBe(false);
});

it("sends nothing in another conversation, nor after the page is gone", async () => {
  const other = open();
  other.rerender({ conversation: 2 });
  expect(other.result.current.waiting).toBe(false);
  await other.settle(true);
  expect(other.send).not.toHaveBeenCalled();

  const gone = open();
  gone.unmount();
  await gone.settle(true);
  expect(gone.send).not.toHaveBeenCalled();
});
