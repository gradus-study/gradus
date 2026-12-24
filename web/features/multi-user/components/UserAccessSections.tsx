// MIT-licensed project file (not derived from DeepTutor sources).
"use client";

import { useState } from "react";
import { useTranslation } from "react-i18next";

import { ConfirmDialog } from "@/components/ui/ConfirmDialog";
import { OutlineButton } from "@/components/settings/OutlineButton";
import { SettingRow, SettingSection } from "@/components/settings/shared";
import {
  ACCESS_KINDS,
  countSelectedModels,
  readSection,
  totalResourceModels,
  type AccessKind,
} from "../grant-sections";
import { useUserGrant } from "../use-user-grant";
import { AccessSectionDialog } from "./AccessSectionDialog";

const SECTION_TITLE: Record<AccessKind, string> = {
  models: "Models",
  skills: "Skills",
  tools: "System tools",
  mcp: "MCP tools",
};

/**
 * The Access section of the user detail page. Only learner/user
 * accounts receive grants, so admin accounts never mount
 * the grant hook and never call the grants endpoints.
 */
export function AdminWorkspaceNote() {
  const { t } = useTranslation();
  return (
    <SettingSection title={t("Access")}>
      <p
        data-admin-workspace-note
        className="py-4 text-[13px] leading-relaxed text-[var(--muted-foreground)]"
      >
        {t(
          "Administrators use the main workspace; access permissions are not needed.",
        )}
      </p>
    </SettingSection>
  );
}

type GrantState = ReturnType<typeof useUserGrant>;

function AccessRows({
  state,
  onConfigure,
}: {
  state: GrantState;
  onConfigure: (kind: AccessKind) => void;
}) {
  const { t } = useTranslation();

  const summaryFor = (kind: AccessKind): string => {
    const g = state.grant;
    const resources = state.resources;
    if (!g || !resources) return "—";
    const count = (selected: number, total: number) =>
      total > 0 && selected === total
        ? t("All")
        : t("{{count}} selected", { count: selected });
    switch (kind) {
      case "models":
        return count(countSelectedModels(g), totalResourceModels(resources));
      case "skills":
        return count(g.skills.length, resources.skills.length);
      case "tools":
        return g.enabled_tools === null
          ? t("Default · all")
          : t("{{count}} selected", { count: g.enabled_tools.length });
      case "mcp":
        return g.mcp_tools === null
          ? t("Default · none")
          : t("{{count}} selected", { count: g.mcp_tools.length });
    }
  };

  if (state.loading) {
    return <div className="min-h-24 animate-pulse rounded-xl bg-[var(--muted)]/30" aria-busy="true" />;
  }
  if (state.error || !state.grant || !state.resources) {
    return (
      <div className="flex flex-wrap items-center gap-3 py-4">
        <p className="text-sm text-[var(--destructive)]">{t("Failed to load grants")}</p>
        <OutlineButton size="sm" onClick={() => void state.reload()}>
          {t("Retry")}
        </OutlineButton>
      </div>
    );
  }
  return (
    <>
      {ACCESS_KINDS.map((kind) => (
        <SettingRow
          key={kind}
          title={t(SECTION_TITLE[kind])}
          control={
            <div className="flex items-center gap-3">
              <span className="text-sm text-[var(--muted-foreground)]">
                {summaryFor(kind)}
              </span>
              <OutlineButton size="sm" onClick={() => onConfigure(kind)}>
                {t("Change")}
              </OutlineButton>
            </div>
          }
        />
      ))}
    </>
  );
}

function SectionDialog({
  state,
  kind,
  onClose,
}: {
  state: GrantState;
  kind: AccessKind;
  onClose: () => void;
}) {
  if (!state.grant || !state.resources) return null;
  return (
    <AccessSectionDialog
      key={kind}
      kind={kind}
      initialValue={readSection(state.grant, kind)}
      resources={state.resources}
      onSave={(value) => state.saveSection(kind, value)}
      onClose={onClose}
    />
  );
}

