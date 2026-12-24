// Modified by the Gradus project, 2026.
export {
  addGitHubSource,
  linkFolder,
  listGitHubSources,
  listLinkedFolders,
  removeGitHubSource,
  syncGitHubSources,
  syncLinkedFolder,
  unlinkFolder,
} from "./client";

export type {
  AddGitHubSourcePayload,
  GitHubSource,
  GitHubSyncResult,
  LinkedFolderInfo,
} from "../model/types";
