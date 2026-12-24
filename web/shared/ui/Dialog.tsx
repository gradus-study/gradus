"use client";
// Modified by the Gradus project, 2026.

import {
  useEffect,
  useId,
  type MouseEvent,
  type ReactNode,
  type RefObject,
} from "react";
import { X } from "lucide-react";
import { useModalDialog } from "@/hooks/useModalDialog";
import { IconButton } from "./IconButton";
import { cn } from "./styles";

export interface DialogProps {
  open: boolean;
  title: string;
  children: ReactNode;
  onClose: () => void;
  description?: string;
  footer?: ReactNode;
  size?: "sm" | "md" | "lg" | "xl";
  closeLabel?: string;
  closeOnBackdrop?: boolean;
  closeOnEscape?: boolean;
  busy?: boolean;
  alert?: boolean;
  className?: string;
  /** Where focus goes on close; by default, whatever held it when opened. */
  returnFocusRef?: RefObject<HTMLElement | null>;
}

const widths = {
  sm: "max-w-sm",
  md: "max-w-lg",
  lg: "max-w-2xl",
  xl: "max-w-4xl",
};

export function Dialog({
  open,
  title,
  children,
  onClose,
  description,
  footer,
  size = "md",
  closeLabel = "Close",
  closeOnBackdrop = true,
  closeOnEscape = true,
  busy = false,
  alert = false,
  className,
  returnFocusRef,
}: DialogProps) {
  // Escape is the hook's; `closeOnEscape` and a busy dialog disable it there.
  const dialogRef = useModalDialog(onClose, busy || !closeOnEscape, returnFocusRef, open);
  const titleId = useId();
  const descriptionId = useId();

  useEffect(() => {
    if (!open) return;
    const previousOverflow = document.body.style.overflow;
    document.body.style.overflow = "hidden";
    return () => {
      document.body.style.overflow = previousOverflow;
    };
  }, [open]);

  if (!open) return null;

  const handleBackdrop = (event: MouseEvent<HTMLDivElement>) => {
    if (event.target === event.currentTarget && closeOnBackdrop && !busy) {
      onClose();
    }
  };

  return (
    <div
      className="fixed inset-0 z-[100] flex items-center justify-center bg-[var(--overlay)] p-4 backdrop-blur-[2px]"
      onMouseDown={handleBackdrop}
    >
      <div
        ref={dialogRef}
        role={alert ? "alertdialog" : "dialog"}
        aria-modal="true"
        aria-labelledby={titleId}
        aria-describedby={description ? descriptionId : undefined}
        aria-busy={busy || undefined}
        tabIndex={-1}
        className={cn(
          "surface-raised flex max-h-[min(90vh,52rem)] w-full flex-col overflow-hidden rounded-2xl border border-border text-foreground",
          widths[size],
          className,
        )}
      >
        <header className="flex items-start justify-between gap-4 border-b border-border px-5 py-4">
          <div className="min-w-0">
            <h2 id={titleId} className="text-base font-semibold leading-6">
              {title}
            </h2>
            {description ? (
              <p
                id={descriptionId}
                className="mt-1 text-sm leading-5 text-muted-foreground"
              >
                {description}
              </p>
            ) : null}
          </div>
          <IconButton
            label={closeLabel}
            icon={<X aria-hidden className="h-4 w-4" />}
            size="sm"
            disabled={busy}
            onClick={onClose}
          />
        </header>
        <div className="min-h-0 flex-1 overflow-y-auto px-5 py-4">
          {children}
        </div>
        {footer ? (
          <footer className="flex shrink-0 items-center justify-end gap-2 border-t border-border px-5 py-4">
            {footer}
          </footer>
        ) : null}
      </div>
    </div>
  );
}
