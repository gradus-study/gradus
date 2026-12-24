// MIT-licensed project file (not derived from DeepTutor sources).
"use client";

import { AlertCircle } from "lucide-react";
import {
  useCallback,
  useEffect,
  useLayoutEffect,
  useRef,
  useState,
  type KeyboardEvent,
  type ReactNode,
  type SelectHTMLAttributes,
} from "react";
import { useTranslation } from "react-i18next";

import { SettingRow, inputClass } from "./shared";

export interface FieldSaveFeedbackState {
  status: "idle" | "saving" | "error";
  message: string | null;
}

const IDLE_FEEDBACK: FieldSaveFeedbackState = {
  status: "idle",
  message: null,
};

/**
 * Tracks transient save feedback (`saving` while in-flight, or `error` on failure)
 * beside an individual settings control. Successful saves return silently to `idle`.
 */
export function useFieldSaveFeedback() {
  const { t } = useTranslation("app");
  const [feedback, setFeedback] =
    useState<FieldSaveFeedbackState>(IDLE_FEEDBACK);
  const generationRef = useRef(0);
  const mountedRef = useRef(true);

  useEffect(() => {
    mountedRef.current = true;
    return () => {
      mountedRef.current = false;
    };
  }, []);

  const setSaving = useCallback(() => {
    generationRef.current += 1;
    setFeedback({ status: "saving", message: null });
    return generationRef.current;
  }, []);

  const setIdle = useCallback((generation?: number) => {
    if (generation !== undefined && generation !== generationRef.current) {
      return;
    }
    setFeedback(IDLE_FEEDBACK);
  }, []);

  const setError = useCallback((message: string, generation?: number) => {
    if (generation !== undefined && generation !== generationRef.current) {
      return;
    }
    setFeedback({ status: "error", message });
  }, []);

  const resetFeedback = useCallback(() => {
    generationRef.current += 1;
    setFeedback(IDLE_FEEDBACK);
  }, []);

  const runSave = useCallback(
    async (
      task: () => Promise<void>,
      options?: {
        onErrorRevert?: () => void;
        fallbackError?: string;
      },
    ): Promise<boolean> => {
      const generation = setSaving();
      try {
        await task();
        if (!mountedRef.current || generation !== generationRef.current) {
          return true;
        }
        setIdle(generation);
        return true;
      } catch (err) {
        options?.onErrorRevert?.();
        if (!mountedRef.current || generation !== generationRef.current) {
          return false;
        }
        const message =
          err instanceof Error && err.message.trim()
            ? err.message
            : (options?.fallbackError ?? t("Could not save."));
        setError(message, generation);
        return false;
      }
    },
    [setError, setIdle, setSaving, t],
  );

  return {
    feedback,
    setSaving,
    setIdle,
    setError,
    resetFeedback,
    runSave,
  };
}

/**
 * Lightweight inline error alert rendered adjacent to an interactive field.
 */
export function FieldSaveStatus({
  feedback,
  className = "",
}: {
  feedback: FieldSaveFeedbackState;
  className?: string;
}) {
  const { t } = useTranslation("app");

  if (feedback.status !== "error") return null;

  return (
    <span
      role="alert"
      className={`inline-flex items-center gap-1 text-xs text-[var(--destructive)] ${className}`.trim()}
    >
      <AlertCircle size={12} className="shrink-0" aria-hidden="true" />
      <span>{feedback.message ?? t("Could not save.")}</span>
    </span>
  );
}

export type InlineFieldCommitMode = "confirm" | "blur";

export interface UseInlineFieldEditOptions {
  /** Authoritative value currently persisted on the server. */
  value: string;
  /**
   * Commit mode:
   * - `"confirm"` (default): explicit Apply / Cancel buttons + Enter / Esc; blur does not save.
   * - `"blur"`: no Apply / Cancel buttons; Enter or blur validates and saves, Esc reverts.
   */
  commitMode?: InlineFieldCommitMode;
  /** Optional synchronous validator run on commit; returns error message or null. */
  validate?: (nextValue: string) => string | null;
  /** Async save handler; throwing reverts the field back to the server value. */
  onCommit: (nextValue: string) => Promise<void>;
  /** Reset local input back to `value` after commit succeeds (useful for write-only secrets). */
  clearAfterCommit?: boolean;
}

/**
 * Manages field-level WYSIWYG text editing in either explicit `"confirm"` mode
 * (`Apply` / `Cancel`, Enter / Esc) or `"blur"` mode (save on blur / Enter, Esc reverts).
 */
