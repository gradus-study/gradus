// Modified by the Gradus project, 2026.

/**
 * API endpoints for settings sections stored outside the model catalog.
 *
 * Pages import their endpoint from here so paths stay consistent across callers.
 */
export const EXTENSION_ENDPOINTS = {
  ui: "/api/settings/ui",
  tools: "/api/settings/enabled-tools",
  workspace: "/api/settings/workspace",
  "document-parsing": "/api/settings/document-parsing",
  "chat-attachments": "/api/settings/chat-attachments",
  "chat-timeout": "/api/settings/chat-response-timeout",
  capabilities: "/api/capabilities/settings",
  network: "/api/settings/network",
} as const;

export type ExtensionKey = keyof typeof EXTENSION_ENDPOINTS;
