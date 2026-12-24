// MIT-licensed project file (not derived from DeepTutor sources).
"use client";

import { useEffect, useId, useRef, useState, type ReactNode, type RefObject } from "react";
import { createPortal } from "react-dom";
import {
  BookOpenCheck,
  Check,
  ChevronDown,
  ChevronLeft,
  ChevronRight,
  Database,
  Globe,
  MessageSquareText,
  Paperclip,
  Plus,
} from "lucide-react";
import Link from "next/link";
import { useTranslation } from "react-i18next";

import { useDevice } from "@/hooks/useDevice";
import { listPersonas, type PersonaInfo } from "@/lib/personas-api";
import { personaDescription, personaLabel } from "@/lib/persona-display";
import Tooltip from "@/shared/ui/Tooltip";

import { useTmMenu } from "./useTmMenu";

/**
 * The Gradus composer's controls: ＋, the mode and
 * the persona on the left; the model and send on the right. Web search is a
 * switch inside ＋ (on by default).
 *
 * Learning mode runs the teaching pipeline, which picks its own model and
 * falls back to web retrieval by itself, so there the model reads
 * 「教学模型」 and cannot be changed, and ＋ has no web search switch.
 *
 * On a phone the menus open as bottom sheets (docs/design-guidelines.md).
 */

export type ComposerMode = "normal" | "learning";

export interface GradusComposerOptions {
  mode: ComposerMode;
  /**
   * Offered only where the mode can change: a conversation not yet started.
   * Without it the mode is shown as plain text.
   */
  onModeChange?: (mode: ComposerMode) => void;
  /** The web search switch; null or absent when web search is not available. */
  webSearch?: { on: boolean; onChange: (on: boolean) => void } | null;
  /**
   * The conversation's persona ("" is the default voice). Without `onChange`
   * the chip is shown greyed with `disabledReason`, which a tap reveals.
   */
  persona?: { value: string; onChange?: (persona: string) => void; disabledReason?: string };
}

const MODES: readonly { value: ComposerMode; label: string }[] = [
  { value: "normal", label: "shell.composer.normalMode" },
  { value: "learning", label: "shell.composer.learningMode" },
];

/**
 * Where a composer menu opens: above its button on a wide screen, as a sheet
 * along the bottom of the screen on a phone (portalled, so no ancestor's
 * containment or clipping can hold it).
 */
function MenuSurface({
  id,
  label,
  menuRef,
  onClose,
  className = "",
  children,
}: {
  id: string;
  label: string;
  menuRef: RefObject<HTMLDivElement | null>;
  onClose: () => void;
  className?: string;
  children: ReactNode;
}) {
  const { isMobile } = useDevice();
  const menu = (
    <div
      ref={menuRef}
      id={id}
      role="menu"
      aria-label={label}
      className={`dt-popover tm-composer-popover${isMobile ? " is-sheet" : ""} ${className}`.trim()}
    >
      {children}
    </div>
  );
  if (!isMobile || typeof document === "undefined") return menu;
  return createPortal(
    <>
      <div className="tm-sheet-scrim" aria-hidden onClick={onClose} />
      {menu}
    </>,
    document.body,
  );
}

export function ModeControl({
  mode,
  onModeChange,
  disabled = false,
}: {
  mode: ComposerMode;
  onModeChange?: (mode: ComposerMode) => void;
  disabled?: boolean;
}) {
  const { t } = useTranslation();
  const [open, setOpen] = useState(false);
  const { rootRef, menuRef } = useTmMenu<HTMLDivElement>(open, setOpen);
  const menuId = useId();
  const label = t(mode === "learning" ? "shell.composer.learningMode" : "shell.composer.normalMode");

  if (!onModeChange) {
    // A started conversation keeps its mode. It reads as the same chip
    // but is a plain label: nothing here can change, so it offers no control.
    return (
      <span
        className="tm-composer-mode is-static"
        data-mode={mode}
        aria-disabled="true"
        aria-label={t("shell.composer.modeLabel", { mode: label })}
      >
        <span>{label}</span>
      </span>
    );
  }

  return (
    <div ref={rootRef} className="tm-composer-menu">
      <button
        type="button"
        className="tm-composer-mode"
        data-mode={mode}
        aria-haspopup="menu"
        aria-expanded={open}
        aria-controls={open ? menuId : undefined}
        aria-label={t("shell.composer.modeLabel", { mode: label })}
        disabled={disabled}
        onClick={() => setOpen((value) => !value)}
      >
        <span>{label}</span>
        <ChevronDown size={14} strokeWidth={1.8} aria-hidden />
      </button>
      {open && (
        <MenuSurface id={menuId} label={t("shell.composer.mode")} menuRef={menuRef} onClose={() => setOpen(false)}>
          {MODES.map((item) => {
            const checked = item.value === mode;
            return (
              <button
                key={item.value}
                type="button"
                role="menuitemradio"
                aria-checked={checked}
                className="dt-menu-item"
                onClick={() => {
                  setOpen(false);
                  if (!checked) onModeChange(item.value);
                }}
              >
                <span className="tm-mode-text">{t(item.label)}</span>
                {checked ? <Check size={15} strokeWidth={2} aria-hidden /> : null}
              </button>
            );
          })}
        </MenuSurface>
      )}
    </div>
  );
}

