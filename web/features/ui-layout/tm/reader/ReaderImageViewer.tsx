// MIT-licensed project file (not derived from DeepTutor sources).
"use client";

import {
  useCallback,
  useEffect,
  useLayoutEffect,
  useRef,
  useState,
  type PointerEvent as ReactPointerEvent,
} from "react";
import { createPortal } from "react-dom";
import { ChevronLeft, ChevronRight, Minus, Plus, X } from "lucide-react";
import { useTranslation } from "react-i18next";

import type { ReaderGalleryImage } from "@/lib/reader";

import { ReaderImageActions } from "./ReaderImageActions";
import { useCtrlWheelZoom, useCtrlZoomKeys } from "./useReaderZoomInput";

export interface ReaderImageViewerProps {
  images: ReaderGalleryImage[];
  /** The image the lightbox opened on; kept stable while pages load. */
  activeKey: string;
  onSelect: (key: string) => void;
  onClose: () => void;
  /** The file name a saved picture gets. */
  fileNameFor: (image: ReaderGalleryImage) => string;
  /** One short message for the reader's toast (copy/save outcome). */
  onMessage: (message: string) => void;
}

const ZOOM_MIN = 1;
const ZOOM_MAX = 6;
const ZOOM_STEP = 0.25;
/** A picture whose shape matches the frame keeps some breathing room. */
const MATCHED_ASPECT_SCALE = 0.78;
/** How far the image/frame aspect ratio may differ before using full fit. */
const ASPECT_RATIO_TOLERANCE = 1.6;
/** Fallback z-index for browsers without modal-dialog top-layer support. */
const VIEWER_Z_INDEX = 10000;

/**
 * The default scale relative to an object-contain fit.
 *
 * Closely matching shapes look better with a margin around them, while a
 * portrait picture on a landscape screen (or the reverse) should use the one
 * dimension it is limited by. The fit itself already enlarges small images.
 */
export function defaultImageScale(
  natural: { width: number; height: number },
  frame: { width: number; height: number },
): number {
  if (
    natural.width <= 0 ||
    natural.height <= 0 ||
    frame.width <= 0 ||
    frame.height <= 0
  ) {
    return 1;
  }
  const relativeAspect =
    natural.width / natural.height / (frame.width / frame.height);
  return relativeAspect >= 1 / ASPECT_RATIO_TOLERANCE &&
    relativeAspect <= ASPECT_RATIO_TOLERANCE
    ? MATCHED_ASPECT_SCALE
    : 1;
}

interface ImageLayout {
  element: HTMLImageElement;
  frame: { width: number; height: number };
  natural: { width: number; height: number };
}

function readImageLayout(element: HTMLImageElement): ImageLayout {
  const stage = element.closest<HTMLElement>("[data-reader-image-stage]");
  const measured = stage ?? element.parentElement;
  return {
    element,
    frame: measured
      ? {
          // clientWidth/Height exclude the stage's hairline border. jsdom has
          // no layout, so fall back to offset sizes for tests and old engines.
          width: measured.clientWidth || measured.offsetWidth,
          height: measured.clientHeight || measured.offsetHeight,
        }
      : { width: element.offsetWidth, height: element.offsetHeight },
    natural: { width: element.naturalWidth, height: element.naturalHeight },
  };
}

function sameImageLayout(a: ImageLayout, b: ImageLayout): boolean {
  return (
    a.element === b.element &&
    a.frame.width === b.frame.width &&
    a.frame.height === b.frame.height &&
    a.natural.width === b.natural.width &&
    a.natural.height === b.natural.height
  );
}

/**
 * Keep a zoomed picture's visible content inside its frame.
 *
 * The image element fills the frame and uses object-contain, so the actual
 * drawn content can be narrower or shorter than the element box. Bounds are
 * therefore derived from the fitted natural size, not the element box: an
 * axis that still fits after scaling has no panning room at all.
 */
