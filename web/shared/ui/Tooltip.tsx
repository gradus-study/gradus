"use client";
// Modified by the Gradus project, 2026.

import {
  cloneElement,
  isValidElement,
  lazy,
  Suspense,
  useCallback,
  useEffect,
  useId,
  useRef,
  useState,
  type ReactElement,
} from "react";
import type { TooltipSide } from "./tooltip-position";
import type { Shortcut } from "@/lib/shortcuts";

const loadTooltipLayer = () => import("./TooltipLayer");
const TooltipLayer = lazy(loadTooltipLayer);

function isNestedControl(target: EventTarget): boolean {
  return target instanceof Element &&
    Boolean(target.closest("button, a, input, select, textarea"));
}

function isEditableElement(el: Element): boolean {
  if (
    el instanceof HTMLInputElement ||
    el instanceof HTMLTextAreaElement ||
    el instanceof HTMLSelectElement
  ) {
    return true;
  }
  return el instanceof HTMLElement && el.isContentEditable;
}

export interface TooltipProps {
  label: string;
  description?: string;
  children: ReactElement<{ "aria-describedby"?: string }>;
  /** Choose a semantic wrapper when a span cannot contain the trigger. */
  as?: "span" | "div" | "li";
  className?: string;
  side?: TooltipSide;
  delay?: number;
  /** Suppress a tooltip while its trigger owns an open popover or menu. */
  suppressed?: boolean;
  /** Keys that trigger the same action, printed after the label. */
  shortcut?: Shortcut;
}