export function useInlineFieldEdit({
  value,
  commitMode = "confirm",
  validate,
  onCommit,
  clearAfterCommit = false,
}: UseInlineFieldEditOptions) {
  const [draftValue, setDraftValueState] = useState(value);
  const [prevServerValue, setPrevServerValue] = useState(value);
  const { feedback, setError, resetFeedback, runSave } =
    useFieldSaveFeedback();
  const savingRef = useRef(false);
  const serverValueRef = useRef(value);

  useEffect(() => {
    serverValueRef.current = value;
  }, [value]);

  // Keep the displayed input synchronized when the server value updates externally.
  if (value !== prevServerValue) {
    setPrevServerValue(value);
    setDraftValueState(value);
  }

  const isDirty = draftValue !== value;
  const isSaving = feedback.status === "saving";

  const setDraftValue = useCallback(
    (next: string) => {
      setDraftValueState(next);
      if (feedback.status !== "idle") {
        resetFeedback();
      }
    },
    [feedback.status, resetFeedback],
  );

  const cancel = useCallback(() => {
    setDraftValueState(serverValueRef.current);
    resetFeedback();
  }, [resetFeedback]);

  const apply = useCallback(async (): Promise<boolean> => {
    if (savingRef.current || isSaving) return false;
    if (!isDirty) return true;
    const validationError = validate?.(draftValue) ?? null;
    if (validationError) {
      if (commitMode === "blur") {
        setDraftValueState(serverValueRef.current);
      }
      setError(validationError);
      return false;
    }
    savingRef.current = true;
    try {
      const ok = await runSave(
        async () => {
          await onCommit(draftValue);
        },
        {
          onErrorRevert: () => {
            setDraftValueState(serverValueRef.current);
          },
        },
      );
      if (ok && clearAfterCommit) {
        setDraftValueState(serverValueRef.current);
      }
      return ok;
    } finally {
      savingRef.current = false;
    }
  }, [
    clearAfterCommit,
    commitMode,
    draftValue,
    isDirty,
    isSaving,
    onCommit,
    runSave,
    setError,
    validate,
  ]);

  const handleBlur = useCallback(() => {
    if (commitMode !== "blur") return;
    if (savingRef.current || isSaving || !isDirty) return;
    // Switching to another window also blurs the field; keep a half-typed
    // value until the user actually leaves the field inside the page.
    if (typeof document !== "undefined" && !document.hasFocus()) return;
    void apply();
  }, [apply, commitMode, isDirty, isSaving]);

  const handleKeyDown = useCallback(
    (
      event: KeyboardEvent<HTMLInputElement | HTMLTextAreaElement>,
      options?: { multiline?: boolean },
    ) => {
      if (event.key === "Escape") {
        if (
          (isDirty || feedback.status === "error") &&
          !savingRef.current &&
          !isSaving
        ) {
          event.preventDefault();
          cancel();
        }
        return;
      }
      if (
        !options?.multiline &&
        event.key === "Enter" &&
        !event.nativeEvent.isComposing
      ) {
        event.preventDefault();
        if (isDirty) {
          void apply();
        }
      }
    },
    [apply, cancel, feedback.status, isDirty, isSaving],
  );

  return {
    draftValue,
    setDraftValue,
    isDirty,
    isSaving,
    feedback,
    apply,
    cancel,
    handleBlur,
    handleKeyDown,
  };
}

/**
 * Compact Apply / Cancel action buttons shown only when a text field differs from server state.
 */
export function InlineFieldActions({
  dirty,
  saving,
  disabled = false,
  onApply,
  onCancel,
}: {
  dirty: boolean;
  saving: boolean;
  disabled?: boolean;
  onApply: () => void;
  onCancel: () => void;
}) {
  const { t } = useTranslation("app");

  if (!dirty && !saving) return null;

  return (
    <div className="flex shrink-0 items-center gap-1.5">
      <button
        type="button"
        disabled={disabled || saving || !dirty}
        onClick={onApply}
        className="rounded-md bg-[var(--primary)] px-2.5 py-1.5 text-xs font-medium text-[var(--primary-foreground)] transition-colors hover:bg-[var(--primary-hover)] disabled:cursor-not-allowed disabled:opacity-50"
      >
        {t("Apply")}
      </button>
      <button
        type="button"
        disabled={disabled || saving}
        onClick={onCancel}
        className="rounded-md border border-[var(--border)] bg-[var(--background)] px-2.5 py-1.5 text-xs font-medium text-[var(--foreground)] transition-colors hover:bg-[var(--muted)] disabled:cursor-not-allowed disabled:opacity-50"
      >
        {t("Cancel")}
      </button>
    </div>
  );
}

