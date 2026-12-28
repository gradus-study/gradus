// MIT-licensed project file (not derived from DeepTutor sources).
// Old conversation visuals remain viewable after the canvas protocol changed.
import assert from "node:assert/strict";
import { test } from "node:test";

import { visualOf } from "../../core/turn/saved-visual";
import type { StreamEvent } from "../../core/turn/protocol";

const result = (metadata: Record<string, unknown>): StreamEvent =>
  ({ type: "result", content: "", metadata }) as StreamEvent;

test("a saved SVG made before the payload envelope still opens from its old code field", () => {
  const visual = visualOf({
    capability: "visualize",
    events: [result({
      render_type: "svg",
      code: { language: "image/svg+xml", content: "<svg><circle r=\"4\" /></svg>" },
      analysis: { description: "A circle" },
    })],
  });

  assert.equal(visual?.renderer.native_renderer, "svg");
  assert.equal(visual?.payload.data, "<svg><circle r=\"4\" /></svg>");
  assert.equal(visual?.payload.format, "image/svg+xml");
  assert.equal(visual?.presentation.description, "A circle");
});

test("a result without displayable content does not leave an empty visual card", () => {
  assert.equal(visualOf({ capability: "visualize", events: [result({
    render_type: "chartjs", code: { content: "" },
  })] }), null);
  assert.equal(visualOf({ capability: "chat", events: [result({ render_type: "svg", code: {
    content: "<svg />",
  } })] }), null);
});

test("a saved visual with only a render type is ignored", () => {
  assert.doesNotThrow(() => {
    assert.equal(visualOf({
      capability: "visualize",
      events: [result({ render_type: "chartjs" })],
    }), null);
  });
});
