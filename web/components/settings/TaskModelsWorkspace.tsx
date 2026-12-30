"use client";
// Modified by the Gradus project, 2026.

import { useTranslation } from "react-i18next";
import { useState, type ReactNode } from "react";
import { useSettings, type Catalog } from "@/features/settings/store/SettingsStore";
import {
  flattenModels,
  modelProvider,
  type RegistryEdit,
} from "@/lib/provider-registry";
import { createSerialQueue } from "@/lib/serial-queue";
import { PageHeader } from "@/components/layout/FeaturePage";
import {
  FieldSaveStatus,
  useImmediateSelect,
} from "@/components/settings/InlineSettingField";
import { selectClass } from "./shared";

/**
 * The background task model, and the tasks that run on it.
 *
 * DeepTutor makes a dozen small calls nobody asked for — a conversation title,
 * a vocabulary lookup. They used to share a single selector tucked under the
 * language model list, which said nothing about *what* it governed. So the
 * tasks are listed here by name, each able to name its own model, with one
 * global choice above them for the (common) case where they should all agree.
 *
 * A task with no choice of its own follows the global one. That is the absence
 * of a row in `services.task.overrides`, not a fourth mode — see the backend's
 * `TaskKind` module — so the list below has exactly one default and no way for
 * two records of it to drift apart.
 *
 * Each select saves its own choice immediately. A model pointer is one field
 * with no partial state to review, so there is nothing for a page-wide draft
 * bar to hold; the row says saving, saved or failed beside the select.
 */

/** Follow the global task model — sent as a mode, stored as no override at all. */
const GLOBAL = "global";
/** Follow whatever model the conversation itself is running on. */
const INHERIT = "inherit";

/**
 * How each task reads on screen. Keyed by the backend's `TaskKind`; the backend
 * owns *which* tasks exist, this owns how to say them. A kind with no entry here
 * still gets a row (its id), because a task DeepTutor runs is worth configuring
 * before it is worth naming.
 */
export const TASK_TEXT: Record<string, { label: string; detail: string }> = {
  session_title: {
    label: "Conversation titles",
    detail: "Names a conversation from its opening exchange.",
  },
  session_summary: {
    label: "Conversation summaries",
    detail: "Condenses older turns of a long conversation so it can keep going.",
  },
  mastery_goal_name: {
    label: "Mastery goal names",
    detail: "Turns what you asked to learn into a short name.",
  },
  mastery_outline: {
    label: "Course planning",
    detail: "Designs a new course's learning path and materials with you.",
  },
  objective_conditions_write: {
    label: "Learning objective conditions",
    detail: "Writes the checkable conditions for a knowledge point the first time it is taught.",
  },
  objective_conditions_check: {
    label: "Condition review",
    detail: "Looks for conditions two different answers could both meet, and sends them back to be rewritten.",
  },
  mastery_judgement: {
    label: "Mastery judgement",
    detail: "Reads what you said in a learning turn and records which conditions of each point you met.",
  },
  off_course_point_extract: {
    label: "Off-course knowledge points",
    detail: "Identifies the knowledge point learned outside the course outline.",
  },
  learning_trait_summary: {
    label: "Learning trait summary",
    detail: "Summarizes learning traits from tutoring conversations.",
  },
  exercise_rules: {
    label: "Exercise extraction rules",
    detail: "Works out how a registered question book prints its exercises, once per book.",
  },
  retrieval_query_writer: {
    label: "Retrieval queries",
    detail: "Writes the search queries used to find course material.",
  },
};

/** Section heading per task group, in the order the backend returns them. */
export const GROUP_TEXT: Record<string, string> = {
  chat: "Conversation",
  mastery: "Mastery path",
};

type TaskChoice = NonNullable<RegistryEdit["task"]>;

/**
 * The select value a stored choice corresponds to.
 *
 * A half-written record reads as the fallback rather than as a broken pointer,
 * which is what the backend does with one too: a record it cannot resolve means
 * the default, so the two agree about what an incomplete choice means.
 */
