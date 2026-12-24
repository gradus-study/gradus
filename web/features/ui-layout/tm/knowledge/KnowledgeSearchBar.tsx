// MIT-licensed project file (not derived from DeepTutor sources).
"use client";

import { Search, Upload } from "lucide-react";
import { useTranslation } from "react-i18next";

import { useDisciplineLabel } from "@/hooks/useAcademicMetadata";
import { AcademicMetadataRetry } from "@/components/AcademicMetadataRetry";

import type { CatalogFacet } from "./catalog-model";

/**
 * Search, the discipline facet and the one action that changes the list's
 * contents. The upload entry appears only where a writable library exists.
 */
export function KnowledgeSearchBar({
  search,
  onSearchChange,
  discipline,
  onDisciplineChange,
  facets,
  canUpload,
  onUpload,
}: {
  search: string;
  onSearchChange: (value: string) => void;
  discipline: string | null;
  onDisciplineChange: (value: string | null) => void;
  facets: readonly CatalogFacet[];
  canUpload: boolean;
  onUpload: () => void;
}) {
  const { t } = useTranslation();
  const disciplineLabel = useDisciplineLabel();

  return (
    <div className="kn-search" role="search">
      <label className="kn-search-field">
        <Search size={15} strokeWidth={1.8} aria-hidden />
        <span className="sr-only">{t("Search title, author or ISBN")}</span>
        <input
          type="search"
          value={search}
          placeholder={t("Search title, author or ISBN")}
          onChange={(event) => onSearchChange(event.target.value)}
        />
      </label>

      <select
        className="kn-discipline"
        aria-label={t("All disciplines")}
        value={discipline ?? ""}
        onChange={(event) =>
          onDisciplineChange(event.target.value || null)
        }
      >
        <option value="">{t("All disciplines")}</option>
        {facets.map((facet) => (
          <option key={facet.value} value={facet.value}>
            {facet.value === "unknown" ? t("Untagged") : disciplineLabel(facet.value)} ({facet.count})
          </option>
        ))}
      </select>
      <AcademicMetadataRetry />

      {canUpload ? (
        <button type="button" className="kn-upload-button" onClick={onUpload}>
          <Upload size={15} strokeWidth={1.8} aria-hidden />
          <span>{t("Upload")}</span>
        </button>
      ) : null}
    </div>
  );
}
