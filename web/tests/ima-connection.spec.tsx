// MIT-licensed project file (not derived from DeepTutor sources).
import React from "react";
import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import { afterEach, beforeEach, expect, it, vi } from "vitest";

import CreateKbModal from "@/components/knowledge/CreateKbModal";
import { initI18n } from "@/i18n/init";
import { DEFAULT_UPLOAD_POLICY } from "@/lib/knowledge-helpers";
import { jsonResponse, stubFetch } from "@/tests/helpers/boundary";

initI18n("en");

function credentialInputs() {
  const clientIdLabel = screen.getByText("Client ID");
  const apiKeyLabel = screen.getByText("API key");
  const clientIdInput = clientIdLabel.parentElement?.querySelector("input");
  const apiKeyInput = apiKeyLabel.parentElement?.querySelector("input");
  if (!clientIdInput || !apiKeyInput) {
    throw new Error("IMA credential inputs not found");
  }
  return { clientIdInput, apiKeyInput };
}

beforeEach(() => {
  stubFetch((req) => {
    if (req.pathname === "/api/knowledge-bases/rag-pipelines/ima/config") {
      return jsonResponse({ configured: false });
    }
    if (req.pathname === "/api/knowledge-bases/rag-pipelines/model-options") {
      return jsonResponse({ embedding: { active: null, options: [] } });
    }
    if (req.pathname === "/api/knowledge-bases/rag-pipelines/lightrag/model-options") {
      return jsonResponse({ active: null, options: [] });
    }
    return jsonResponse({});
  });
});

afterEach(() => {
  vi.unstubAllGlobals();
});

function renderModal(onClose = vi.fn()) {
  return render(
    <CreateKbModal
      isOpen
      onClose={onClose}
      initialMode="link"
      initialSource="ima"
      providers={[
        { id: "ima", name: "IMA", description: "Remote", linkable: true },
        { id: "cheap_first", name: "Cheap First", description: "Local" },
      ]}
      uploadPolicy={DEFAULT_UPLOAD_POLICY}
      onCreate={vi.fn(async () => {})}
      onConnectLinkedFolder={vi.fn(async () => {})}
      onConnectObsidian={vi.fn(async () => {})}
      onConnectLightRagServer={vi.fn(async () => {})}
      onConnectWeKnora={vi.fn(async () => {})}
      onConnectMarginNote4={vi.fn(async () => {})}
      onConnectIma={vi.fn(async () => {})}
    />,
  );
}

it("clears IMA credentials when switching away from the IMA link source", async () => {
  renderModal();
  await waitFor(() => expect(screen.getByText("Client ID")).toBeInTheDocument());

  const { clientIdInput, apiKeyInput } = credentialInputs();
  fireEvent.change(clientIdInput, { target: { value: "demo-client" } });
  fireEvent.change(apiKeyInput, { target: { value: "demo-secret" } });
  expect(clientIdInput).toHaveValue("demo-client");
  expect(apiKeyInput).toHaveValue("demo-secret");

  fireEvent.click(screen.getByRole("button", { name: /Obsidian/i }));
  expect(screen.queryByText("Client ID")).not.toBeInTheDocument();

  fireEvent.click(screen.getByRole("button", { name: /IMA/i }));
  await waitFor(() => expect(screen.getByText("Client ID")).toBeInTheDocument());
  const refreshed = credentialInputs();
  expect(refreshed.clientIdInput).toHaveValue("");
  expect(refreshed.apiKeyInput).toHaveValue("");
});

it("clears IMA credentials when closing the modal", async () => {
  const onClose = vi.fn();
  renderModal(onClose);
  await waitFor(() => expect(screen.getByText("Client ID")).toBeInTheDocument());

  const { clientIdInput, apiKeyInput } = credentialInputs();
  fireEvent.change(clientIdInput, { target: { value: "demo-client" } });
  fireEvent.change(apiKeyInput, { target: { value: "demo-secret" } });

  fireEvent.click(screen.getByRole("button", { name: "Cancel" }));
  expect(onClose).toHaveBeenCalledOnce();
  expect(clientIdInput).toHaveValue("");
  expect(apiKeyInput).toHaveValue("");
});
