"use client";
// Modified by the Gradus project, 2026.

import { createContext, useContext, useMemo, type ReactNode } from "react";
import { useSettings, type SettingsContextValue } from "./SettingsStore";

type ModelCatalogSlice = Pick<
  SettingsContextValue,
  | "catalog"
  | "providers"
  | "catalogEditable"
  | "connectionTargets"
  | "llmContextDetection"
  | "embeddingCapabilities"
  | "embeddingDefaultDim"
  | "saveRegistry"
  | "saveRegistryWithStatus"
>;

const ModelCatalogContext = createContext<ModelCatalogSlice | null>(null);

export function ModelCatalogProvider({ children }: { children: ReactNode }) {
  const source = useSettings();
  const value = useMemo<ModelCatalogSlice>(
    () => ({
      catalog: source.catalog,
      providers: source.providers,
      catalogEditable: source.catalogEditable,
      connectionTargets: source.connectionTargets,
      llmContextDetection: source.llmContextDetection,
      embeddingCapabilities: source.embeddingCapabilities,
      embeddingDefaultDim: source.embeddingDefaultDim,
      saveRegistry: source.saveRegistry,
      saveRegistryWithStatus: source.saveRegistryWithStatus,
    }),
    [
      source.catalog,
      source.providers,
      source.catalogEditable,
      source.connectionTargets,
      source.llmContextDetection,
      source.embeddingCapabilities,
      source.embeddingDefaultDim,
      source.saveRegistry,
      source.saveRegistryWithStatus,
    ],
  );
  return (
    <ModelCatalogContext.Provider value={value}>
      {children}
    </ModelCatalogContext.Provider>
  );
}

export function useModelCatalog(): ModelCatalogSlice {
  const value = useContext(ModelCatalogContext);
  if (!value)
    throw new Error("useModelCatalog must be used inside ModelCatalogProvider");
  return value;
}