/** The avatar a persona has until personas carry pictures: its first character. */
function PersonaAvatar({ name }: { name: string }) {
  return (
    <span className="tm-persona-avatar" aria-hidden>
      {Array.from(name.trim())[0] ?? "?"}
    </span>
  );
}

/**
 * The persona chip: the conversation's persona, chosen from a menu; it
 * applies from the next reply. "Manage personas" leads to the persona page.
 * Without `onChange` (learning mode, until the tutor takes personas) it is
 * greyed but can still be opened, to say why — not by hover alone.
 */
export function PersonaControl({
  value,
  onChange,
  disabledReason,
}: {
  value: string;
  onChange?: (persona: string) => void;
  disabledReason?: string;
}) {
  const { t } = useTranslation();
  const [open, setOpen] = useState(false);
  const [personas, setPersonas] = useState<PersonaInfo[] | null>(null);
  const [failed, setFailed] = useState(false);
  const { rootRef, menuRef } = useTmMenu<HTMLDivElement>(open, setOpen, { ready: personas !== null || failed });
  const menuId = useId();
  const enabled = Boolean(onChange);

  useEffect(() => {
    // Loaded as soon as there is a persona to name — not on first open — so
    // the chip can show the persona's name instead of the stored id.
    // The default voice needs no list.
    if (!enabled || personas) return;
    if (!open && !value) return;
    let alive = true;
    // Client-cached by the personas API.
    listPersonas()
      .then((list) => {
        if (alive) setPersonas(list);
      })
      .catch(() => {
        if (alive) setFailed(true);
      });
    return () => {
      alive = false;
    };
  }, [enabled, open, personas, value]);

  const selected = value ? personas?.find((item) => item.name === value) : undefined;
  // Until the list arrives its name is unknown; "…" says so without ever
  // printing the id. A list that never arrives keeps it: the default copy
  // would claim there is no persona, which is not what a failed read means.
  const label = !value
    ? t("shell.persona.default")
    : selected
      ? personaLabel(t, selected)
      : personas === null
        ? "…"
        : t("shell.persona.default");
  const options = [
    { name: "", label: t("shell.persona.default"), description: t("shell.persona.defaultDescription") },
    ...(personas ?? []).map((persona) => ({
      name: persona.name,
      label: personaLabel(t, persona),
      description: personaDescription(t, persona),
    })),
  ];

  if (!enabled) {
    return (
      <div ref={rootRef} className="tm-composer-menu">
        <button
          type="button"
          className="tm-composer-persona is-unavailable"
          aria-disabled="true"
          aria-expanded={open}
          aria-controls={open ? menuId : undefined}
          aria-label={t("shell.persona.chipLabel", { name: label })}
          onClick={() => setOpen((current) => !current)}
        >
          <PersonaAvatar name={label} />
          <span className="tm-composer-persona-name">{label}</span>
        </button>
        {open ? (
          <ReasonSurface id={menuId} label={t("shell.persona.title")} onClose={() => setOpen(false)}>
            {disabledReason}
          </ReasonSurface>
        ) : null}
      </div>
    );
  }

  return (
    <div ref={rootRef} className="tm-composer-menu">
      <button
        type="button"
        className="tm-composer-persona"
        aria-haspopup="menu"
        aria-expanded={open}
        aria-controls={open ? menuId : undefined}
        aria-label={t("shell.persona.chipLabel", { name: label })}
        onClick={() => setOpen((current) => !current)}
      >
        <PersonaAvatar name={label} />
        <span className="tm-composer-persona-name">{label}</span>
        <ChevronDown size={14} strokeWidth={1.8} aria-hidden />
      </button>
      {open && (
        <MenuSurface
          id={menuId}
          label={t("shell.persona.title")}
          menuRef={menuRef}
          onClose={() => setOpen(false)}
          className="tm-persona-menu"
        >
          {options.map((option) => {
            const checked = option.name === value;
            return (
              <button
                key={option.name || "default"}
                type="button"
                role="menuitemradio"
                aria-checked={checked}
                className="dt-menu-item tm-persona-item"
                onClick={() => {
                  setOpen(false);
                  if (!checked) onChange?.(option.name);
                }}
              >
                <PersonaAvatar name={option.label} />
                <span className="tm-persona-text">
                  <span className="tm-persona-label">{option.label}</span>
                  {option.description ? <span className="tm-persona-description">{option.description}</span> : null}
                </span>
                {checked ? <Check size={15} strokeWidth={2} aria-hidden /> : null}
              </button>
            );
          })}
          <div role="separator" className="dt-menu-divider" />
          <Link role="menuitem" href="/space/personas" prefetch={false} className="dt-menu-item" onClick={() => setOpen(false)}>
            <span className="flex-1">{t("shell.persona.manage")}</span>
          </Link>
        </MenuSurface>
      )}
    </div>
  );
}