export interface InlineTextConfirmFieldProps {
  value: string;
  onCommit: (nextValue: string) => Promise<void>;
  commitMode?: InlineFieldCommitMode;
  validate?: (nextValue: string) => string | null;
  clearAfterCommit?: boolean;
  multiline?: boolean;
  rows?: number;
  id?: string;
  name?: string;
  type?: "text" | "url" | "number" | "password";
  placeholder?: string;
  ariaLabel?: string;
  disabled?: boolean;
  min?: number;
  max?: number;
  step?: number | string;
  autoComplete?: string;
  inputMode?: "text" | "numeric" | "decimal" | "url" | "email";
  className?: string;
  wrapperClassName?: string;
  trailing?: ReactNode;
}

/**
 * Shared settings text/number/textarea field supporting explicit Apply/Cancel
 * confirmation (`commitMode="confirm"`) or blur/Enter commit (`commitMode="blur"`).
 */
export function InlineTextConfirmField({
  value,
  onCommit,
  commitMode = "confirm",
  validate,
  clearAfterCommit = false,
  multiline = false,
  rows = 3,
  id,
  name,
  type = "text",
  placeholder,
  ariaLabel,
  disabled = false,
  min,
  max,
  step,
  autoComplete,
  inputMode,
  className,
  wrapperClassName = "",
  trailing,
}: InlineTextConfirmFieldProps) {
  const {
    draftValue,
    setDraftValue,
    isDirty,
    isSaving,
    feedback,
    apply,
    cancel,
    handleBlur,
    handleKeyDown,
  } = useInlineFieldEdit({
    value,
    commitMode,
    validate,
    onCommit,
    clearAfterCommit,
  });

  const controlClass = className ?? inputClass;

  return (
    <div className={`space-y-1.5 ${wrapperClassName}`.trim()}>
      <div
        className={
          multiline
            ? "flex flex-col gap-2 sm:flex-row sm:items-start"
            : "flex flex-wrap items-center gap-2"
        }
      >
        <div className="relative min-w-0 flex-1">
          {multiline ? (
            <textarea
              id={id}
              name={name}
              rows={rows}
              value={draftValue}
              disabled={disabled}
              readOnly={isSaving}
              aria-busy={isSaving || undefined}
              placeholder={placeholder}
              aria-label={ariaLabel}
              aria-invalid={feedback.status === "error" || undefined}
              onChange={(event) => setDraftValue(event.target.value)}
              onBlur={handleBlur}
              onKeyDown={(event) => handleKeyDown(event, { multiline: true })}
              className={controlClass}
            />
          ) : (
            <input
              id={id}
              name={name}
              type={type}
              min={min}
              max={max}
              step={step}
              autoComplete={autoComplete}
              inputMode={inputMode}
              value={draftValue}
              disabled={disabled}
              readOnly={isSaving}
              aria-busy={isSaving || undefined}
              placeholder={placeholder}
              aria-label={ariaLabel}
              aria-invalid={feedback.status === "error" || undefined}
              onChange={(event) => setDraftValue(event.target.value)}
              onBlur={handleBlur}
              onKeyDown={(event) => handleKeyDown(event, { multiline: false })}
              className={controlClass}
            />
          )}
        </div>
        {trailing}
        {commitMode === "confirm" && (
          <InlineFieldActions
            dirty={isDirty}
            saving={isSaving}
            disabled={disabled}
            onApply={() => {
              void apply();
            }}
            onCancel={cancel}
          />
        )}
      </div>
      <FieldSaveStatus feedback={feedback} />
    </div>
  );
}

