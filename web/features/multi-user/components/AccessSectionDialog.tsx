// MIT-licensed project file (not derived from DeepTutor sources).
"use client";

import { useMemo, useState } from "react";
import { Search } from "lucide-react";
import { useTranslation } from "react-i18next";

import Modal from "@/components/common/Modal";
import McpToolGroups from "@/components/common/McpToolGroups";
import { OutlineButton } from "@/components/settings/OutlineButton";
import { inputClass } from "@/components/settings/shared";
import {
  modelKey,
  selectedIds,
  selectedModelKeys,
  toggleModel,
  toggleName,
  toggleSkill,
  type AccessKind,
  type AccessSectionValues,
} from "../grant-sections";
import type { GrantPayload, MultiUserResources } from "../types";

const SECTION_TITLE: Record<AccessKind, string> = {
  models: "Models",
  skills: "Skills",
  tools: "System tools",
  mcp: "MCP tools",
};

const SECTION_SEARCH: Record<AccessKind, string> = {
  models: "Search models",
  skills: "Search skills",
  tools: "Search tools",
  mcp: "Search MCP tools",
};

function CheckRow({
  label,
  description,
  checked,
  disabled,
  onToggle,
}: {
  label: string;
  description?: string;
  checked: boolean;
  disabled: boolean;
  onToggle: () => void;
}) {
  return (
    <label className="flex cursor-pointer items-start gap-2.5 rounded-lg border border-[var(--border)]/60 px-3 py-2 text-sm text-[var(--foreground)] focus-within:outline focus-within:outline-2 focus-within:outline-offset-2 focus-within:outline-[var(--ring)]">
      <input
        type="checkbox"
        checked={checked}
        disabled={disabled}
        onChange={onToggle}
        className="mt-0.5 h-4 w-4 shrink-0 cursor-pointer accent-[var(--foreground)] focus-visible:outline focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-[var(--ring)]"
      />
      <span className="min-w-0">
        <span className="block truncate">{label}</span>
        {description ? (
          <span className="block truncate text-xs text-[var(--muted-foreground)]">
            {description}
          </span>
        ) : null}
      </span>
    </label>
  );
}

/** Default-vs-custom switch for the two whitelist sections. */
function ModeSwitch({
  isCustom,
  disabled,
  defaultLabel,
  onDefault,
  onCustom,
}: {
  isCustom: boolean;
  disabled: boolean;
  defaultLabel: string;
  onDefault: () => void;
  onCustom: () => void;
}) {
  const { t } = useTranslation();
  const base =
    "rounded-md px-2.5 py-1 text-xs font-medium transition-colors focus-visible:outline focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-[var(--ring)] disabled:cursor-not-allowed disabled:opacity-45";
  return (
    <div
      className="inline-flex gap-1 rounded-lg bg-[var(--muted)]/50 p-0.5"
      role="group"
      aria-label={t("Mode")}
    >
      <button
        type="button"
        disabled={disabled}
        aria-pressed={!isCustom}
        onClick={onDefault}
        className={`${base} ${
          !isCustom
            ? "bg-[var(--card)] text-[var(--foreground)] shadow-sm"
            : "text-[var(--muted-foreground)] hover:text-[var(--foreground)]"
        }`}
      >
        {defaultLabel}
      </button>
      <button
        type="button"
        disabled={disabled}
        aria-pressed={isCustom}
        onClick={onCustom}
        className={`${base} ${
          isCustom
            ? "bg-[var(--card)] text-[var(--foreground)] shadow-sm"
            : "text-[var(--muted-foreground)] hover:text-[var(--foreground)]"
        }`}
      >
        {t("Custom")}
      </button>
    </div>
  );
}

/**
 * One access section, edited in isolation. The dialog
 * holds a draft of just its section; saving hands the draft to the parent,
 * which re-reads the freshest grant, replaces this section and saves the
 * whole document. The list is searchable; the two whitelist sections keep
 * their default/custom switch and the MCP risk note.
 */
