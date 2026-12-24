import { afterEach, describe, expect, it, vi } from "vitest";

import { CHAT_SCROLL_CANCEL_EVENT, scrollToChatTurn } from "@/lib/chat-outline";

function rect(top: number): DOMRect {
  return {
    top,
    bottom: top + 10,
    left: 0,
    right: 100,
    width: 100,
    height: 10,
    x: 0,
    y: top,
    toJSON: () => ({}),
  } as DOMRect;
}

afterEach(() => {
  vi.unstubAllGlobals();
  document.body.innerHTML = "";
});

describe("scrollToChatTurn with virtualised rows", () => {
  it("re-measures after the smooth scroll so row estimates cannot leave the turn off screen", () => {
    const container = document.createElement("div");
    const target = document.createElement("div");
    target.dataset.turnKey = "m9";
    container.appendChild(target);
    document.body.appendChild(container);

    container.getBoundingClientRect = () => rect(0);
    let scrollTop = 0;
    Object.defineProperty(container, "scrollTop", {
      configurable: true,
      get: () => scrollTop,
      set: (value: number) => {
        scrollTop = value;
      },
    });
    // The first measurement sees the estimated 1000px offset. Once the row
    // has been rendered by content-visibility, its real offset is 1240px.
    let targetTop = 1000;
    target.getBoundingClientRect = () => rect(targetTop - scrollTop);

    const behaviors: ScrollBehavior[] = [];
    const scrollTo = vi.fn((options: ScrollToOptions) => {
      behaviors.push(options.behavior ?? "auto");
      scrollTop = Number(options.top ?? 0);
    });
    Object.defineProperty(container, "scrollTo", {
      configurable: true,
      value: scrollTo,
    });

    const frames: FrameRequestCallback[] = [];
    vi.stubGlobal("requestAnimationFrame", (callback: FrameRequestCallback) => {
      frames.push(callback);
      return frames.length;
    });
    const flush = (count: number) => {
      for (let index = 0; index < count; index += 1) {
        const pending = frames.splice(0);
        pending.forEach((callback) => callback(0));
      }
    };

    expect(scrollToChatTurn(container, "m9", { topOffset: 0 })).toBe(true);
    expect(scrollTop).toBe(1000);
    expect(behaviors).toEqual(["smooth"]);

    targetTop = 1240;
    flush(10);

    expect(scrollTop).toBe(1240);
    expect(scrollTo).toHaveBeenCalledTimes(2);
    expect(behaviors).toEqual(["smooth", "auto"]);
  });

  it("stops correcting when the app re-pins the scroll position", () => {
    const container = document.createElement("div");
    const target = document.createElement("div");
    target.dataset.turnKey = "m9";
    container.appendChild(target);
    document.body.appendChild(container);

    container.getBoundingClientRect = () => rect(0);
    let scrollTop = 0;
    Object.defineProperty(container, "scrollTop", {
      configurable: true,
      get: () => scrollTop,
      set: (value: number) => {
        scrollTop = value;
      },
    });
    target.getBoundingClientRect = () => rect(1000 - scrollTop);
    const scrollTo = vi.fn((options: ScrollToOptions) => {
      scrollTop = Number(options.top ?? 0);
    });
    Object.defineProperty(container, "scrollTo", {
      configurable: true,
      value: scrollTo,
    });

    const frames: FrameRequestCallback[] = [];
    vi.stubGlobal("requestAnimationFrame", (callback: FrameRequestCallback) => {
      frames.push(callback);
      return frames.length;
    });

    expect(scrollToChatTurn(container, "m9", { topOffset: 0 })).toBe(true);
    container.dispatchEvent(new CustomEvent(CHAT_SCROLL_CANCEL_EVENT));
    const pending = frames.splice(0);
    pending.forEach((callback) => callback(0));

    expect(scrollTo).toHaveBeenCalledTimes(1);
    expect(scrollTop).toBe(1000);
  });
});

