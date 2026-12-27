// MIT-licensed project file (not derived from DeepTutor sources).
// Diagram and syntax-highlighting boundaries, plus reply-row fixtures.
import { useEffect, useState } from "react";
import { vi } from "vitest";
import { jsonResponse, stubFetch } from "@/tests/helpers/boundary";

// Mermaid measures a live layout; a stub keeps the document test about the
// document, and can draw late (or never) the way a real chart sometimes does.
// The syntax highlighter is heavy and has its own tests.
const diagram = vi.hoisted(() => ({ delayMs: 0, stuck: false }));

export { diagram };

/** Mermaid's three states, on the same markers the real component publishes. */
function StubMermaid({ chart }: { chart: string }) {
  const [ready, setReady] = useState(!diagram.stuck && diagram.delayMs === 0);
  useEffect(() => {
    if (diagram.stuck || diagram.delayMs === 0) return;
    const timer = setTimeout(() => setReady(true), diagram.delayMs);
    return () => clearTimeout(timer);
  }, [chart]);
  if (!ready) return <div data-mermaid-state="loading">Rendering diagram...</div>;
  return (
    <div data-mermaid-state="ready">
      <MermaidShape chart={chart} />
    </div>
  );
}

/**
 * The parts of a real mermaid drawing that reference each other by id: the
 * root's id scopes its <style>, and edges point at markers/defs by url(#…).
 * (Real mermaid needs a live layout — getBBox — which jsdom does not have.)
 */
let stubChartSerial = 0;
function MermaidShape({ chart }: { chart: string }) {
  const [id] = useState(() => `mermaid-${++stubChartSerial}`);
  return (
    <svg id={id} data-testid="mermaid" aria-label={chart} xmlns="http://www.w3.org/2000/svg">
      <style>{`#${id}{font-size:16px}#${id} .node rect{fill:#faf9f7;stroke:#57534e}`}</style>
      <defs>
        <marker id={`${id}_flowchart-v2-pointEnd`} orient="auto">
          <path d="M0,0 L10,5 L0,10" />
        </marker>
        <linearGradient id={`${id}-gradient`}>
          <stop offset="0%" stopColor="#faf9f7" />
        </linearGradient>
      </defs>
      <g className="node">
        <rect width="40" height="24" />
      </g>
      <path className="edge" marker-end={`url(#${id}_flowchart-v2-pointEnd)`} d="M40,12 L80,12" />
    </svg>
  );
}

export const mermaidMock = {
  default: ({ chart }: { chart: string }) => <StubMermaid chart={chart} />,
};
export const richCodeMock = {
  default: ({ raw }: { raw: string }) => (
    <pre className="md-code-block">
      <code>{raw}</code>
    </pre>
  ),
};

export function setupReplyRow() {
  stubFetch(() => jsonResponse({ ui: { voice_autoplay: false } }));
}

export const messages = [
  { id: 1, role: "user" as const, content: "Question one", parentMessageId: null },
  { id: 2, role: "assistant" as const, content: "Answer one", parentMessageId: 1 },
];
