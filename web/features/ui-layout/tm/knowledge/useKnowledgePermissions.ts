// MIT-licensed project file (not derived from DeepTutor sources).
"use client";

import { useMemo } from "react";

import { useAuthStatus } from "@/hooks/useAuthStatus";

import { LibraryPermissions, type CatalogLibrary } from "./catalog-model";

/**
 * The one place a component asks what the signed-in account may do with a
 * library. The backend remains the authority; this only decides what appears.
 */
export function useKnowledgePermissions(library: CatalogLibrary | null) {
  const { isAdmin } = useAuthStatus();
  return useMemo(
    () => new LibraryPermissions(library, isAdmin),
    [library, isAdmin],
  );
}
