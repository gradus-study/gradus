// Modified by the Gradus project, 2026.
// SPDX-License-Identifier: Apache-2.0
// Derived from DeepTutor: web/lib/visualize-types.ts.
import type { StreamEvent } from "./protocol";

export interface VisualRenderer {
  id: string;
  version: string;
  target: "native" | "iframe" | "artifact";
  native_renderer: string;
  entry_url: string;
}

export interface VisualPayload {
  format: string;
  data: unknown;
}

export interface VisualPresentation {
  title: string;
  description: string;
  alt_text: string;
  aspect_ratio: string;
}

/** A visualisation that a retired capability made; only old conversations have one. */
export interface SavedVisual {
  schema_version: string;
  response: string;
  render_type: string;
  renderer: VisualRenderer;
  payload: VisualPayload;
  presentation: VisualPresentation;
  interaction: { events: string[] };
  fallback: Record<string, unknown>;
  code: { language: string; content: string };
  analysis: {
    render_type: string;
    description: string;
    data_description: string;
    chart_type: string;
    visual_elements: string[];
    rationale: string;
    engine?: string;
    requested_type?: string;
  };
  review: {
    optimized_code: string;
    changed: boolean;
    review_notes: string;
  };
}

function record(value: unknown): Record<string, unknown> {
  return value && typeof value === "object"
    ? (value as Record<string, unknown>)
    : {};
}

function serializePayload(value: unknown): string {
  if (typeof value === "string") return value;
  try {
    return JSON.stringify(value, null, 2) ?? "";
  } catch {
    return String(value ?? "");
  }
}

export function readVisual(
  resultMetadata: Record<string, unknown> | undefined,
): SavedVisual | null {
  if (!resultMetadata) return null;
  const renderType = String(resultMetadata.render_type ?? "").trim();
  if (!renderType) return null;

  const rendererRaw = record(resultMetadata.renderer);
  const payloadRaw = record(resultMetadata.payload);
  const codeRaw = record(resultMetadata.code);
  const analysisRaw = record(resultMetadata.analysis);
  const reviewRaw = record(resultMetadata.review);
  const presentationRaw = record(resultMetadata.presentation);
  const interactionRaw = record(resultMetadata.interaction);

  // v1 envelope is canonical. `code` remains a compatibility source for old
  // saved sessions and Book blocks created before the canvas protocol.
  const payloadData = Object.prototype.hasOwnProperty.call(payloadRaw, "data")
    ? payloadRaw.data
    : codeRaw.content;
  const content = serializePayload(payloadData);
  if (!content.trim()) return null;

  const inferredRenderer =
    renderType === "svg" ||
    renderType === "mermaid" ||
    renderType === "mindmap" ||
    renderType === "chartjs" ||
    renderType === "html" ||
    renderType === "geogebra"
      ? renderType === "mindmap"
        ? "mermaid"
        : renderType
      : "";

  return {
    schema_version: String(
      resultMetadata.schema_version ?? "deeptutor.visualization/legacy",
    ),
    response: String(resultMetadata.response ?? ""),
    render_type: renderType,
    renderer: {
      id: String(rendererRaw.id ?? renderType),
      version: String(rendererRaw.version ?? "1.0.0"),
      target: (rendererRaw.target === "iframe"
        ? "iframe"
        : rendererRaw.target === "artifact"
          ? "artifact"
          : "native") as VisualRenderer["target"],
      native_renderer: String(rendererRaw.native_renderer ?? inferredRenderer),
      entry_url: String(rendererRaw.entry_url ?? ""),
    },
    payload: {
      format: String(payloadRaw.format ?? codeRaw.language ?? "text/plain"),
      data: payloadData,
    },
    presentation: {
      title: String(presentationRaw.title ?? ""),
      description: String(
        presentationRaw.description ?? analysisRaw.description ?? "",
      ),
      alt_text: String(presentationRaw.alt_text ?? ""),
      aspect_ratio: String(presentationRaw.aspect_ratio ?? ""),
    },
    interaction: {
      events: Array.isArray(interactionRaw.events)
        ? interactionRaw.events.map(String)
        : [],
    },
    fallback: record(resultMetadata.fallback),
    code: {
      language: String(codeRaw.language ?? "text"),
      content,
    },
    analysis: {
      render_type: String(analysisRaw.render_type ?? renderType),
      description: String(analysisRaw.description ?? ""),
      data_description: String(analysisRaw.data_description ?? ""),
      chart_type: String(analysisRaw.chart_type ?? ""),
      visual_elements: Array.isArray(analysisRaw.visual_elements)
        ? analysisRaw.visual_elements.map(String)
        : [],
      rationale: String(analysisRaw.rationale ?? ""),
      engine: analysisRaw.engine ? String(analysisRaw.engine) : undefined,
      requested_type: analysisRaw.requested_type
        ? String(analysisRaw.requested_type)
        : undefined,
    },
    review: {
      optimized_code: String(reviewRaw.optimized_code ?? ""),
      changed: Boolean(reviewRaw.changed),
      review_notes: String(reviewRaw.review_notes ?? ""),
    },
  };
}

export function visualOf({ capability, events }: {
  capability?: string; events?: StreamEvent[];
}): SavedVisual | null {
  if (capability !== "visualize") return null;
  return readVisual(events?.find(({ type }) => type === "result")?.metadata);
}