export function clampPanOffset(
  x: number,
  y: number,
  scale: number,
  frame: { width: number; height: number },
  natural: { width: number; height: number },
): { x: number; y: number } {
  if (scale <= ZOOM_MIN) return { x: 0, y: 0 };
  if (
    frame.width <= 0 ||
    frame.height <= 0 ||
    natural.width <= 0 ||
    natural.height <= 0
  ) {
    return { x, y };
  }
  const fit = Math.min(
    frame.width / natural.width,
    frame.height / natural.height,
  );
  const drawnWidth = natural.width * fit * scale;
  const drawnHeight = natural.height * fit * scale;
  const maxX = Math.max(0, (drawnWidth - frame.width) / 2);
  const maxY = Math.max(0, (drawnHeight - frame.height) / 2);
  return {
    x: Math.max(-maxX, Math.min(maxX, x)),
    y: Math.max(-maxY, Math.min(maxY, y)),
  };
}

/**
 * The full-screen image lightbox: every image in the pages loaded so far, in
 * reading order, with zoom, drag, keyboard and swipe navigation. It is a
 * portal so the reader column's scroll position never moves while it is open,
 * and focus is trapped inside it until it closes.
 */
export function ReaderImageViewer({
  images,
  activeKey,
  onSelect,
  onClose,
  fileNameFor,
  onMessage,
}: ReaderImageViewerProps) {
  const { t } = useTranslation();
  const dialogRef = useRef<HTMLDialogElement>(null);
  const closeRef = useRef<HTMLButtonElement>(null);
  const [view, setView] = useState({
    scale: 1,
    offset: { x: 0, y: 0 },
  });
  const { scale, offset } = view;
  const [dragging, setDragging] = useState(false);
  // Only a deliberate zoom animates the transform. The first measured frame
  // and an image switch snap straight to their final size.
  const [animateTransform, setAnimateTransform] = useState(false);
  // The lightbox exports the picture it is showing. The callback ref keeps
  // state in step with the element: an unmount passes null and clears it.
  const [imageEl, setImageEl] = useState<HTMLImageElement | null>(null);
  const [layout, setLayout] = useState<ImageLayout | null>(null);
  const measureImage = useCallback((element: HTMLImageElement) => {
    const next = readImageLayout(element);
    setLayout((current) =>
      current && sameImageLayout(current, next) ? current : next,
    );
  }, []);
  const bindImage = useCallback((element: HTMLImageElement | null) => {
    setImageEl(element);
    setAnimateTransform(false);
    setLayout(element ? readImageLayout(element) : null);
  }, []);
  const dragRef = useRef<{
    pointerId: number;
    /** Left drag pans (and swipes at fit); middle drag only pans. */
    button: number;
    startX: number;
    startY: number;
    originX: number;
    originY: number;
    moved: boolean;
  } | null>(null);
  const activeIndex = images.findIndex((image) => image.key === activeKey);
  const image = activeIndex >= 0 ? images[activeIndex] : null;
  const hasImage = image !== null;
  const hasPrevious = activeIndex > 0;
  const hasNext = activeIndex >= 0 && activeIndex < images.length - 1;
  const hasGallery = images.length > 1;

  const resetView = useCallback(() => {
    setView({ scale: 1, offset: { x: 0, y: 0 } });
    setDragging(false);
  }, []);

  const clampOffset = useCallback(
    (x: number, y: number, nextViewScale: number) => {
      if (!imageEl || layout?.element !== imageEl) return { x, y };
      return clampPanOffset(
        x,
        y,
        defaultImageScale(layout.natural, layout.frame) * nextViewScale,
        layout.frame,
        layout.natural,
      );
    },
    [imageEl, layout],
  );

  useEffect(() => {
    const element = imageEl;
    if (!element || typeof ResizeObserver === "undefined") return;
    const stage =
      element.closest<HTMLElement>("[data-reader-image-stage]") ?? element;
    const observer = new ResizeObserver(() => {
      setLayout((current) => {
        if (current?.element !== element) return current;
        const next = readImageLayout(element);
        return sameImageLayout(current, next) ? current : next;
      });
    });
    observer.observe(stage);
    return () => observer.disconnect();
  }, [imageEl]);

  const goBy = (direction: -1 | 1) => {
    const target = images[activeIndex + direction];
    if (!target) return;
    resetView();
    onSelect(target.key);
  };

  const zoomBy = useCallback((direction: -1 | 1) => {
    setAnimateTransform(true);
    setView((current) => {
      const nextScale = Math.min(
        ZOOM_MAX,
        Math.max(ZOOM_MIN, current.scale + direction * ZOOM_STEP),
      );
      return {
        scale: nextScale,
        offset: clampOffset(
          current.offset.x,
          current.offset.y,
          nextScale,
        ),
      };
    });
  }, [clampOffset]);

  // Ctrl/meta + wheel and its keyboard equivalents belong to the lightbox
  // while it is open: they adjust its zoom instead of the page's.
  useCtrlWheelZoom({
    targetRef: dialogRef,
    enabled: image !== null,
    onStep: (direction) => zoomBy(direction),
  });
  useCtrlZoomKeys({
    targetRef: dialogRef,
    enabled: image !== null,
    onZoomIn: () => zoomBy(1),
    onZoomOut: () => zoomBy(-1),
    onReset: () => {
      setAnimateTransform(true);
      resetView();
    },
  });

  useLayoutEffect(() => {
    const dialog = dialogRef.current;
    if (!dialog) return;
    if (!dialog.open) {
      if (typeof dialog.showModal === "function") {
        dialog.showModal();
      } else {
        // jsdom and older browsers: keep the open semantics without top layer.
        dialog.setAttribute("open", "");
      }
    }
    return () => {
      if (!dialog.open) return;
      if (typeof dialog.close === "function") dialog.close();
      else dialog.removeAttribute("open");
    };
  }, [hasImage]);

  useEffect(() => {
    if (hasImage) closeRef.current?.focus();
  }, [hasImage]);

  useEffect(() => {
    const dialog = dialogRef.current;
    if (!dialog) return;
    const previousOverflow = document.body.style.overflow;
    document.body.style.overflow = "hidden";

    // A plain wheel keeps the lightbox's continuous zoom (nothing behind it
    // scrolls while the dialog is open). Ctrl/meta wheel — including a
    // trackpad pinch — is the stepped zoom handled by useCtrlWheelZoom.
    const onWheel = (event: WheelEvent) => {
      if (event.ctrlKey || event.metaKey) return;
      event.preventDefault();
      setAnimateTransform(true);
      setView((current) => {
        const nextScale = Math.min(
          ZOOM_MAX,
          Math.max(ZOOM_MIN, current.scale - event.deltaY * 0.0015),
        );
        return {
          scale: nextScale,
          offset: clampOffset(
            current.offset.x,
            current.offset.y,
            nextScale,
          ),
        };
      });
    };
    dialog.addEventListener("wheel", onWheel, { passive: false });

    const onKeyDown = (event: KeyboardEvent) => {
      const step = (direction: -1 | 1) => {
        const target = images[activeIndex + direction];
        if (!target) return;
        setView({ scale: 1, offset: { x: 0, y: 0 } });
        setDragging(false);
        onSelect(target.key);
      };
      if (event.key === "Escape") {
        event.preventDefault();
        event.stopPropagation();
        onClose();
        return;
      }
      if (event.key === "ArrowLeft") {
        event.preventDefault();
        event.stopPropagation();
        step(-1);
        return;
      }
      if (event.key === "ArrowRight") {
        event.preventDefault();
        event.stopPropagation();
        step(1);
        return;
      }
      if (event.key !== "Tab") return;
      const focusable = Array.from(
        dialog.querySelectorAll<HTMLElement>(
          "button:not([disabled]), [href], input, select, textarea, [tabindex]:not([tabindex='-1'])",
        ),
      );
      if (focusable.length === 0) {
        event.preventDefault();
        dialog.focus();
        return;
      }
      const first = focusable[0];
      const last = focusable[focusable.length - 1];
      if (event.shiftKey && document.activeElement === first) {
        event.preventDefault();
        last.focus();
      } else if (!event.shiftKey && document.activeElement === last) {
        event.preventDefault();
        first.focus();
      }
    };
    dialog.addEventListener("keydown", onKeyDown);

    return () => {
      document.body.style.overflow = previousOverflow;
      dialog.removeEventListener("wheel", onWheel);
      dialog.removeEventListener("keydown", onKeyDown);
    };
  }, [activeIndex, clampOffset, images, onClose, onSelect]);

  if (!image || typeof document === "undefined") return null;

  const imageReady =
    layout?.element === imageEl &&
    layout.frame.width > 0 &&
    layout.frame.height > 0 &&
    layout.natural.width > 0 &&
    layout.natural.height > 0;
  const baseScale =
    imageReady && layout
      ? defaultImageScale(layout.natural, layout.frame)
      : 1;
  const displayScale = baseScale * scale;
  // Panning starts once the picture, including its default margin, is larger
  // than the frame. Until then a left drag is the page-turning swipe.
  const canPan = displayScale > ZOOM_MIN;

  const onPointerDown = (event: ReactPointerEvent<HTMLImageElement>) => {
    // The image only pans once it is larger than the frame; at fit there is
    // nothing for either button to move, so both are left alone.
    if (event.button === 1) {
      if (!canPan) return;
      // No autoscroll on PC and no paste on Linux inside the lightbox.
      event.preventDefault();
    } else if (event.button !== 0) {
      return;
    }
    dragRef.current = {
      pointerId: event.pointerId,
      button: event.button,
      startX: event.clientX,
      startY: event.clientY,
      originX: offset.x,
      originY: offset.y,
      moved: false,
    };
    setDragging(true);
    event.currentTarget.setPointerCapture?.(event.pointerId);
  };

  const onPointerMove = (event: ReactPointerEvent<HTMLImageElement>) => {
    const drag = dragRef.current;
    if (!drag || drag.pointerId !== event.pointerId) return;
    const dx = event.clientX - drag.startX;
    const dy = event.clientY - drag.startY;
    if (Math.abs(dx) > 4 || Math.abs(dy) > 4) drag.moved = true;
    if (canPan) {
      setView((current) => ({
        ...current,
        offset: clampOffset(drag.originX + dx, drag.originY + dy, current.scale),
      }));
    }
  };

  const onPointerUp = (event: ReactPointerEvent<HTMLImageElement>) => {
    const drag = dragRef.current;
    if (!drag || drag.pointerId !== event.pointerId) return;
    dragRef.current = null;
    setDragging(false);
    if (event.currentTarget.hasPointerCapture?.(event.pointerId)) {
      event.currentTarget.releasePointerCapture?.(event.pointerId);
    }
    // A middle drag never turns the page, however far it travels.
    if (drag.button !== 0) return;
    if (canPan) return;
    // A horizontal swipe at fit size turns the lightbox's pages.
    const dx = event.clientX - drag.startX;
    const dy = event.clientY - drag.startY;
    if (Math.abs(dx) < 56 || Math.abs(dy) > 64) return;
    goBy(dx < 0 ? 1 : -1);
  };

  return createPortal(
    <dialog
      ref={dialogRef}
      role="dialog"
      aria-modal="true"
      aria-label={t("Image viewer")}
      tabIndex={-1}
      data-reader-lightbox=""
      className="fixed inset-0 m-0 h-dvh w-screen max-h-none max-w-none overflow-hidden border-0 bg-black p-0 text-white open:flex open:flex-col"
      style={{ zIndex: VIEWER_Z_INDEX }}
      onCancel={(event) => {
        event.preventDefault();
        onClose();
      }}
      onClick={(event) => {
        if (event.target === event.currentTarget) onClose();
      }}
    >
      <div
        data-reader-viewer-toolbar=""
        className="relative z-20 flex shrink-0 items-center justify-end gap-3 bg-black px-4 py-3"
      >
        <ReaderImageActions
          image={imageEl}
          fileName={fileNameFor(image)}
          onMessage={onMessage}
        />
        <button
          ref={closeRef}
          type="button"
          onClick={onClose}
          aria-label={t("Close")}
          className="inline-flex h-10 w-10 items-center justify-center rounded-full bg-white/10 text-white transition-colors hover:bg-white/20 focus-visible:outline focus-visible:outline-2 focus-visible:outline-white"
        >
          <X size={20} strokeWidth={1.8} aria-hidden />
        </button>
      </div>

      <div
        data-reader-viewer-body=""
        className={`relative flex min-h-0 flex-1 bg-black py-2 ${
          hasGallery ? "px-2 md:px-16" : "px-2"
        }`}
        onClick={(event) => {
          if (event.target === event.currentTarget) onClose();
        }}
      >
        <div
          data-reader-image-stage=""
          className="relative min-h-0 flex-1 overflow-hidden border border-[color:var(--viewer-stage-border)] bg-black"
          onClick={(event) => {
            if (event.target === event.currentTarget) onClose();
          }}
        >
          {/* eslint-disable-next-line @next/next/no-img-element */}
          <img
            key={image.key}
            ref={bindImage}
            src={image.src}
            alt={image.alt}
            draggable={false}
            onLoad={(event) => measureImage(event.currentTarget)}
            onPointerDown={onPointerDown}
            onPointerMove={onPointerMove}
            onPointerUp={onPointerUp}
            onPointerCancel={onPointerUp}
            className={`h-full w-full select-none object-contain ${
              canPan
                ? dragging
                  ? "cursor-grabbing"
                  : "cursor-grab"
                : "cursor-zoom-in"
            }`}
            style={{
              opacity: imageReady ? 1 : 0,
              pointerEvents: imageReady ? "auto" : "none",
              transform: `translate(${offset.x}px, ${offset.y}px) scale(${displayScale})`,
              transition:
                animateTransform && !dragging
                  ? "transform 120ms ease-out"
                  : "none",
              touchAction: "none",
            }}
          />
        </div>

        {hasGallery ? (
          <>
            <button
              type="button"
              onClick={() => goBy(-1)}
              aria-label={t("Previous image")}
              disabled={!hasPrevious}
              className="absolute left-3 top-1/2 z-30 inline-flex h-12 w-12 -translate-y-1/2 items-center justify-center rounded-full bg-black/80 text-white ring-1 ring-white/20 shadow-lg transition-colors hover:bg-black focus-visible:outline focus-visible:outline-2 focus-visible:outline-white disabled:cursor-default disabled:opacity-30 md:left-2"
            >
              <ChevronLeft size={24} strokeWidth={1.8} aria-hidden />
            </button>
            <button
              type="button"
              onClick={() => goBy(1)}
              aria-label={t("Next image")}
              disabled={!hasNext}
              className="absolute right-3 top-1/2 z-30 inline-flex h-12 w-12 -translate-y-1/2 items-center justify-center rounded-full bg-black/80 text-white ring-1 ring-white/20 shadow-lg transition-colors hover:bg-black focus-visible:outline focus-visible:outline-2 focus-visible:outline-white disabled:cursor-default disabled:opacity-30 md:right-2"
            >
              <ChevronRight size={24} strokeWidth={1.8} aria-hidden />
            </button>
          </>
        ) : null}
      </div>

      <div
        data-reader-viewer-controls=""
        className="relative z-20 flex shrink-0 items-center justify-center gap-1 bg-black px-4 py-3"
      >
        <button
          type="button"
          onClick={() => zoomBy(-1)}
          disabled={scale <= ZOOM_MIN}
          aria-label={t("Zoom out")}
          className="inline-flex h-10 w-10 items-center justify-center rounded-full bg-white/10 text-white transition-colors hover:bg-white/20 disabled:opacity-30 focus-visible:outline focus-visible:outline-2 focus-visible:outline-white"
        >
          <Minus size={18} strokeWidth={2} aria-hidden />
        </button>
        <span className="min-w-12 text-center text-[12px] tabular-nums text-white/80">
          {Math.round(scale * 100)}%
        </span>
        <button
          type="button"
          onClick={() => zoomBy(1)}
          disabled={scale >= ZOOM_MAX}
          aria-label={t("Zoom in")}
          className="inline-flex h-10 w-10 items-center justify-center rounded-full bg-white/10 text-white transition-colors hover:bg-white/20 disabled:opacity-30 focus-visible:outline focus-visible:outline-2 focus-visible:outline-white"
        >
          <Plus size={18} strokeWidth={2} aria-hidden />
        </button>
      </div>
    </dialog>,
    document.body,
  );
}
