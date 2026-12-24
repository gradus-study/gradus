"use client";
// Modified by the Gradus project, 2026.

import { pageActionClass, pageGridClass } from "@/components/layout/FeaturePage";
import { useCallback, useEffect, useId, useRef, useState } from "react";
import { useTranslation } from "react-i18next";
import {
  Copy,
  Loader2,
  Lock,
  MoreHorizontal,
  Pencil,
  Plus,
  Sparkles,
  Star,
  Trash2,
  UserRound,
} from "lucide-react";

import SpaceSectionHeader from "@/components/space/SpaceSectionHeader";
import { ConfirmDialog } from "@/components/ui/ConfirmDialog";
import {
  PersonaEditorDialog,
  PersonaViewerDialog,
  stripPersonaFrontmatter,
  type PersonaDraft,
} from "@/components/space/PersonaDialog";
import {
  createPersona,
  deletePersona,
  getDefaultPersona,
  getPersona,
  listPersonas,
  setDefaultPersona,
  updatePersona,
  type PersonaInfo,
} from "@/lib/personas-api";
import { personaDescription, personaLabel } from "@/lib/persona-display";
import { IconButton } from "@/shared/ui/IconButton";
import { useMenuPopover } from "@/shared/ui/useMenuPopover";

interface EditorState {
  mode: "create" | "edit";
  /** Server id of the persona being edited; null when creating. */
  id: string | null;
  initial: PersonaDraft;
  saving: boolean;
  error: string | null;
}

interface ViewerState {
  persona: PersonaInfo;
  content: string;
  loading: boolean;
  error: string | null;
}