/** Validates numeric text input against optional bounds, returning a localized error or null. */
export function useNumberValidator(options: {
  min?: number;
  max?: number;
  integer?: boolean;
}) {
  const { t } = useTranslation("app");
  const { min, max, integer = false } = options;

  return useCallback(
    (raw: string): string | null => {
      const trimmed = raw.trim();
      if (!trimmed) return t("Enter a valid number.");
      const parsed = Number(trimmed);
      if (!Number.isFinite(parsed)) return t("Enter a valid number.");
      if (integer && !Number.isInteger(parsed)) return t("Enter a valid number.");
      if (min !== undefined && max !== undefined && (parsed < min || parsed > max)) {
        return t("Must be between {{min}} and {{max}}.", { min, max });
      }
      if (min !== undefined && parsed < min) {
        return t("Must be at least {{min}}.", { min });
      }
      if (max !== undefined && parsed > max) {
        return t("Must be at most {{max}}.", { max });
      }
      return null;
    },
    [integer, max, min, t],
  );
}

/**
 * Settings row containing a numeric input with inline validation and field-level error feedback.
 */
export function InlineNumberSettingRow({
  label,
  help,
  value,
  onCommit,
  commitMode = "confirm",
  min,
  max,
  step = 1,
  isFloat = false,
  inputWidthClass = "w-28",
  disabled = false,
}: {
  label: string;
  help?: string;
  value: number;
  onCommit: (nextValue: number) => Promise<void>;
  commitMode?: InlineFieldCommitMode;
  min?: number;
  max?: number;
  step?: number;
  isFloat?: boolean;
  inputWidthClass?: string;
  disabled?: boolean;
}) {
  const validate = useNumberValidator({ min, max, integer: !isFloat });

  return (
    <SettingRow
      title={label}
      description={help}
      control={
        <InlineTextConfirmField
          type="number"
          commitMode={commitMode}
          min={min}
          max={max}
          step={step}
          ariaLabel={label}
          disabled={disabled}
          value={String(value)}
          validate={validate}
          className={`${inputClass} ${inputWidthClass} text-right`}
          onCommit={async (raw) => {
            const parsed = isFloat
              ? parseFloat(raw.trim())
              : parseInt(raw.trim(), 10);
            await onCommit(parsed);
          }}
        />
      }
    />
  );
}

/**
 * Settings row with a boolean switch that commits immediately on click and shows
 * transient inline feedback.
 */
export function ImmediateToggleSettingRow({
  label,
  help,
  value,
  onCommit,
  disabled = false,
}: {
  label: string;
  help?: string;
  value: boolean;
  onCommit: (nextValue: boolean) => Promise<void>;
  disabled?: boolean;
}) {
  const { feedback, runSave } = useFieldSaveFeedback();
  const busy = disabled || feedback.status === "saving";

  return (
    <SettingRow
      title={label}
      description={help}
      control={
        <div className="flex flex-col items-end gap-1.5">
          <button
            type="button"
            role="switch"
            aria-label={label}
            aria-checked={value}
            disabled={busy}
            onClick={() => {
              void runSave(() => onCommit(!value));
            }}
            className={
              "relative inline-flex h-5 w-9 items-center rounded-full transition disabled:cursor-not-allowed disabled:opacity-50 " +
              (value ? "bg-[var(--primary)]" : "bg-[var(--muted)]")
            }
          >
            <span
              className={
                "inline-block h-4 w-4 transform rounded-full bg-white shadow transition " +
                (value ? "translate-x-4" : "translate-x-0.5")
              }
            />
          </button>
          <FieldSaveStatus feedback={feedback} />
        </div>
      }
    />
  );
}

/**
 * Settings row with mutually exclusive option buttons that commit immediately on click.
 */
export function ImmediateSegmentedSettingRow({
  label,
  help,
  value,
  options,
  onCommit,
  disabled = false,
}: {
  label: string;
  help?: string;
  value: string;
  options: { value: string; label: string }[];
  onCommit: (nextValue: string) => Promise<void>;
  disabled?: boolean;
}) {
  const { feedback, runSave } = useFieldSaveFeedback();
  const busy = disabled || feedback.status === "saving";

  return (
    <SettingRow
      title={label}
      description={help}
      control={
        <div className="flex flex-col items-end gap-1.5">
          <div className="flex gap-0.5 rounded-lg bg-[var(--muted)] p-0.5">
            {options.map((option) => (
              <button
                key={option.value}
                type="button"
                disabled={busy}
                onClick={() => {
                  if (option.value === value) return;
                  void runSave(() => onCommit(option.value));
                }}
                className={
                  "rounded-md px-2.5 py-1 text-[12px] transition-all disabled:cursor-not-allowed disabled:opacity-60 " +
                  (value === option.value
                    ? "bg-[var(--card)] font-medium text-[var(--foreground)] shadow-sm"
                    : "text-[var(--muted-foreground)] hover:text-[var(--foreground)]")
                }
              >
                {option.label}
              </button>
            ))}
          </div>
          <FieldSaveStatus feedback={feedback} />
        </div>
      }
    />
  );
}