function choiceValue(
  choice: {
    mode?: string;
    selection?: { profile_id: string; model_id: string };
    active_profile_id?: string | null;
    active_model_id?: string | null;
  } | null,
  fallback: string,
): string {
  if (!choice) return fallback;
  if (choice.mode === INHERIT) return INHERIT;
  if (choice.mode === "reference")
    return choice.selection?.profile_id && choice.selection?.model_id
      ? `llm:${choice.selection.profile_id}:${choice.selection.model_id}`
      : fallback;
  if (choice.mode === "profiles")
    return choice.active_profile_id && choice.active_model_id
      ? `task:${choice.active_profile_id}:${choice.active_model_id}`
      : fallback;
  return fallback;
}

export function TaskModelsWorkspace() {
  const { t } = useTranslation();
  const {
    catalog,
    taskKinds,
    catalogEditable,
    saveRegistry,
    saveRegistryWithStatus,
  } = useSettings();

  if (!catalogEditable)
    return (
      <p className="text-sm text-[var(--muted-foreground)]">
        {t("Only administrators can manage models.")}
      </p>
    );

  const task = catalog.services.task;
  const rows = flattenModels(catalog, ["llm", "task"]).filter(
    (row) => row.model?.model,
  );
  // Catalogs written before the task service had a `mode` say which model to use
  // by holding a task profile at all, so an absent mode means "profiles" there.
  const globalValue = choiceValue(
    {
      ...task,
      mode: task.mode ?? (task.profiles.length ? "profiles" : INHERIT),
    },
    INHERIT,
  );

  /** Turn a select value back into the edit that stores it. */
  const choiceFor = (value: string): TaskChoice | null => {
    if (value === GLOBAL) return { mode: GLOBAL };
    if (value === INHERIT) return { mode: INHERIT };
    const row = rows.find((item) => item.key === value);
    if (!row?.model) return null;
    return row.service === "llm"
      ? {
          mode: "reference",
          selection: { profile_id: row.profile.id, model_id: row.model.id },
        }
      : {
          mode: "profiles",
          active_profile_id: row.profile.id,
          active_model_id: row.model.id,
        };
  };

  const commitChoice = async (value: string, taskKind?: string) => {
    const choice = choiceFor(value);
    if (!choice) return;
    const edit: RegistryEdit = {
      kind: "task_choice",
      task: taskKind ? { ...choice, task_kind: taskKind } : choice,
    };
    const result = saveRegistryWithStatus
      ? await saveRegistryWithStatus(edit)
      : { ok: await saveRegistry(edit), message: null };
    if (!result.ok) {
      throw new Error(result.message ?? t("Save failed"));
    }
  };

  const groups: { group: string; kinds: string[] }[] = [];
  const mainModelKinds = new Set(
    taskKinds.filter((kind) => kind.default === "main").map((kind) => kind.id),
  );
  // These rows keep their call site's built-in model, not the global task choice.
  const legacyModelKinds = new Set(
    taskKinds.filter((kind) => kind.default === "legacy").map((kind) => kind.id),
  );
  for (const kind of taskKinds) {
    const existing = groups.find((entry) => entry.group === kind.group);
    if (existing) existing.kinds.push(kind.id);
    else groups.push({ group: kind.group, kinds: [kind.id] });
  }

  return (
    <div>
      <PageHeader title={t("Task models")} />
      <div className="overflow-x-auto rounded-2xl border border-[var(--border)]">
        <table className="w-full min-w-[34rem] border-collapse text-left">
          <tbody>
            <TaskModelRow
              label={t("Default")}
              value={globalValue}
              leading={{
                value: INHERIT,
                label: t("Follow the chat model"),
              }}
              catalog={catalog}
              rows={rows}
              headerClassName="w-1/2 px-4 py-2.5 text-[13.5px] font-medium"
              statusClassName="w-28 px-4 py-2.5 text-right text-[12px] text-[var(--muted-foreground)]"
              onCommit={(value) => commitChoice(value)}
            />
            {groups.map((entry) => (
              <FragmentRows
                key={entry.group}
                kinds={entry.kinds}
                renderRow={(kind) => {
                  const text = TASK_TEXT[kind];
                  const label = text ? t(text.label) : kind;
                  const followLabel = mainModelKinds.has(kind)
                    ? t("Follow the main model")
                    : legacyModelKinds.has(kind)
                    ? t("Keep the built-in writer")
                    : t("Follow default");
                  return (
                    <TaskModelRow
                      key={kind}
                      label={label}
                      value={choiceValue(task.overrides?.[kind] ?? null, GLOBAL)}
                      leading={{ value: GLOBAL, label: followLabel }}
                      catalog={catalog}
                      rows={rows}
                      headerClassName="px-4 py-2.5 text-[13px] font-normal"
                      statusClassName="px-4 py-2.5 text-right text-[12px] text-[var(--muted-foreground)]"
                      onCommit={(value) => commitChoice(value, kind)}
                    />
                  );
                }}
                heading={t(GROUP_TEXT[entry.group] ?? entry.group)}
              />
            ))}
          </tbody>
        </table>
      </div>
    </div>
  );
}

