import { fireEvent, render, screen } from "@testing-library/react";
import { describe, expect, it, vi } from "vitest";

import KbFilesTab from "@/components/knowledge/KbFilesTab";

vi.mock("@/components/knowledge/KbDocumentList", () => ({
  default: ({
    onSelect,
  }: {
    onSelect: (file: {
      document_id: string;
      name: string;
      type: "file";
      size: number;
    }) => void;
  }) => (
    <button
      type="button"
      onClick={() =>
        onSelect({
          document_id: "doc-stable-1",
          name: "nested/notes.txt",
          type: "file",
          size: 42,
        })
      }
    >
      select synthetic file
    </button>
  ),
}));

vi.mock("@/components/knowledge/KbVisualCoverage", () => ({
  default: ({ documentId }: { documentId: string }) => (
    <div data-testid="visual-coverage">{documentId}</div>
  ),
}));

vi.mock("@/components/knowledge/KbFilePreview", () => ({
  default: ({
    source,
  }: {
    source: { id: string; url: string; extractedTextUrl: string } | null;
  }) => (
    <output data-testid="preview">
      {source
        ? `${source.id}|${source.url}|${source.extractedTextUrl}`
        : "no selection"}
    </output>
  ),
}));

describe("knowledge file preview identity", () => {
  it("uses the document id for preview and visual coverage requests", () => {
    render(
      <KbFilesTab
        kb={{
          name: "Synthetic KB",
          source: "user",
          read_only: false,
        }}
      />,
    );

    expect(screen.getByTestId("preview")).toHaveTextContent("no selection");
    fireEvent.click(screen.getByRole("button", { name: "select synthetic file" }));

    expect(screen.getByTestId("visual-coverage")).toHaveTextContent("doc-stable-1");
    expect(screen.getByTestId("preview")).toHaveTextContent(
      "Synthetic KB/doc-stable-1",
    );
    expect(screen.getByTestId("preview")).toHaveTextContent(
      "/documents/doc-stable-1/file",
    );
    expect(screen.getByTestId("preview")).toHaveTextContent(
      "/documents/doc-stable-1/preview-text",
    );
  });
});