export interface UseImmediateSelectOptions {
  /** Authoritative value currently persisted on the server. */
  value: string;
  /**
   * Commit handler invoked on selection change. Throwing or rejecting reverts
   * the displayed value back to `value` (unless a newer change is already in
   * flight) and surfaces an inline error.
   */
  onCommit: (nextValue: string) => Promise<void> | void;
  /** Optional fallback error message if the rejected error has no message. */
  fallbackError?: string;
}

/**
 * Manages immediate-save `<select>` controls so the chosen option displays
 * immediately without snapping back to the previous server value while saving,
 * and reverts only when the latest in-flight save fails.
 */
export function useImmediateSelect({
  value,
  onCommit,
  fallbackError,
}: UseImmediateSelectOptions) {
  const { t } = useTranslation("app");
  const { feedback, setSaving, setIdle, setError, resetFeedback } =
    useFieldSaveFeedback();
  const [pending, setPending] = useState<{ opId: number; value: string } | null>(
    null,
  );
  const opIdRef = useRef(0);
  const mountedRef = useRef(true);
  const onCommitRef = useRef(onCommit);

  // Before paint: a choice made as soon as the options show must reach the
  // handler that knows them.
  useLayoutEffect(() => {
    onCommitRef.current = onCommit;
  });

  useEffect(() => {
    mountedRef.current = true;
    return () => {
      mountedRef.current = false;
    };
  }, []);

  const displayedValue = pending ? pending.value : value;

  const onChange = useCallback(
    (nextValue: string) => {
      const opId = ++opIdRef.current;
      const generation = setSaving();
      setPending({ opId, value: nextValue });

      const finishSuccess = () => {
        if (!mountedRef.current) return;
        if (opId === opIdRef.current) {
          setPending((curr) => (curr?.opId === opId ? null : curr));
        }
        setIdle(generation);
      };

      const finishError = (err: unknown) => {
        if (!mountedRef.current) return;
        if (opId === opIdRef.current) {
          setPending((curr) => (curr?.opId === opId ? null : curr));
        }
        const message =
          err instanceof Error && err.message.trim()
            ? err.message
            : (fallbackError ?? t("Could not save."));
        setError(message, generation);
      };

      let result: Promise<void> | void;
      try {
        result = onCommitRef.current(nextValue);
      } catch (err) {
        finishError(err);
        return;
      }

      if (!result || typeof (result as PromiseLike<void>).then !== "function") {
        finishSuccess();
        return;
      }

      void Promise.resolve(result).then(finishSuccess, finishError);
    },
    [fallbackError, setError, setIdle, setSaving, t],
  );

  return {
    value: displayedValue,
    feedback,
    isSaving: feedback.status === "saving",
    resetFeedback,
    onChange,
  };
}

export interface ImmediateSelectProps
  extends Omit<
    SelectHTMLAttributes<HTMLSelectElement>,
    "value" | "onChange"
  > {
  /** Authoritative value currently persisted on the server. */
  value: string;
  /** Async (or sync) commit handler invoked immediately on selection change. */
  onCommit: (nextValue: string) => Promise<void> | void;
  /** Optional fallback error message when a rejected save has no message. */
  fallbackError?: string;
  /** Wrapper element class around `<select>` and inline error feedback. */
  wrapperClassName?: string;
  children: ReactNode;
}

/**
 * Shared immediate-save `<select>` control that displays the chosen option
 * synchronously on selection, stays interactive while saving, and reverts to
 * `value` with an inline alert only if the latest save fails.
 */
export function ImmediateSelect({
  value,
  onCommit,
  fallbackError,
  wrapperClassName = "space-y-1.5",
  children,
  ...selectProps
}: ImmediateSelectProps) {
  const { value: displayedValue, feedback, onChange } = useImmediateSelect({
    value,
    onCommit,
    fallbackError,
  });

  return (
    <div className={wrapperClassName}>
      <select
        {...selectProps}
        aria-invalid={
          feedback.status === "error" || selectProps["aria-invalid"] || undefined
        }
        value={displayedValue}
        onChange={(event) => onChange(event.target.value)}
      >
        {children}
      </select>
      <FieldSaveStatus feedback={feedback} />
    </div>
  );
}
