"use client";
// Modified by the Gradus project, 2026.

import { knowledgeBaseRef } from "@/lib/knowledge-helpers";
import { useEffect, useMemo, useState } from "react";
import { knowledgeBaseFilePath, knowledgeBaseFilePreviewTextPath } from "@/features/knowledge/api/client";
import { type KnowledgeBaseFile } from "@/features/knowledge/model/types";
import type { KnowledgeBase } from "@/lib/knowledge-helpers";
import type { TaskState } from "@/hooks/useKnowledgeProgress";
import type { FilePreviewSource } from "@/components/chat/preview/previewerFor";
import { useCollapsiblePanel } from "@/hooks/useCollapsiblePanel";
import KbDocumentList from "./KbDocumentList";
import KbFilePreview from "./KbFilePreview";
import KbVisualCoverage from "./KbVisualCoverage";

interface KbFilesTabProps {
  kb: KnowledgeBase;
  task?: TaskState;
}

/**
 * Master-detail view for the "Files" tab: list of raw documents on the
 * left, inline preview pane on the right. Both the parent KB list (in
 * `/knowledge-bases`) and this file list can be collapsed to icon-only strips
 * to reclaim horizontal space for the actual preview content.
 */
export default function KbFilesTab({ kb, task }: KbFilesTabProps) {
  const kbRef = knowledgeBaseRef(kb);
  const [selectedFile, setSelectedFile] = useState<KnowledgeBaseFile | null>(
    null,
  );
  const fileListPanel = useCollapsiblePanel("knowledge-file-list");

  // Bump refreshKey when the active create/upload task settles so newly
  // indexed files appear automatically.
  const taskExecuting = task?.executing === true;
  const [refreshKey, setRefreshKey] = useState(0);
  useEffect(() => {
    if (!taskExecuting) {
      // eslint-disable-next-line react-hooks/set-state-in-effect
      setRefreshKey((n) => n + 1);
    }
  }, [taskExecuting]);

  const previewSource = useMemo<FilePreviewSource | null>(() => {
    if (!selectedFile?.document_id) return null;
    return {
      filename: selectedFile.name,
      mimeType: selectedFile.mime_type ?? undefined,
      url: knowledgeBaseFilePath(kbRef, selectedFile.document_id),
      extractedTextUrl: knowledgeBaseFilePreviewTextPath(
        kbRef,
        selectedFile.document_id,
      ),
      size: selectedFile.size,
      id: `${kbRef}/${selectedFile.document_id}`,
    };
  }, [kbRef, selectedFile]);

  return (
    <div className="flex h-full min-h-0">
      <KbDocumentList
        kbName={kbRef}
        refreshKey={refreshKey}
        selectedFile={selectedFile?.document_id ?? null}
        onSelect={setSelectedFile}
        collapsed={fileListPanel.collapsed}
        onToggleCollapsed={fileListPanel.toggle}
        readOnly={Boolean(kb.read_only)}
      />
      <div className="flex min-h-0 min-w-0 flex-1 flex-col">
        {selectedFile?.document_id && (
          <KbVisualCoverage
            key={`${kbRef}/${selectedFile.document_id}`}
            kbName={kbRef}
            documentId={selectedFile.document_id}
            revision={refreshKey}
          />
        )}
        <KbFilePreview
          source={previewSource}
          fileListCollapsed={fileListPanel.collapsed}
          onToggleFileList={fileListPanel.toggle}
        />
      </div>
    </div>
  );
}