/** A short explanation opened from a control (not a menu): above it, or a sheet on a phone. */
function ReasonSurface({
  id,
  label,
  onClose,
  children,
}: {
  id: string;
  label: string;
  onClose: () => void;
  children: ReactNode;
}) {
  const { isMobile } = useDevice();
  const body = (
    <div id={id} role="dialog" aria-label={label} className={`dt-popover tm-composer-popover tm-reason${isMobile ? " is-sheet" : ""}`}>
      <p className="tm-reason-title">{label}</p>
      <p className="tm-reason-text">{children}</p>
    </div>
  );
  useEffect(() => {
    const onKey = (event: KeyboardEvent) => {
      if (event.key === "Escape") onClose();
    };
    document.addEventListener("keydown", onKey);
    return () => document.removeEventListener("keydown", onKey);
  }, [onClose]);
  if (!isMobile || typeof document === "undefined") return body;
  return createPortal(
    <>
      <div className="tm-sheet-scrim" aria-hidden onClick={onClose} />
      {body}
    </>,
    document.body,
  );
}

/** The left of the Gradus toolbar: ＋ (with the web search switch inside), the mode, the persona. */
export function GradusControls({
  options,
  plus,
  disabled = false,
}: {
  options: GradusComposerOptions;
  plus: Parameters<typeof PlusMenu>[0];
  /** A turn is running: the mode cannot change now. */
  disabled?: boolean;
}) {
  return (
    <>
      <PlusMenu {...plus} webSearch={options.mode === "normal" ? options.webSearch : null} />
      <ModeControl mode={options.mode} onModeChange={options.onModeChange} disabled={disabled} />
      {options.persona ? (
        <PersonaControl
          value={options.persona.value}
          onChange={options.persona.onChange}
          disabledReason={options.persona.disabledReason}
        />
      ) : null}
    </>
  );
}

/** Learning mode's model: chosen by the teaching pipeline, not by the learner. */
export function TeachingModel() {
  const { t } = useTranslation();
  return <span className="tm-composer-model">{t("shell.composer.teachingModel")}</span>;
}

export interface PlusMenuKnowledge {
  bases: readonly { id?: string; name: string }[];
  selected: readonly string[];
  onToggle: (name: string) => void;
}

const KNOWLEDGE_ITEM = "data-tm-knowledge";

/**
 * The ＋ menu: add a file, choose knowledge bases, or refer to an
 * earlier chat, a notebook or the question bank. Each reference opens the
 * picker the composer already has. Knowledge bases are a submenu: → or Enter
 * opens it, ← or Escape goes back to 「知识库」.
 */