function AssignableAccessSections({
  userId,
  username,
}: {
  userId: string;
  username?: string;
}) {
  const { t } = useTranslation();
  const [dialogKind, setDialogKind] = useState<AccessKind | null>(null);
  const [resetOpen, setResetOpen] = useState(false);
  const [resetBusy, setResetBusy] = useState(false);
  const [resetError, setResetError] = useState("");
  const state = useUserGrant({ kind: "user", userId });

  if (state.forbidden) return <AdminWorkspaceNote />;

  const reset = async () => {
    if (resetBusy) return;
    setResetBusy(true);
    setResetError("");
    try {
      await state.resetToDefault();
      setResetOpen(false);
    } catch {
      setResetError(t("Failed to reset access settings"));
    } finally {
      setResetBusy(false);
    }
  };

  return (
    <>
      <SettingSection title={t("Access")}>
        <AccessRows state={state} onConfigure={setDialogKind} />
        {!state.loading && state.grant && (
          <SettingRow
            title={t("Access source")}
            control={
              <div className="flex flex-wrap items-center gap-3">
                <span
                  data-grant-source={state.usesDefaultGrant ? "default" : "individual"}
                  className="rounded-full bg-[var(--muted)] px-2.5 py-0.5 text-xs font-medium text-[var(--muted-foreground)]"
                >
                  {state.usesDefaultGrant
                    ? t("Following the default authorization")
                    : t("Individual authorization")}
                </span>
                {!state.usesDefaultGrant && (
                  <OutlineButton
                    size="sm"
                    onClick={() => {
                      setResetError("");
                      setResetOpen(true);
                    }}
                  >
                    {t("Reset to default")}
                  </OutlineButton>
                )}
              </div>
            }
          />
        )}
      </SettingSection>


      {dialogKind && (
        <SectionDialog
          state={state}
          kind={dialogKind}
          onClose={() => setDialogKind(null)}
        />
      )}

      <ConfirmDialog
        open={resetOpen}
        title={t("Reset to default authorization?")}
        confirmLabel={t("Reset to default")}
        busy={resetBusy}
        busyLabel={t("Resetting…")}
        onConfirm={() => void reset()}
        onCancel={() => {
          if (!resetBusy) setResetOpen(false);
        }}
      >
        <p>
          {t(
            "This removes {{username}}'s individual access settings. The account will follow the default authorization from now on.",
            { username: username || t("this user") },
          )}
        </p>
        {resetError && (
          <p role="alert" className="mt-3 text-[var(--destructive)]">
            {resetError}
          </p>
        )}
      </ConfirmDialog>
    </>
  );
}

function DefaultGrantSections() {
  const { t } = useTranslation();
  const [dialogKind, setDialogKind] = useState<AccessKind | null>(null);
  const state = useUserGrant({ kind: "default" });

  return (
    <>
      <SettingSection title={t("Access")}>
        {!state.loading && !state.error && state.defaultError === "malformed" && (
          <p
            role="alert"
            className="py-3 text-[13px] leading-relaxed text-[var(--destructive)]"
          >
            {t(
              "The stored default authorization file is malformed and is being ignored. Saving a new setting will replace it.",
            )}
          </p>
        )}
        {!state.loading &&
          !state.error &&
          !state.configured &&
          state.defaultError !== "malformed" && (
          <p className="py-3 text-[13px] leading-relaxed text-[var(--muted-foreground)]">
            {t(
              "No default authorization is configured yet. Users without their own access settings have no models or resources.",
            )}
          </p>
        )}
        <AccessRows state={state} onConfigure={setDialogKind} />
      </SettingSection>

      {dialogKind && (
        <SectionDialog
          state={state}
          kind={dialogKind}
          onClose={() => setDialogKind(null)}
        />
      )}
    </>
  );
}

export function UserAccessSections({
  userId,
  username,
  isAdmin = false,
  mode = "user",
}: {
  userId?: string;
  username?: string;
  isAdmin?: boolean;
  mode?: "user" | "default";
}) {
  if (mode === "default") return <DefaultGrantSections />;
  if (isAdmin) return <AdminWorkspaceNote />;
  if (!userId) return null;
  return <AssignableAccessSections userId={userId} username={username} />;
}

export default UserAccessSections;
