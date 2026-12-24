// MIT-licensed project file (not derived from DeepTutor sources).
"use client";

import { useEffect, useRef, useState, type CSSProperties, type ReactNode } from "react";
import { MoreHorizontal } from "lucide-react";

import { useMenuPopover } from "@/shared/ui/useMenuPopover";

export interface ActionMenuItem {
  key: string;
  label: string;
  icon?: ReactNode;
  onSelect: () => void;
  disabled?: boolean;
  danger?: boolean;
}

const MENU_WIDTH = 208;

/**
 * The quiet "⋯" overflow menu: one trigger, a fixed
 * popover of actions. Reuses the shared menu-popover behaviour (focus first
 * item, arrow keys, Escape/outside dismiss) and the app's dt-popover styling.
 * Used for the page header (Import users) and each row (Reset password /
 * Delete), so the list itself carries no row of cryptic action icons.
 */
export function UserActionMenu({
  label,
  items,
}: {
  label: string;
  items: ActionMenuItem[];
}) {
  const [open, setOpen] = useState(false);
  const [position, setPosition] = useState<CSSProperties>({});
  const rootRef = useMenuPopover<HTMLDivElement>(open, setOpen);
  const triggerRef = useRef<HTMLButtonElement>(null);
  const menuHeight = items.length * 38 + 12;

  useEffect(() => {
    if (!open) return;
    const close = () => setOpen(false);
    window.addEventListener("scroll", close, true);
    window.addEventListener("resize", close);
    return () => {
      window.removeEventListener("scroll", close, true);
      window.removeEventListener("resize", close);
    };
  }, [open]);

  const toggle = () => {
    const rect = triggerRef.current?.getBoundingClientRect();
    if (rect) {
      const below = rect.bottom + 4 + menuHeight < window.innerHeight;
      setPosition({
        left: Math.max(8, Math.min(rect.right - MENU_WIDTH, window.innerWidth - MENU_WIDTH - 8)),
        ...(below
          ? { top: rect.bottom + 4, bottom: "auto" }
          : { top: "auto", bottom: window.innerHeight - rect.top + 4 }),
      });
    }
    setOpen((value) => !value);
  };

  return (
    <div ref={rootRef} className="relative shrink-0">
      <button
        ref={triggerRef}
        type="button"
        aria-label={label}
        aria-haspopup="menu"
        aria-expanded={open}
        onClick={(event) => {
          event.stopPropagation();
          toggle();
        }}
        className="relative z-10 rounded-lg p-1.5 text-[var(--muted-foreground)] transition-colors hover:bg-[var(--muted)] hover:text-[var(--foreground)] focus-visible:outline focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-[var(--ring)]"
      >
        <MoreHorizontal size={16} strokeWidth={1.8} aria-hidden />
      </button>
      {open && (
        <div
          role="menu"
          aria-label={label}
          className="dt-popover"
          style={{ position: "fixed", zIndex: 60, width: MENU_WIDTH, ...position }}
        >
          {items.map((item) => (
            <button
              key={item.key}
              type="button"
              role="menuitem"
              disabled={item.disabled}
              className={`dt-menu-item ${item.danger ? "text-[var(--destructive)]" : ""}`}
              onClick={() => {
                setOpen(false);
                item.onSelect();
              }}
            >
              {item.icon}
              <span>{item.label}</span>
            </button>
          ))}
        </div>
      )}
    </div>
  );
}

export default UserActionMenu;
