// Modified by the Gradus project, 2026.
export {
  connectLinkedFolder,
  createKnowledgeBase,
  deleteKnowledgeBase,
  getKnowledgeUploadPolicy,
  invalidateKnowledgeCaches,
  isKnowledgeBaseGone,
  listKnowledgeBases,
  listRagProviders,
  probeLinkedFolder,
  readErrorDetail,
  reindexKnowledgeBase,
  retryKnowledgeBase,
  setDefaultKnowledgeBase,
} from "./client";

export type {
  KnowledgeBaseSummary,
  KnowledgeTaskResponse,
  KnowledgeUploadPolicy,
  LinkedFolderProbe,
  RagProviderSummary,
} from "../model/types";