export function PlusMenu({
  onAttach,
  onHistory,
  onQuestionBank,
  knowledge,
  webSearch,
  disabled = false,
}: {
  onAttach: () => void;
  onHistory: () => void;
  onQuestionBank: () => void;
  knowledge?: PlusMenuKnowledge | null;
  /** Normal mode, where search is available: the web search switch. */
  webSearch?: { on: boolean; onChange: (on: boolean) => void } | null;
  disabled?: boolean;
}) {
  const { t } = useTranslation();
  const [open, setOpen] = useState(false);
  const [view, setView] = useState<"root" | "knowledge">("root");
  const returnToKnowledge = useRef(false);
  const backToRoot = () => {
    returnToKnowledge.current = true;
    setView("root");
  };
  const { rootRef, menuRef } = useTmMenu<HTMLDivElement>(open, setOpen, {
    view,
    onBack: () => {
      if (view !== "knowledge") return false;
      backToRoot();
      return true;
    },
  });
  const menuId = useId();
  const showKnowledge = Boolean(knowledge && knowledge.bases.length > 0);
  const selectedCount = knowledge?.selected.length ?? 0;

  // Back from the submenu, focus returns to the item that opened it (after
  // the menu hook has focused the first item of the swapped list).
  useEffect(() => {
    if (!open || view !== "root" || !returnToKnowledge.current) return;
    returnToKnowledge.current = false;
    menuRef.current?.querySelector<HTMLElement>(`[${KNOWLEDGE_ITEM}]`)?.focus();
  }, [menuRef, open, view]);

  const run = (action: () => void) => () => {
    setOpen(false);
    action();
  };

  return (
    <div ref={rootRef} className="tm-composer-menu">
      <Tooltip label={t("shell.composer.add")} side="top" suppressed={open}>
        <button
          type="button"
          className="tm-composer-icon"
          aria-haspopup="menu"
          aria-expanded={open}
          aria-controls={open ? menuId : undefined}
          aria-label={t("shell.composer.add")}
          disabled={disabled}
          onClick={() => {
            setView("root");
            setOpen((value) => !value);
          }}
        >
          <Plus size={18} strokeWidth={1.8} aria-hidden />
        </button>
      </Tooltip>
      {open && (
        <MenuSurface
          id={menuId}
          label={view === "knowledge" ? t("shell.composer.knowledgeBases") : t("shell.composer.add")}
          menuRef={menuRef}
          onClose={() => setOpen(false)}
        >
          {view === "knowledge" && knowledge ? (
            <>
              <button
                type="button"
                role="menuitem"
                className="dt-menu-item is-quiet"
                onClick={backToRoot}
              >
                <ChevronLeft size={16} strokeWidth={1.7} aria-hidden />
                <span>{t("shell.back")}</span>
              </button>
              <div role="separator" className="dt-menu-divider" />
              {knowledge.bases.map((base) => {
                const checked = knowledge.selected.includes(base.name);
                return (
                  <button
                    key={base.id ?? base.name}
                    type="button"
                    role="menuitemcheckbox"
                    aria-checked={checked}
                    className="dt-menu-item"
                    onClick={() => knowledge.onToggle(base.name)}
                  >
                    <span className="min-w-0 flex-1 truncate">{base.name}</span>
                    {checked ? <Check size={15} strokeWidth={2} aria-hidden /> : null}
                  </button>
                );
              })}
            </>
          ) : (
            <>
              <button type="button" role="menuitem" className="dt-menu-item" onClick={run(onAttach)}>
                <Paperclip size={16} strokeWidth={1.6} aria-hidden />
                <span>{t("shell.composer.uploadFile")}</span>
              </button>
              {showKnowledge && (
                <button
                  type="button"
                  role="menuitem"
                  aria-haspopup="menu"
                  className="dt-menu-item"
                  {...{ [KNOWLEDGE_ITEM]: "" }}
                  onClick={() => setView("knowledge")}
                  onKeyDown={(event) => {
                    if (event.key !== "ArrowRight") return;
                    event.preventDefault();
                    setView("knowledge");
                  }}
                >
                  <Database size={16} strokeWidth={1.6} aria-hidden />
                  <span className="flex-1">{t("shell.composer.knowledgeBases")}</span>
                  {selectedCount > 0 ? (
                    <span className="tm-menu-count">{t("shell.composer.selectedCount", { count: selectedCount })}</span>
                  ) : null}
                  <ChevronRight size={16} strokeWidth={1.7} aria-hidden />
                </button>
              )}
              {webSearch ? (
                // A switch, not an action: the menu stays open to show its state.
                <button
                  type="button"
                  role="menuitemcheckbox"
                  aria-checked={webSearch.on}
                  className="dt-menu-item"
                  onClick={() => webSearch.onChange(!webSearch.on)}
                >
                  <Globe size={16} strokeWidth={1.6} aria-hidden />
                  <span className="flex-1">{t("shell.composer.webSearch")}</span>
                  <span className="tm-switch" data-on={webSearch.on || undefined} aria-hidden />
                </button>
              ) : null}
              <div role="separator" className="dt-menu-divider" />
              <button type="button" role="menuitem" className="dt-menu-item" onClick={run(onHistory)}>
                <MessageSquareText size={16} strokeWidth={1.6} aria-hidden />
                <span>{t("shell.composer.referChat")}</span>
              </button>
              <button type="button" role="menuitem" className="dt-menu-item" onClick={run(onQuestionBank)}>
                <BookOpenCheck size={16} strokeWidth={1.6} aria-hidden />
                <span>{t("shell.composer.referQuestionBank")}</span>
              </button>
            </>
          )}
        </MenuSurface>
      )}
    </div>
  );
}
