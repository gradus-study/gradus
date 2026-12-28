"use client";
// MIT-licensed project file (not derived from DeepTutor sources).

import { useEffect, useState } from "react";
import { useTranslation } from "react-i18next";
import { apiFetch, apiUrl } from "@/core/http/client";
import { subPanelClass } from "./shared";

type ProviderUsage = {
  provider: "exa" | "tavily";
  state: "ready" | "paused" | "quota_used" | "not_set_up";
  requests: number;
  used: number;
  limit: number;
  unit: "usd" | "credits";
};

const NAMES = { exa: "Exa", tavily: "Tavily" };

function amount({ used, limit, unit }: ProviderUsage): string {
  return unit === "usd" ? `$${used.toFixed(2)} / $${limit.toFixed(2)}` : `${used} / ${limit}`;
}

/** The search that runs when nothing is chosen, with this month's use of its free quotas. */
export function SearchUsagePanel() {
  const { t } = useTranslation();
  const [rows, setRows] = useState<ProviderUsage[] | null>(null);
  const [failed, setFailed] = useState(false);
  useEffect(() => {
    let current = true;
    void (async () => {
      try {
        const response = await apiFetch(apiUrl("/api/settings/search-usage"));
        if (!response.ok) throw new Error();
        const body = (await response.json()) as { providers: ProviderUsage[] };
        if (current) setRows(body.providers);
      } catch {
        if (current) setFailed(true);
      }
    })();
    return () => {
      current = false;
    };
  }, []);
  return (
    <section aria-label={t("settings.searchUsage.title")} className={`${subPanelClass} p-4`}>
      <h3 className="text-[14px] font-medium">{t("settings.searchUsage.title")}</h3>
      <p className="mt-1 text-[13px] leading-relaxed text-[var(--muted-foreground)]">
        {t("settings.searchUsage.description")}
      </p>
      {failed && (
        <p role="alert" className="mt-3 text-[13px]">
          {t("settings.searchUsage.error")}
        </p>
      )}
      {rows && (
        <ul className="mt-3 divide-y divide-[var(--border)] text-[13px]">
          {rows.map((row) => (
            <li key={row.provider} className="flex flex-wrap items-baseline gap-x-4 gap-y-1 py-2">
              <span className="w-16 font-medium">{NAMES[row.provider]}</span>
              <span className="min-w-0 flex-1">{t(`settings.searchUsage.state.${row.state}`)}</span>
              <span className="tabular-nums text-[var(--muted-foreground)]">
                {t("settings.searchUsage.requests", { count: row.requests })}
                {" · "}
                {t("settings.searchUsage.used")} {amount(row)}
              </span>
            </li>
          ))}
        </ul>
      )}
    </section>
  );
}
