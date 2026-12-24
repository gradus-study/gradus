// MIT-licensed project file (not derived from DeepTutor sources).

import {
  useId,
  useLayoutEffect,
  useRef,
  useState,
  type CSSProperties,
  type ReactNode,
} from "react";
import { createPortal } from "react-dom";
import { Ellipsis } from "lucide-react";
import { useMenuPopover } from "@/shared/ui/useMenuPopover";
import { IconButton } from "@/shared/ui";
import { cn } from "@/shared/ui/styles";

const MENU_WIDTH = 240;
const VIEWPORT_MARGIN = 8;
const TRIGGER_GAP = 4;

export type RowMenuItem = {
  key: string;
  label: string;
  icon?: ReactNode;
  onSelect?: () => void;
  disabled?: boolean;
  /** One short line that says why the item is disabled, when it is. */
  disabledReason?: string;
  danger?: boolean;
};

/**
 * The per-row "more" menu shared by the provider and model tables.
 *
 * Items are real menu items, not a stack of buttons in a popover: arrow keys
 * move between them, Escape returns focus to the trigger, and a disabled item
 * keeps its explanation on screen instead of hiding it in a title attribute.
 * The menu itself is a fixed layer on `document.body` so a table's scroll
 * container cannot clip it.
 */
export function RowMenu({
  label,
  items,
}: {
  label: string;
  items: RowMenuItem[];
}) {
  const [open, setOpen] = useState(false);
  const [position, setPosition] = useState<CSSProperties | null>(null);
  const layerRef = useRef<HTMLDivElement>(null);
  const triggerRef = useRef<HTMLButtonElement>(null);
  const rootRef = useMenuPopover<HTMLDivElement>(open, setOpen, layerRef);
  const menuId = useId();

  // Fixed to the viewport on the body, so a table's horizontal scroller and
  // rounded card cannot clip the menu. Flip above the trigger when there is no
  // room below, and keep the layer inside the viewport on both axes.
  useLayoutEffect(() => {
    if (!open) return;
    const update = () => {
      const trigger = triggerRef.current;
      const layer = layerRef.current;
      if (!trigger || !layer) return;
      const anchor = trigger.getBoundingClientRect();
      const rect = layer.getBoundingClientRect();
      const width =
        rect.width ||
        Math.min(MENU_WIDTH, window.innerWidth - VIEWPORT_MARGIN * 2);
      const height = rect.height;
      const belowTop = anchor.bottom + TRIGGER_GAP;
      const aboveTop = anchor.top - TRIGGER_GAP - height;
      const roomBelow = window.innerHeight - VIEWPORT_MARGIN - belowTop;
      const roomAbove = anchor.top - TRIGGER_GAP - VIEWPORT_MARGIN;
      const opensAbove =
        height > 0 && roomBelow < height && roomAbove > roomBelow;
      const top = opensAbove ? aboveTop : belowTop;
      const maxHeight = Math.max(0, opensAbove ? roomAbove : roomBelow);
      const left = Math.min(
        Math.max(anchor.right - width, VIEWPORT_MARGIN),
        Math.max(
          VIEWPORT_MARGIN,
          window.innerWidth - width - VIEWPORT_MARGIN,
        ),
      );
      setPosition({
        left,
        top: Math.max(VIEWPORT_MARGIN, top),
        maxHeight: height > 0 && maxHeight < height ? maxHeight : undefined,
      });
    };
    update();
    window.addEventListener("resize", update);
    window.addEventListener("scroll", update, true);
    return () => {
      window.removeEventListener("resize", update);
      window.removeEventListener("scroll", update, true);
      setPosition(null);
    };
  }, [open]);

  return (
    <div ref={rootRef} className="relative shrink-0">
      <IconButton
        ref={triggerRef}
        label={label}
        size="sm"
        tooltipSuppressed={open}
        icon={<Ellipsis size={16} aria-hidden />}
        aria-haspopup="menu"
        aria-expanded={open}
        aria-controls={open ? menuId : undefined}
        onClick={() => setOpen((current) => !current)}
      />
      {open &&
        createPortal(
          <div
            ref={layerRef}
            id={menuId}
            role="menu"
            aria-label={label}
            style={
              position
                ? position
                : { left: 0, top: 0, visibility: "hidden" }
            }
            className="fixed z-[60] w-[min(15rem,calc(100vw-2rem))] overflow-y-auto overscroll-contain rounded-xl border border-[var(--border)] bg-[var(--popover)] py-1 shadow-lg"
          >
            {items.map((item) => (
              <div key={item.key}>
                <button
                  type="button"
                  role="menuitem"
                  disabled={item.disabled}
                  aria-disabled={item.disabled || undefined}
                  onClick={() => {
                    if (item.disabled) return;
                    setOpen(false);
                    item.onSelect?.();
                  }}
                  className={cn(
                    "flex w-full items-center gap-2 px-3 py-2 text-left text-[13px] transition-colors",
                    "focus-visible:bg-[var(--accent)] focus-visible:outline-hidden",
                    item.disabled
                      ? "cursor-not-allowed text-[var(--muted-foreground)] opacity-60"
                      : item.danger
                        ? "text-red-600 hover:bg-red-50 focus-visible:bg-red-50 dark:text-red-400 dark:hover:bg-red-950 dark:focus-visible:bg-red-950"
                        : "hover:bg-[var(--accent)]",
                  )}
                >
                  {item.icon && (
                    <span aria-hidden className="shrink-0">
                      {item.icon}
                    </span>
                  )}
                  <span className="min-w-0 flex-1">{item.label}</span>
                </button>
                {item.disabled && item.disabledReason && (
                  <p className="px-3 pb-2 pl-8 text-[11.5px] leading-snug text-[var(--muted-foreground)]">
                    {item.disabledReason}
                  </p>
                )}
              </div>
            ))}
          </div>,
          document.body,
        )}
    </div>
  );
}