export function AccessSectionDialog({
  kind,
  initialValue,
  resources,
  onSave,
  onClose,
}: {
  kind: AccessKind;
  initialValue: AccessSectionValues[AccessKind];
  resources: MultiUserResources;
  onSave: (value: AccessSectionValues[AccessKind]) => Promise<unknown>;
  onClose: () => void;
}) {
  const { t } = useTranslation();
  const [draft, setDraft] = useState<AccessSectionValues[AccessKind]>(initialValue);
  const [query, setQuery] = useState("");
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");

  const needle = query.trim().toLowerCase();
  const matches = (...fields: Array<string | undefined>) =>
    !needle ||
    fields.some((field) => (field ?? "").toLowerCase().includes(needle));

  const close = () => {
    if (busy) return;
    onClose();
  };

  const submit = async () => {
    if (busy) return;
    setBusy(true);
    setError("");
    try {
      await onSave(draft);
      onClose();
    } catch (reason) {
      setError(
        reason instanceof Error && reason.message
          ? reason.message
          : t("Failed to save"),
      );
    } finally {
      setBusy(false);
    }
  };

  const models = draft as GrantPayload["models"];
  const skills = draft as GrantPayload["skills"];
  const toolList = draft as string[] | null;

  const modelKeys = useMemo(
    () => (kind === "models" ? selectedModelKeys(models) : new Set<string>()),
    [kind, models],
  );
  const skillIds = useMemo(
    () => (kind === "skills" ? selectedIds(skills, "skill_id") : new Set<string>()),
    [kind, skills],
  );

  const bulk = (names: string[]) => (
    <div className="mb-2 flex items-center gap-2 px-1">
      <button
        type="button"
        disabled={busy}
        onClick={() => setDraft(names as AccessSectionValues[AccessKind])}
        className="rounded px-1.5 py-0.5 text-xs text-[var(--muted-foreground)] hover:text-[var(--foreground)] focus-visible:outline focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-[var(--ring)] disabled:opacity-50"
      >
        {t("All")}
      </button>
      <button
        type="button"
        disabled={busy}
        onClick={() => setDraft([] as AccessSectionValues[AccessKind])}
        className="rounded px-1.5 py-0.5 text-xs text-[var(--muted-foreground)] hover:text-[var(--foreground)] focus-visible:outline focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-[var(--ring)] disabled:opacity-50"
      >
        {t("None")}
      </button>
    </div>
  );

  const body = () => {
    if (kind === "models") {
      const profiles = resources.models.llm
        .map((profile) => ({
          profile,
          models: (profile.models ?? []).filter((model) =>
            matches(model.name, model.model, profile.name),
          ),
        }))
        .filter((entry) => entry.models.length > 0);
      if (profiles.length === 0)
        return <p className="px-1 text-sm text-[var(--muted-foreground)]">{t("No matches")}</p>;
      return (
        <div className="space-y-4">
          {profiles.map(({ profile, models: list }) => (
            <div key={profile.profile_id}>
              <div className="mb-1.5 px-1 text-xs font-semibold uppercase tracking-wide text-[var(--muted-foreground)]">
                {profile.name}
              </div>
              <div className="grid gap-1.5">
                {list.map((model) => {
                  const key = modelKey(profile.profile_id, model.model_id);
                  return (
                    <CheckRow
                      key={key}
                      label={model.name}
                      description={model.model}
                      checked={modelKeys.has(key)}
                      disabled={busy}
                      onToggle={() =>
                        setDraft(
                          toggleModel(models, profile.profile_id, model.model_id) as AccessSectionValues[AccessKind],
                        )
                      }
                    />
                  );
                })}
              </div>
            </div>
          ))}
        </div>
      );
    }

    if (kind === "skills") {
      const list = resources.skills.filter((skill) =>
        matches(skill.name, skill.description),
      );
      if (list.length === 0)
        return <p className="px-1 text-sm text-[var(--muted-foreground)]">{t("No matches")}</p>;
      return (
        <div className="grid gap-1.5">
          {list.map((skill) => (
            <CheckRow
              key={skill.name}
              label={skill.name}
              description={skill.description}
              checked={skillIds.has(skill.name)}
              disabled={busy}
              onToggle={() =>
                setDraft(toggleSkill(skills, skill.name) as AccessSectionValues[AccessKind])
              }
            />
          ))}
        </div>
      );
    }

    // tools / mcp: a default/custom switch over a whitelist.
    const isMcp = kind === "mcp";
    const isCustom = toolList !== null;
    const options = isMcp ? resources.mcp_tools : resources.tools;
    return (
      <div>
        <ModeSwitch
          isCustom={isCustom}
          disabled={busy}
          defaultLabel={isMcp ? t("Default · none") : t("Default · all")}
          onDefault={() => setDraft(null as AccessSectionValues[AccessKind])}
          onCustom={() => setDraft([] as AccessSectionValues[AccessKind])}
        />
        {!isCustom ? (
          <p className="mt-2 px-1 text-xs leading-relaxed text-[var(--muted-foreground)]">
            {isMcp
              ? t("MCP tools proxy host-side capabilities, so they stay denied by default. Switch to Custom to assign specific services.")
              : t("All system tools are available by default. Switch to Custom to restrict them.")}
          </p>
        ) : isMcp ? (
          <div className="mt-3">
            {bulk((resources.mcp_tools ?? []).map((tool) => tool.name))}
            <McpToolGroups
              tools={resources.mcp_tools}
              selected={toolList ?? []}
              onChange={(next) => setDraft(next as AccessSectionValues[AccessKind])}
              disabled={busy}
              renderTool={({ tool, checked, onToggle }) => (
                <CheckRow
                  key={tool.name}
                  label={tool.name}
                  description={tool.description}
                  checked={checked}
                  disabled={busy}
                  onToggle={onToggle}
                />
              )}
            />
          </div>
        ) : (
          <div className="mt-3">
            {bulk(resources.tools.map((tool) => tool.name))}
            <div className="grid gap-1.5">
              {resources.tools
                .filter((tool) => matches(tool.name, tool.description))
                .map((tool) => (
                  <CheckRow
                    key={tool.name}
                    label={tool.name}
                    description={tool.description}
                    checked={(toolList ?? []).includes(tool.name)}
                    disabled={busy}
                    onToggle={() =>
                      setDraft(
                        toggleName(toolList ?? [], tool.name) as AccessSectionValues[AccessKind],
                      )
                    }
                  />
                ))}
            </div>
          </div>
        )}
        {options.length === 0 && isCustom ? (
          <p className="mt-2 px-1 text-sm text-[var(--muted-foreground)]">{t("No matches")}</p>
        ) : null}
      </div>
    );
  };

  return (
    <Modal isOpen onClose={close} title={t(SECTION_TITLE[kind])} width="md">
      <form
        className="grid gap-4 p-5"
        onSubmit={(event) => {
          event.preventDefault();
          void submit();
        }}
      >
        {error && (
          <p role="alert" className="text-sm text-[var(--destructive)]">
            {error}
          </p>
        )}
        <div className="relative">
          <Search
            size={14}
            className="pointer-events-none absolute left-3 top-1/2 -translate-y-1/2 text-[var(--muted-foreground)]"
            aria-hidden
          />
          <input
            type="search"
            value={query}
            onChange={(event) => setQuery(event.target.value)}
            placeholder={t(SECTION_SEARCH[kind])}
            aria-label={t(SECTION_SEARCH[kind])}
            data-autofocus
            className={`${inputClass} w-full pl-9`}
          />
        </div>
        <div className="max-h-[50vh] overflow-y-auto pr-1 [scrollbar-gutter:stable]">
          {body()}
        </div>
        <div className="flex flex-wrap justify-end gap-2">
          <OutlineButton size="md" disabled={busy} onClick={close}>
            {t("Cancel")}
          </OutlineButton>
          <OutlineButton size="md" type="submit" busy={busy}>
            {t("Save")}
          </OutlineButton>
        </div>
      </form>
    </Modal>
  );
}

export default AccessSectionDialog;
