// MIT-licensed project file (not derived from DeepTutor sources).
// The diagram library boundary, plus reply-row fixtures.
import { vi } from "vitest";
import { jsonResponse, stubFetch } from "@/tests/helpers/boundary";

// The mermaid library measures a live layout (getBBox), which jsdom does not
// have, so the library itself is the boundary: the app's own Mermaid component
// runs for real over a stand-in that can draw late (or never) the way a real
// chart sometimes does.
const diagram = vi.hoisted(() => ({ delayMs: 0, stuck: false }));

export { diagram };

/**
 * The parts of a real mermaid drawing that reference each other by id: the
 * root's id scopes its <style>, and edges point at markers/defs by url(#…).
 */
function drawing(id: string, chart: string) {
  const label = chart.replace(/[&<>"]/g, (c) => `&#${c.charCodeAt(0)};`);
  return (
    `<svg id="${id}" data-testid="mermaid" aria-label="${label}" xmlns="http://www.w3.org/2000/svg">` +
    `<style>#${id}{font-size:16px}#${id} .node rect{fill:#faf9f7;stroke:#57534e}</style>` +
    `<defs><marker id="${id}_flowchart-v2-pointEnd" orient="auto"><path d="M0,0 L10,5 L0,10"></path></marker>` +
    `<linearGradient id="${id}-gradient"><stop offset="0%" stop-color="#faf9f7"></stop></linearGradient></defs>` +
    `<g class="node"><rect width="40" height="24"></rect></g>` +
    `<path class="edge" marker-end="url(#${id}_flowchart-v2-pointEnd)" d="M40,12 L80,12"></path></svg>`
  );
}

export const mermaidLibrary = {
  default: {
    initialize() {},
    async render(id: string, chart: string) {
      if (diagram.stuck) await new Promise(() => {});
      if (diagram.delayMs) await new Promise((resolve) => setTimeout(resolve, diagram.delayMs));
      return { svg: drawing(id, chart) };
    },
  },
};

export function setupReplyRow() {
  stubFetch(() => jsonResponse({ ui: { voice_autoplay: false } }));
}

export const messages = [
  { id: 1, role: "user" as const, content: "Question one", parentMessageId: null },
  { id: 2, role: "assistant" as const, content: "Answer one", parentMessageId: 1 },
];
