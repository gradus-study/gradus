// MIT-licensed project file (not derived from DeepTutor sources).
"use client";

import {
  useEffect,
  useRef,
  type KeyboardEvent as ReactKeyboardEvent,
  type ReactNode,
  type RefObject,
} from "react";

export interface ReaderHeaderMenuItem {
  id: string;
  label: string;
  icon: ReactNode;
  onSelect: () => void;
  /** Present for on/off actions; renders a checkbox menu item. */
  checked?: boolean;
  disabled?: boolean;
}

export interface ReaderHeaderMenuProps {
  id: string;
  label: string;
  items: readonly ReaderHeaderMenuItem[];
  triggerRef: RefObject<HTMLElement | null>;
  /** `restoreFocus` is true for keyboard dismissal, false for a click-away. */
  onClose: (restoreFocus: boolean) => void;
}

/**
 * The reader header's overflow menu: an ARIA menu with roving focus.
 *
 * Opening focuses the first item, ↑/↓, Home and End move, Enter/Space run the
 * focused item's native button, and Esc closes and hands focus back to the
 * trigger. Clicking anywhere outside (including the trigger, whose own click
 * toggles the menu) closes it.
 */
export function ReaderHeaderMenu({
  id,
  label,
  items,
  triggerRef,
  onClose,
}: ReaderHeaderMenuProps) {
  const menuRef = useRef<HTMLDivElement>(null);

  useEffect(() => {
    menuRef.current
      ?.querySelector<HTMLElement>('[role^="menuitem"]:not(:disabled)')
      ?.focus();
  }, []);

  useEffect(() => {
    const onPointerDown = (event: PointerEvent) => {
      const target = event.target as Node | null;
      if (!target) return;
      if (menuRef.current?.contains(target)) return;
      if (triggerRef.current?.contains(target)) return;
      onClose(false);
    };
    document.addEventListener("pointerdown", onPointerDown);
    return () => document.removeEventListener("pointerdown", onPointerDown);
  }, [onClose, triggerRef]);

  const onKeyDown = (event: ReactKeyboardEvent<HTMLDivElement>) => {
    const elements = Array.from(
      menuRef.current?.querySelectorAll<HTMLElement>(
        '[role^="menuitem"]:not(:disabled)',
      ) ?? [],
    );
    if (elements.length === 0) return;
    const index = elements.findIndex((element) => element === document.activeElement);
    if (event.key === "ArrowDown") {
      event.preventDefault();
      elements[(index + 1 + elements.length) % elements.length]?.focus();
    } else if (event.key === "ArrowUp") {
      event.preventDefault();
      elements[(index - 1 + elements.length) % elements.length]?.focus();
    } else if (event.key === "Home") {
      event.preventDefault();
      elements[0]?.focus();
    } else if (event.key === "End") {
      event.preventDefault();
      elements[elements.length - 1]?.focus();
    } else if (event.key === "Escape") {
      event.preventDefault();
      onClose(true);
    } else if (event.key === "Tab") {
      event.preventDefault();
      onClose(true);
    }
  };

  return (
    <div
      ref={menuRef}
      id={id}
      role="menu"
      aria-label={label}
      data-reader-menu=""
      onKeyDown={onKeyDown}
      className="tm-reader-menu absolute right-0 top-[calc(100%+6px)] z-50"
    >
      {items.map((item) => (
        <button
          key={item.id}
          type="button"
          role={item.checked === undefined ? "menuitem" : "menuitemcheckbox"}
          aria-checked={item.checked}
          disabled={item.disabled}
          onClick={() => {
            onClose(true);
            item.onSelect();
          }}
          data-reader-menu-item={item.id}
          className="tm-reader-menu-item"
        >
          {item.icon}
          <span>{item.label}</span>
        </button>
      ))}
    </div>
  );
}