function PersonaCard({
  persona,
  name,
  description,
  isDefault,
  onOpen,
  onSetDefault,
  onClearDefault,
  onCopy,
  onDelete,
}: {
  persona: PersonaInfo;
  name: string;
  description: string;
  isDefault: boolean;
  onOpen: () => void;
  onSetDefault: () => void;
  onClearDefault: () => void;
  onCopy: () => void;
  onDelete: () => void;
}) {
  const { t } = useTranslation();
  const mine = persona.source === "user";
  const [menuOpen, setMenuOpen] = useState(false);
  const menuRootRef = useMenuPopover<HTMLDivElement>(menuOpen, setMenuOpen);
  const menuId = useId();

  return (
    <div
      className="group relative flex h-full items-center gap-3 rounded-2xl border border-[var(--border)] bg-[var(--card)] p-4 text-left shadow-sm transition-colors hover:border-[var(--foreground)]/25 focus-within:border-[var(--foreground)]/25"
    >
      <span className="flex h-7 w-7 shrink-0 items-center justify-center rounded-lg border border-[var(--border)] bg-[var(--background)] text-[var(--muted-foreground)]">
        {mine ? (
          <UserRound size={13} strokeWidth={1.6} />
        ) : (
          <Lock size={12} strokeWidth={1.6} />
        )}
      </span>
      <div className="min-w-0 flex-1">
        <div className="flex flex-wrap items-center gap-1.5">
          <span className="truncate text-[14.5px] font-semibold tracking-tight text-[var(--foreground)]">
            {name}
          </span>
          {isDefault ? (
            <span className="shrink-0 rounded-full bg-[var(--primary)]/10 px-2 py-0.5 text-[10.5px] font-semibold text-[var(--primary)]">
              {t("Default")}
            </span>
          ) : null}
        </div>
        <p className="mt-0.5 line-clamp-2 text-[12.5px] leading-relaxed text-[var(--muted-foreground)]">
          {description || t("No description.")}
        </p>
      </div>

      {/* Icons stay on the right at every width; the text above gives way. */}
      <div className="relative z-10 flex shrink-0 items-center gap-0.5">
        {/* The default is a choice, not a one-way door: a preset cannot be
            deleted, so its card has to offer the way back as well. */}
        <IconButton
          size="sm"
          label={isDefault ? t("Clear default") : t("Set as default")}
          aria-pressed={isDefault}
          onClick={isDefault ? onClearDefault : onSetDefault}
          className={
            isDefault
              ? "text-[var(--primary)] hover:text-[var(--primary)]"
              : undefined
          }
          icon={
            <Star
              size={15}
              strokeWidth={1.8}
              aria-hidden
              fill={isDefault ? "currentColor" : "none"}
            />
          }
        />
        {mine ? (
          <>
            <IconButton
              size="sm"
              label={t("Edit")}
              onClick={onOpen}
              icon={<Pencil size={15} strokeWidth={1.8} aria-hidden />}
            />
            <div ref={menuRootRef} className="relative">
              <IconButton
                size="sm"
                label={t("More actions")}
                aria-haspopup="menu"
                aria-expanded={menuOpen}
                aria-controls={menuOpen ? menuId : undefined}
                tooltipSuppressed={menuOpen}
                onClick={() => setMenuOpen((open) => !open)}
                icon={
                  <MoreHorizontal size={16} strokeWidth={1.8} aria-hidden />
                }
              />
              {menuOpen ? (
                <div
                  id={menuId}
                  role="menu"
                  aria-label={t("More actions")}
                  className="dt-popover w-52"
                  // .dt-popover anchors left; the trigger sits at the card's
                  // right edge, so the menu hangs from that edge instead.
                  style={{ left: "auto", right: 0 }}
                >
                  <button
                    type="button"
                    role="menuitem"
                    className="dt-menu-item"
                    onClick={() => {
                      setMenuOpen(false);
                      onCopy();
                    }}
                  >
                    <Copy size={15} strokeWidth={1.8} aria-hidden />
                    <span>{t("Copy")}</span>
                  </button>
                  <button
                    type="button"
                    role="menuitem"
                    className="dt-menu-item text-[var(--destructive)]"
                    onClick={() => {
                      setMenuOpen(false);
                      onDelete();
                    }}
                  >
                    <Trash2 size={15} strokeWidth={1.8} aria-hidden />
                    <span>{t("Delete")}</span>
                  </button>
                </div>
              ) : null}
            </div>
          </>
        ) : (
          <IconButton
            size="sm"
            label={t("Copy to mine")}
            onClick={onCopy}
            icon={<Copy size={15} strokeWidth={1.8} aria-hidden />}
          />
        )}
      </div>
      {/* Sits above the text but below the action row: a click anywhere else
          on the card opens the dialog. */}
      <button
        type="button"
        aria-label={`${mine ? t("Edit persona") : t("View persona")}: ${name}`}
        onClick={onOpen}
        className="absolute inset-0 rounded-2xl focus:outline-hidden focus-visible:ring-2 focus-visible:ring-[var(--ring)]"
      />
    </div>
  );
}

