"use client";
// MIT-licensed project file (not derived from DeepTutor sources).

import { useTranslation } from "react-i18next";
import { cn } from "@/shared/ui/styles";

/** Whether students get questions from a source: a switch with its state also written out. */
export function EnableSwitch({
  enabled,
  busy,
  onToggle,
  className,
}: {
  enabled: boolean;
  busy: boolean;
  onToggle: () => void;
  className?: string;
}) {
  const { t } = useTranslation();
  return (
    <span className={cn("inline-flex shrink-0 items-center gap-2", className)}>
      <button
        type="button"
        role="switch"
        aria-checked={enabled}
        aria-label={t("Enable source")}
        disabled={busy}
        onClick={onToggle}
        className={cn(
          "relative inline-flex h-6 w-11 shrink-0 items-center rounded-full p-0.5 transition-colors",
          "focus-visible:outline-hidden focus-visible:ring-2 focus-visible:ring-ring focus-visible:ring-offset-2 focus-visible:ring-offset-background",
          "disabled:cursor-wait disabled:opacity-50",
          enabled ? "bg-primary" : "bg-muted ring-1 ring-inset ring-border",
        )}
      >
        <span
          aria-hidden
          className={cn(
            "inline-block h-5 w-5 rounded-full shadow-sm transition-transform motion-reduce:transition-none",
            enabled ? "translate-x-5 bg-primary-foreground" : "translate-x-0 bg-muted-foreground",
          )}
        />
      </button>
      <span aria-hidden className="min-w-16 text-sm text-muted-foreground">
        {enabled ? t("Source enabled") : t("Source disabled")}
      </span>
    </span>
  );
}