export function Tooltip({
  label,
  description,
  children,
  as: Wrapper = "span",
  className,
  side = "bottom",
  delay = 180,
  suppressed = false,
  shortcut,
}: TooltipProps) {
  const id = useId();
  const wrapperRef = useRef<HTMLElement>(null);
  const setWrapperRef = useCallback((node: HTMLElement | null) => {
    wrapperRef.current = node;
  }, []);
  const timerRef = useRef<ReturnType<typeof setTimeout> | null>(null);
  const hoverRef = useRef(false);
  const keyboardFocusRef = useRef(false);
  const pointerFocusRef = useRef(false);
  const lastPointerTypeRef = useRef<string | null>(null);
  const touchRef = useRef(false);
  const [visible, setVisible] = useState(false);
  const [layerMounted, setLayerMounted] = useState(false);
  const renderedVisible = visible && !suppressed;
  const markLayerMounted = useCallback(() => setLayerMounted(true), []);

  const clearTimer = useCallback(() => {
    if (timerRef.current) clearTimeout(timerRef.current);
    timerRef.current = null;
  }, []);
  const hide = useCallback(() => {
    clearTimer();
    touchRef.current = false;
    setVisible(false);
  }, [clearTimer]);
  const show = useCallback(
    (immediate: boolean) => {
      clearTimer();
      if (suppressed) return;
      void loadTooltipLayer();
      if (immediate) setVisible(true);
      else timerRef.current = setTimeout(() => setVisible(true), delay);
    },
    [clearTimer, delay, suppressed],
  );

  useEffect(() => {
    if (!suppressed) return;
    const timeout = window.setTimeout(hide, 0);
    return () => window.clearTimeout(timeout);
  }, [hide, suppressed]);
  useEffect(() => clearTimer, [clearTimer]);

  useEffect(() => {
    const dismiss = () => {
      hoverRef.current = false;
      keyboardFocusRef.current = false;
      pointerFocusRef.current = false;
      hide();
    };
    const handleVisibilityChange = () => {
      if (document.visibilityState === "hidden" || document.hidden) {
        dismiss();
      }
    };
    document.addEventListener("visibilitychange", handleVisibilityChange);
    window.addEventListener("blur", dismiss);
    return () => {
      document.removeEventListener("visibilitychange", handleVisibilityChange);
      window.removeEventListener("blur", dismiss);
    };
  }, [hide]);

  useEffect(() => {
    if (!renderedVisible) return;
    const dismissTouch = (event: PointerEvent) => {
      if (
        touchRef.current &&
        wrapperRef.current &&
        !wrapperRef.current.contains(event.target as Node)
      ) {
        hide();
      }
    };
    document.addEventListener("pointerdown", dismissTouch, true);
    return () => document.removeEventListener("pointerdown", dismissTouch, true);
  }, [hide, renderedVisible]);

  if (!isValidElement(children)) return children;
  const describedBy = [children.props["aria-describedby"], id]
    .filter(Boolean)
    .join(" ");
  const tooltipText = description ? `${label}. ${description}` : label;

  return (
    <Wrapper
      ref={setWrapperRef}
      className={Wrapper === "span" ? `inline-flex ${className ?? ""}` : className}
      onPointerEnter={(event) => {
        if (event.pointerType === "touch") return;
        if (Wrapper === "li" && isNestedControl(event.target)) return;
        hoverRef.current = true;
        show(false);
      }}
      onPointerOverCapture={(event) => {
        if (Wrapper !== "li" || !isNestedControl(event.target)) return;
        hoverRef.current = false;
        hide();
      }}
      onPointerLeave={(event) => {
        if (event.pointerType === "touch") return;
        hoverRef.current = false;
        pointerFocusRef.current = false;
        if (!keyboardFocusRef.current) hide();
      }}
      onPointerDown={(event) => {
        pointerFocusRef.current = true;
        lastPointerTypeRef.current = event.pointerType;
        // The pointer owns the tooltip for this interaction: any focus the
        // press causes is not keyboard focus.
        keyboardFocusRef.current = false;
        if (Wrapper === "li" && isNestedControl(event.target)) {
          hide();
          return;
        }
        if (event.pointerType !== "touch") {
          // A press is an activation. Dismiss before the click can reflow the
          // page or replace the trigger. The trigger may be gone by the time
          // the click would bubble here, so this cannot wait for onClick.
          hoverRef.current = false;
          hide();
          return;
        }
        touchRef.current = true;
        if (renderedVisible) hide();
        else {
          show(true);
          timerRef.current = setTimeout(hide, 3000);
        }
      }}
      onPointerUp={() => {
        // Focus from a press is pointer-origin focus, not keyboard focus. Clear
        // it after the browser has delivered the press's focus event. Without
        // this, a press that never produces a click (a drag, a cancelled
        // touch) would leave the flag set and suppress the next Tab focus.
        queueMicrotask(() => {
          pointerFocusRef.current = false;
        });
      }}
      onPointerCancel={() => {
        pointerFocusRef.current = false;
      }}
      onClick={(event) => {
        // Activation dismisses the hint. The trigger may move before the
        // browser can deliver pointerleave (a click that reflows the header
        // swaps the row's width), so waiting for the leave can leave a
        // tooltip stranded. A touch tap opens the hint instead of dismissing
        // it. Clear both focus flags: whatever focus this activation caused is
        // not keyboard focus and must not keep the hint alive.
        const isPointerActivation =
          event.detail > 0 ||
          (lastPointerTypeRef.current !== null &&
            lastPointerTypeRef.current !== "touch");
        pointerFocusRef.current = false;
        keyboardFocusRef.current = false;
        if (lastPointerTypeRef.current !== "touch") {
          hide();
          if (
            isPointerActivation &&
            typeof document !== "undefined" &&
            document.activeElement instanceof HTMLElement &&
            wrapperRef.current?.contains(document.activeElement) &&
            !isEditableElement(document.activeElement)
          ) {
            document.activeElement.blur();
          }
        }
      }}
      onFocusCapture={(event) => {
        if (Wrapper === "li" && isNestedControl(event.target)) {
          hide();
          return;
        }
        if (pointerFocusRef.current) return;
        keyboardFocusRef.current = true;
        show(true);
      }}
      onBlurCapture={(event) => {
        if (event.currentTarget.contains(event.relatedTarget as Node | null)) return;
        keyboardFocusRef.current = false;
        pointerFocusRef.current = false;
        if (!hoverRef.current) hide();
      }}
      onKeyDown={(event) => {
        // A keyboard activation must not inherit the previous pointer's touch
        // classification, or its click would leave the hint open.
        lastPointerTypeRef.current = null;
        if (
          event.key === "Escape" ||
          event.key === "Enter" ||
          event.key === " "
        ) {
          // Escape closes the hint; Enter/Space activate the trigger. Dismiss
          // here too: a keyboard activation can replace the trigger before
          // its click reaches this wrapper, exactly like a pointer press.
          hide();
        }
      }}
    >
      {cloneElement(children, { "aria-describedby": describedBy })}
      {!renderedVisible || !layerMounted ? (
        <span id={id} role="tooltip" className="sr-only">
          {tooltipText}
        </span>
      ) : null}
      {renderedVisible && typeof document !== "undefined"
        ? (
            <Suspense fallback={null}>
              <TooltipLayer
                anchorRef={wrapperRef}
                id={id}
                label={label}
                description={description}
                shortcut={shortcut}
                side={side}
                onMount={markLayerMounted}
              />
            </Suspense>
          )
        : null}
    </Wrapper>
  );
}

export { placeTooltip, type TooltipSide } from "./tooltip-position";

export default Tooltip;