export default function PersonasSection() {
  const { t } = useTranslation();

  const [personas, setPersonas] = useState<PersonaInfo[]>([]);
  const [defaultId, setDefaultId] = useState("");
  const [loading, setLoading] = useState(true);
  const [errorMsg, setErrorMsg] = useState<string | null>(null);
  const [editor, setEditor] = useState<EditorState | null>(null);
  const [viewer, setViewer] = useState<ViewerState | null>(null);
  const [pendingDelete, setPendingDelete] = useState<PersonaInfo | null>(null);
  const [deleting, setDeleting] = useState(false);
  const newPersonaRef = useRef<HTMLButtonElement>(null);

  const load = useCallback(async () => {
    setLoading(true);
    setErrorMsg(null);
    try {
      const [items, savedDefault] = await Promise.all([
        listPersonas({ force: true }),
        // An older deployment may not answer this yet; no default is fine.
        getDefaultPersona({ force: true }).catch(() => ""),
      ]);
      setPersonas(items);
      setDefaultId(savedDefault);
    } catch (error) {
      setErrorMsg(error instanceof Error ? error.message : String(error));
    } finally {
      setLoading(false);
    }
  }, []);

  useEffect(() => {
    void load();
  }, [load]);

  const openCreate = useCallback(() => {
    setEditor({
      mode: "create",
      id: null,
      initial: { name: "", description: "", content: "" },
      saving: false,
      error: null,
    });
  }, []);

  const openEdit = useCallback(
    async (persona: PersonaInfo) => {
      try {
        const detail = await getPersona(persona.name);
        setEditor({
          mode: "edit",
          id: persona.name,
          initial: {
            name: detail.display_name,
            description: detail.description,
            // The frontmatter only carries the id and the summary; the editor
            // shows the body, and the server rewrites the header on save.
            content: stripPersonaFrontmatter(detail.content),
          },
          saving: false,
          error: null,
        });
      } catch (error) {
        setErrorMsg(error instanceof Error ? error.message : String(error));
      }
    },
    [],
  );

  const openViewer = useCallback(async (persona: PersonaInfo) => {
    setViewer({ persona, content: "", loading: true, error: null });
    try {
      const detail = await getPersona(persona.name);
      setViewer((current) =>
        current && current.persona.name === persona.name
          ? { ...current, content: detail.content, loading: false }
          : current,
      );
    } catch (error) {
      setViewer((current) =>
        current && current.persona.name === persona.name
          ? {
              ...current,
              loading: false,
              error: error instanceof Error ? error.message : String(error),
            }
          : current,
      );
    }
  }, []);

  /** A built-in persona becomes your own: prefilled, name suffixed. */
  const copyToMine = useCallback(
    async (persona: PersonaInfo, knownContent?: string) => {
      const name = personaLabel(t, persona);
      const description = personaDescription(t, persona);
      setViewer(null);
      try {
        const content =
          knownContent ?? (await getPersona(persona.name)).content;
        setEditor({
          mode: "create",
          id: null,
          initial: {
            name: `${name}${t("personas.copySuffix")}`,
            description,
            content: stripPersonaFrontmatter(content),
          },
          saving: false,
          error: null,
        });
      } catch (error) {
        setErrorMsg(error instanceof Error ? error.message : String(error));
      }
    },
    [t],
  );

  const save = useCallback(
    async (draft: PersonaDraft) => {
      if (!editor) return;
      setEditor({ ...editor, saving: true, error: null });
      try {
        if (editor.mode === "edit" && editor.id) {
          await updatePersona(editor.id, {
            description: draft.description,
            content: draft.content,
            display_name: draft.name,
          });
        } else {
          await createPersona({
            name: draft.name,
            description: draft.description,
            content: draft.content,
          });
        }
        setEditor(null);
        await load();
      } catch (error) {
        setEditor((current) =>
          current
            ? {
                ...current,
                saving: false,
                error: error instanceof Error ? error.message : String(error),
              }
            : current,
        );
      }
    },
    [editor, load],
  );

  /** "" clears the default: the turn goes back to the standard voice. */
  const applyDefault = useCallback(async (slug: string) => {
    setErrorMsg(null);
    try {
      setDefaultId(await setDefaultPersona(slug));
    } catch (error) {
      setErrorMsg(error instanceof Error ? error.message : String(error));
    }
  }, []);

  const confirmDelete = useCallback(async () => {
    if (!pendingDelete) return;
    setDeleting(true);
    try {
      await deletePersona(pendingDelete.name);
      if (defaultId === pendingDelete.name) {
        setDefaultId(await setDefaultPersona(""));
      }
      setPendingDelete(null);
      await load();
    } catch (error) {
      setErrorMsg(error instanceof Error ? error.message : String(error));
    } finally {
      setDeleting(false);
    }
  }, [defaultId, load, pendingDelete]);

  const builtIn = personas.filter((persona) => persona.source === "admin");
  const mine = personas.filter((persona) => persona.source === "user");

  const renderCards = (items: PersonaInfo[]) => (
    <ul className={pageGridClass(2)}>
      {items.map((persona) => (
        <li key={persona.name}>
          <PersonaCard
            persona={persona}
            name={personaLabel(t, persona)}
            description={personaDescription(t, persona)}
            isDefault={defaultId === persona.name}
            onOpen={() =>
              void (persona.source === "user"
                ? openEdit(persona)
                : openViewer(persona))
            }
            onSetDefault={() => void applyDefault(persona.name)}
            onClearDefault={() => void applyDefault("")}
            onCopy={() => void copyToMine(persona)}
            onDelete={() => setPendingDelete(persona)}
          />
        </li>
      ))}
    </ul>
  );

  return (
    <div className="space-y-6">
      <SpaceSectionHeader
        title={t("Personas")}
        action={
          <button
            ref={newPersonaRef}
            type="button"
            onClick={openCreate}
            className={`${pageActionClass("primary")} min-h-11`}
          >
            <Plus size={14} strokeWidth={2} />
            {t("New persona")}
          </button>
        }
      />

      {errorMsg ? (
        <div
          role="alert"
          className="rounded-lg border border-[var(--destructive)] bg-[var(--destructive-surface)] px-3 py-2 text-[12.5px] text-[var(--destructive-surface-foreground)]"
        >
          {errorMsg}
        </div>
      ) : null}

      {loading ? (
        <div className="flex items-center justify-center py-16">
          <Loader2 className="h-4 w-4 animate-spin text-[var(--muted-foreground)]" />
        </div>
      ) : (
        <>
          {builtIn.length ? (
            <section>
              <h2 className="mb-2 text-[13px] font-semibold text-[var(--muted-foreground)]">
                {t("Built-in")}
              </h2>
              {renderCards(builtIn)}
            </section>
          ) : null}

          <section>
            <h2 className="mb-2 text-[13px] font-semibold text-[var(--muted-foreground)]">
              {t("Mine")}
            </h2>
            {mine.length ? (
              renderCards(mine)
            ) : (
              <div className="rounded-2xl border border-dashed border-[var(--border)] bg-[var(--card)]/40 px-6 py-12 text-center">
                <div className="mx-auto mb-3 flex h-10 w-10 items-center justify-center rounded-xl bg-[var(--muted)] text-[var(--muted-foreground)]">
                  <Sparkles size={18} />
                </div>
                <p className="text-[14px] font-medium text-[var(--foreground)]">
                  {t("No personas of your own yet")}
                </p>
                <p className="mx-auto mt-1 max-w-sm text-[12.5px] leading-relaxed text-[var(--muted-foreground)]">
                  {t(
                    "Create one, or copy a built-in persona and make it yours.",
                  )}
                </p>
              </div>
            )}
          </section>
        </>
      )}

      {editor ? (
        <PersonaEditorDialog
          key={`${editor.mode}:${editor.id ?? "new"}`}
          mode={editor.mode}
          initial={editor.initial}
          saving={editor.saving}
          error={editor.error}
          onSave={(draft) => void save(draft)}
          onClose={() => setEditor(null)}
          returnFocusRef={newPersonaRef}
        />
      ) : null}

      {viewer ? (
        <PersonaViewerDialog
          displayName={personaLabel(t, viewer.persona)}
          description={personaDescription(t, viewer.persona)}
          content={viewer.content}
          loading={viewer.loading}
          error={viewer.error}
          onClose={() => setViewer(null)}
          onCopy={() =>
            void copyToMine(
              viewer.persona,
              viewer.loading || viewer.error ? undefined : viewer.content,
            )
          }
        />
      ) : null}

      <ConfirmDialog
        open={Boolean(pendingDelete)}
        title={t("Delete persona?")}
        confirmLabel={t("Delete")}
        tone="danger"
        busy={deleting}
        onConfirm={() => void confirmDelete()}
        onCancel={() => setPendingDelete(null)}
      >
        {t("“{{name}}” will be deleted.", {
          name: pendingDelete ? personaLabel(t, pendingDelete) : "",
        })}
      </ConfirmDialog>
    </div>
  );
}