describe("scrollToChatTurn yields to the reader", () => {
  function setup() {
    const container = document.createElement("div");
    const target = document.createElement("div");
    target.dataset.turnKey = "m9";
    container.appendChild(target);
    document.body.appendChild(container);

    container.getBoundingClientRect = () => rect(0);
    let scrollTop = 0;
    Object.defineProperty(container, "scrollTop", {
      configurable: true,
      get: () => scrollTop,
      set: (value: number) => {
        scrollTop = value;
      },
    });
    let targetTop = 1000;
    target.getBoundingClientRect = () => rect(targetTop - scrollTop);

    const scrollTo = vi.fn((options: ScrollToOptions) => {
      scrollTop = Number(options.top ?? 0);
    });
    Object.defineProperty(container, "scrollTo", {
      configurable: true,
      value: scrollTo,
    });

    const frames: FrameRequestCallback[] = [];
    vi.stubGlobal("requestAnimationFrame", (callback: FrameRequestCallback) => {
      frames.push(callback);
      return frames.length;
    });
    const flush = (count: number) => {
      for (let index = 0; index < count; index += 1) {
        const pending = frames.splice(0);
        pending.forEach((callback) => callback(0));
      }
    };
    const dragTo = (top: number) => {
      scrollTop = top;
      container.dispatchEvent(new Event("scroll"));
    };

    return {
      container,
      scrollTo,
      flush,
      dragTo,
      setTargetTop: (top: number) => {
        targetTop = top;
      },
    };
  }

  it("stops correcting when a navigation key takes over the scroll", () => {
    const { container, scrollTo, flush, setTargetTop } = setup();

    expect(scrollToChatTurn(container, "m9", { topOffset: 0 })).toBe(true);
    expect(scrollTo).toHaveBeenCalledTimes(1);

    // The row's real height only lands after the smooth scroll begins; if the
    // loop keeps running it would snap to 1240.
    setTargetTop(1240);
    window.dispatchEvent(
      new KeyboardEvent("keydown", { key: "PageDown", bubbles: true }),
    );
    flush(10);

    expect(scrollTo).toHaveBeenCalledTimes(1);
  });

  it("stops correcting when a scrollbar drag moves the transcript", () => {
    const { container, scrollTo, flush, dragTo, setTargetTop } = setup();

    expect(scrollToChatTurn(container, "m9", { topOffset: 0 })).toBe(true);
    expect(scrollTo).toHaveBeenCalledTimes(1);

    setTargetTop(1240);
    dragTo(600);
    flush(10);

    expect(scrollTo).toHaveBeenCalledTimes(1);
  });

  it("ignores ordinary key presses while the correction is settling", () => {
    const { container, scrollTo, flush, setTargetTop } = setup();

    expect(scrollToChatTurn(container, "m9", { topOffset: 0 })).toBe(true);
    setTargetTop(1240);
    window.dispatchEvent(
      new KeyboardEvent("keydown", { key: "a", bubbles: true }),
    );
    flush(10);

    expect(scrollTo).toHaveBeenCalledTimes(2);
  });
});

describe("scrollToChatTurn anchors on transcript rows", () => {
  function transcriptRow(key: string, role: "user" | "assistant") {
    const row = document.createElement("div");
    row.className = "w-full dt-chat-row";
    row.dataset.chatRow = "virtual";
    row.dataset.chatMessageRole = role;
    row.dataset.turnKey = key;
    const bubble = document.createElement("div");
    bubble.dataset.turnBubble = "true";
    // A child of a content-visibility:auto row that has never rendered has no
    // layout box, so its rect is zero until the row itself becomes visible.
    bubble.getBoundingClientRect = () => rect(0);
    row.appendChild(bubble);
    return { row, bubble };
  }

  it.each(["user", "assistant"] as const)(
    "uses the dt-chat-row rect for a %s turn",
    (role) => {
      const container = document.createElement("div");
      const { row } = transcriptRow("m7", role);
      container.appendChild(row);
      document.body.appendChild(container);

      let scrollTop = 0;
      Object.defineProperty(container, "scrollTop", {
        configurable: true,
        get: () => scrollTop,
        set: (value: number) => {
          scrollTop = value;
        },
      });
      container.getBoundingClientRect = () => rect(0);
      row.getBoundingClientRect = () => rect(1000 - scrollTop);

      const scrollTo = vi.fn((options: ScrollToOptions) => {
        scrollTop = Number(options.top ?? 0);
      });
      Object.defineProperty(container, "scrollTo", {
        configurable: true,
        value: scrollTo,
      });
      vi.stubGlobal("requestAnimationFrame", () => 1);

      expect(scrollToChatTurn(container, "m7", { topOffset: 0 })).toBe(true);
      expect(scrollTop).toBe(1000);
      expect(scrollTo).toHaveBeenCalledTimes(1);
    },
  );
});
