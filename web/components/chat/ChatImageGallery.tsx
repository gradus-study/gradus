"use client";
// MIT-licensed project file (not derived from DeepTutor sources).

import {
  createContext,
  useCallback,
  useContext,
  useId,
  useRef,
  useState,
  type ImgHTMLAttributes,
  type ReactNode,
} from "react";
import { useTranslation } from "react-i18next";

import { ReaderImageViewer } from "@/features/ui-layout/tm/reader/ReaderImageViewer";
import { notify } from "@/lib/notifications";
import { ReaderImagePng, type ReaderGalleryImage } from "@/lib/reader";

interface ChatImageGalleryContextValue {
  groupKey: string;
  openImage: (key: string, trigger: HTMLElement | null) => void;
}

const ChatImageGalleryContext =
  createContext<ChatImageGalleryContextValue | null>(null);

export function useChatImageGallery(): ChatImageGalleryContextValue | null {
  return useContext(ChatImageGalleryContext);
}

/**
 * One conversation image opens the reader's existing full-screen viewer with
 * every image in the same message. Triggers carry the gallery metadata as data
 * attributes, so the gallery follows the rendered document order even while a
 * streaming message grows.
 */
export function ChatImageGalleryProvider({
  children,
}: {
  children: ReactNode;
}) {
  const parent = useChatImageGallery();
  const generatedKey = useId();
  const groupKey = parent?.groupKey ?? generatedKey;
  const [images, setImages] = useState<ReaderGalleryImage[]>([]);
  const [names, setNames] = useState<Record<string, string>>({});
  const [activeKey, setActiveKey] = useState<string | null>(null);
  const triggerRef = useRef<HTMLElement | null>(null);

  const openImage = useCallback(
    (key: string, trigger: HTMLElement | null) => {
      if (!trigger) return;
      const group = trigger.dataset.chatImageGroup ?? groupKey;
      const nextImages: ReaderGalleryImage[] = [];
      const nextNames: Record<string, string> = {};

      for (const node of document.querySelectorAll<HTMLElement>(
        "[data-chat-image-key]",
      )) {
        if (node.dataset.chatImageGroup !== group) continue;
        const imageEl = node.querySelector<HTMLImageElement>("img");
        const nodeKey = node.dataset.chatImageKey;
        const src = imageEl?.currentSrc || imageEl?.src;
        if (!nodeKey || !src) continue;
        const name = node.dataset.chatImageName || imageEl?.alt || "";
        nextImages.push({
          key: nodeKey,
          src,
          alt: imageEl?.alt || name,
          pageId: group,
        });
        if (name) nextNames[nodeKey] = name;
      }

      if (!nextImages.some((image) => image.key === key)) return;
      triggerRef.current = trigger;
      setImages(nextImages);
      setNames(nextNames);
      setActiveKey(key);
    },
    [groupKey],
  );

  const close = useCallback(() => {
    const trigger = triggerRef.current;
    triggerRef.current = null;
    setActiveKey(null);
    requestAnimationFrame(() => {
      if (trigger?.isConnected) trigger.focus();
    });
  }, []);
  const selectImage = useCallback((key: string) => {
    setActiveKey(key);
  }, []);

  // Nested renderers (Markdown inside a message) join the outer gallery.
  if (parent) return <>{children}</>;

  return (
    <ChatImageGalleryContext.Provider value={{ groupKey, openImage }}>
      {children}
      {activeKey ? (
        <ReaderImageViewer
          images={images}
          activeKey={activeKey}
          onSelect={selectImage}
          onClose={close}
          fileNameFor={(image) => {
            const index = images.findIndex((item) => item.key === image.key);
            const name = names[image.key] || image.alt || "image";
            return ReaderImagePng.fileName(name, index >= 0 ? index + 1 : 1);
          }}
          onMessage={notify}
        />
      ) : null}
    </ChatImageGalleryContext.Provider>
  );
}

/** Markdown/chat image trigger for the shared reader lightbox. */
export function ChatImageView({
  src,
  alt,
  caption,
  imgProps,
}: {
  src: string;
  alt: string;
  caption?: string;
  imgProps?: ImgHTMLAttributes<HTMLImageElement>;
}) {
  const { t } = useTranslation();
  const gallery = useChatImageGallery();
  const imageKey = useId();
  const name = caption?.trim() || alt;

  if (!gallery) {
    return (
      // eslint-disable-next-line @next/next/no-img-element
      <img src={src} alt={alt} loading="lazy" {...imgProps} />
    );
  }

  return (
    <button
      type="button"
      onClick={(event) => gallery?.openImage(imageKey, event.currentTarget)}
      aria-label={
        name ? `${t("View full-size image")}: ${name}` : t("View full-size image")
      }
      aria-haspopup="dialog"
      data-chat-image-key={imageKey}
      data-chat-image-group={gallery?.groupKey ?? ""}
      data-chat-image-name={name || undefined}
      className="inline-block max-w-full cursor-zoom-in rounded-lg text-left focus-visible:outline-hidden focus-visible:ring-2 focus-visible:ring-[var(--ring)] focus-visible:ring-offset-2 focus-visible:ring-offset-[var(--background)]"
    >
      {/* eslint-disable-next-line @next/next/no-img-element */}
      <img src={src} alt={alt} loading="lazy" {...imgProps} />
    </button>
  );
}