/**
 * One task-model table row with its own serial save queue and optimistic
 * immediate-select state.
 */
function TaskModelRow({
  label,
  value,
  leading,
  catalog,
  rows,
  headerClassName,
  statusClassName,
  onCommit,
}: {
  label: string;
  value: string;
  leading: { value: string; label: string };
  catalog: Catalog;
  rows: ReturnType<typeof flattenModels>;
  headerClassName: string;
  statusClassName: string;
  onCommit: (nextValue: string) => Promise<void>;
}) {
  const { t } = useTranslation();
  const [enqueue] = useState(() => createSerialQueue());
  const serverKnown =
    value === leading.value || rows.some((row) => row.key === value);
  const {
    value: displayedValue,
    feedback,
    onChange,
  } = useImmediateSelect({
    value: serverKnown ? value : leading.value,
    fallbackError: t("Save failed"),
    onCommit: (nextValue) => enqueue(() => onCommit(nextValue)),
  });
  const known =
    displayedValue === leading.value ||
    rows.some((row) => row.key === displayedValue);

  return (
    <tr className="border-b border-[var(--border)]">
      <th scope="row" className={headerClassName}>
        {label}
      </th>
      <td className="px-4 py-2.5">
        <select
          aria-label={label}
          className={`${selectClass} min-w-[15rem] max-w-full py-1.5 text-[13px]`}
          value={known ? displayedValue : leading.value}
          onChange={(event) => onChange(event.target.value)}
        >
          <option value={leading.value}>{leading.label}</option>
          {!serverKnown && (
            <option value={value} disabled>
              {t("Selected model is unavailable — choose another")}
            </option>
          )}
          {rows.map((row) => (
            <option key={row.key} value={row.key}>
              {row.model!.name || row.model!.model} ·{" "}
              {modelProvider(catalog, row.service, row.profile, row.model)?.name ||
                t("Provider unavailable")}
            </option>
          ))}
        </select>
      </td>
      <td aria-live="polite" className={statusClassName}>
        <FieldSaveStatus feedback={feedback} />
      </td>
    </tr>
  );
}

/** A group heading row followed by its tasks, without a wrapper element. */
function FragmentRows({
  kinds,
  heading,
  renderRow,
}: {
  kinds: string[];
  heading: string;
  renderRow: (kind: string) => ReactNode;
}) {
  return (
    <>
      <tr className="border-b border-[var(--border)] bg-[color-mix(in_srgb,var(--muted)_22%,transparent)]">
        <th
          colSpan={3}
          scope="colgroup"
          className="px-4 py-1.5 text-left text-[11.5px] font-semibold uppercase tracking-[0.05em] text-[var(--muted-foreground)]"
        >
          {heading}
        </th>
      </tr>
      {kinds.map((kind) => renderRow(kind))}
    </>
  );
}

export default TaskModelsWorkspace;
