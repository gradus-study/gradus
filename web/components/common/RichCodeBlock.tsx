"use client";
// Modified by the Gradus project, 2026.
/// <reference path="./react-syntax-highlighter-prism-themes.d.ts" />

import { useEffect, useRef, useState } from "react";
import type React from "react";
import type { SyntaxHighlighterProps } from "react-syntax-highlighter";
import SyntaxHighlighter from "react-syntax-highlighter/dist/esm/prism-light";
import bash from "react-syntax-highlighter/dist/esm/languages/prism/bash";
import c from "react-syntax-highlighter/dist/esm/languages/prism/c";
import cpp from "react-syntax-highlighter/dist/esm/languages/prism/cpp";
import java from "react-syntax-highlighter/dist/esm/languages/prism/java";
import javascript from "react-syntax-highlighter/dist/esm/languages/prism/javascript";
import json from "react-syntax-highlighter/dist/esm/languages/prism/json";
import latex from "react-syntax-highlighter/dist/esm/languages/prism/latex";
import markdown from "react-syntax-highlighter/dist/esm/languages/prism/markdown";
import matlab from "react-syntax-highlighter/dist/esm/languages/prism/matlab";
import python from "react-syntax-highlighter/dist/esm/languages/prism/python";
import r from "react-syntax-highlighter/dist/esm/languages/prism/r";
import sql from "react-syntax-highlighter/dist/esm/languages/prism/sql";
import typescript from "react-syntax-highlighter/dist/esm/languages/prism/typescript";

import {
  getCodeBlockTheme,
  getCodeBlockThemeBackground,
} from "./code-block-themes";
import { useAppShell } from "../../context/AppShellContext";
import { useSkin } from "@/hooks/useSkin";
import { DEFAULT_CODE_BLOCK_THEME } from "@/context/app-shell-storage";

const EAGER_LANGUAGES: Record<string, unknown> = {
  python,
  javascript,
  typescript,
  c,
  cpp,
  java,
  bash,
  json,
  latex,
  sql,
  matlab,
  r,
  markdown,
};

export const EAGER_PRISM_LANGUAGES: readonly string[] = Object.keys(EAGER_LANGUAGES);

const LAZY_LANGUAGE_LOADERS: Record<string, () => Promise<{ default?: unknown }>> = {
  yaml: () => import("react-syntax-highlighter/dist/esm/languages/prism/yaml"),
  markup: () => import("react-syntax-highlighter/dist/esm/languages/prism/markup"),
  rust: () => import("react-syntax-highlighter/dist/esm/languages/prism/rust"),
  ruby: () => import("react-syntax-highlighter/dist/esm/languages/prism/ruby"),
  go: () => import("react-syntax-highlighter/dist/esm/languages/prism/go"),
  csharp: () => import("react-syntax-highlighter/dist/esm/languages/prism/csharp"),
  kotlin: () => import("react-syntax-highlighter/dist/esm/languages/prism/kotlin"),
  docker: () => import("react-syntax-highlighter/dist/esm/languages/prism/docker"),
  css: () => import("react-syntax-highlighter/dist/esm/languages/prism/css"),
  scss: () => import("react-syntax-highlighter/dist/esm/languages/prism/scss"),
  diff: () => import("react-syntax-highlighter/dist/esm/languages/prism/diff"),
  graphql: () => import("react-syntax-highlighter/dist/esm/languages/prism/graphql"),
  toml: () => import("react-syntax-highlighter/dist/esm/languages/prism/toml"),
  ini: () => import("react-syntax-highlighter/dist/esm/languages/prism/ini"),
  powershell: () => import("react-syntax-highlighter/dist/esm/languages/prism/powershell"),
  swift: () => import("react-syntax-highlighter/dist/esm/languages/prism/swift"),
  php: () => import("react-syntax-highlighter/dist/esm/languages/prism/php"),
  perl: () => import("react-syntax-highlighter/dist/esm/languages/prism/perl"),
  lua: () => import("react-syntax-highlighter/dist/esm/languages/prism/lua"),
  scala: () => import("react-syntax-highlighter/dist/esm/languages/prism/scala"),
  haskell: () => import("react-syntax-highlighter/dist/esm/languages/prism/haskell"),
  elixir: () => import("react-syntax-highlighter/dist/esm/languages/prism/elixir"),
  clojure: () => import("react-syntax-highlighter/dist/esm/languages/prism/clojure"),
  dart: () => import("react-syntax-highlighter/dist/esm/languages/prism/dart"),
  nginx: () => import("react-syntax-highlighter/dist/esm/languages/prism/nginx"),
  makefile: () => import("react-syntax-highlighter/dist/esm/languages/prism/makefile"),
};

const REGISTERED_LANGUAGES = new Set<string>();
for (const [name, definition] of Object.entries(EAGER_LANGUAGES)) {
  SyntaxHighlighter.registerLanguage(name, definition);
  REGISTERED_LANGUAGES.add(name);
}

const LANGUAGE_ALIASES: Record<string, string> = {
  py: "python",
  js: "javascript",
  mjs: "javascript",
  cjs: "javascript",
  ts: "typescript",
  mts: "typescript",
  cts: "typescript",
  "c++": "cpp",
  cc: "cpp",
  cxx: "cpp",
  hpp: "cpp",
  hh: "cpp",
  hxx: "cpp",
  sh: "bash",
  shell: "bash",
  zsh: "bash",
  jsonc: "json",
  tex: "latex",
  md: "markdown",
  yml: "yaml",
  html: "markup",
  htm: "markup",
  xml: "markup",
  svg: "markup",
  rs: "rust",
  rb: "ruby",
  cs: "csharp",
  kt: "kotlin",
  kts: "kotlin",
  dockerfile: "docker",
};

const PENDING_LANGUAGE_LOADS = new Map<string, Promise<boolean>>();

type SyntaxHighlighterComponent = React.ComponentType<SyntaxHighlighterProps>;
let cachedFullPrism: SyntaxHighlighterComponent | null = null;
let pendingFullPrismLoad: Promise<SyntaxHighlighterComponent | null> | null = null;

function loadFullPrism(): Promise<SyntaxHighlighterComponent | null> {
  if (cachedFullPrism) return Promise.resolve(cachedFullPrism);
  if (pendingFullPrismLoad) return pendingFullPrismLoad;

  pendingFullPrismLoad = import("react-syntax-highlighter/dist/esm/prism")
    .then((mod) => {
      const comp = (mod?.default ?? mod) as SyntaxHighlighterComponent | undefined;
      if (!comp) return null;
      cachedFullPrism = comp;
      return comp;
    })
    .catch(() => null)
    .finally(() => {
      pendingFullPrismLoad = null;
    });

  return pendingFullPrismLoad;
}

export function resolvePrismLanguage(lang: string): string {
  const normalized = (lang || "").trim().toLowerCase();
  return LANGUAGE_ALIASES[normalized] ?? normalized;
}

function ensureLanguageLoaded(canonicalLang: string): Promise<boolean> {
  if (REGISTERED_LANGUAGES.has(canonicalLang)) {
    return Promise.resolve(true);
  }
  const loader = LAZY_LANGUAGE_LOADERS[canonicalLang];
  if (!loader) {
    return Promise.resolve(false);
  }
  const existing = PENDING_LANGUAGE_LOADS.get(canonicalLang);
  if (existing) return existing;

  const promise = loader()
    .then((mod) => {
      const definition = mod?.default ?? mod;
      if (!definition) return false;
      SyntaxHighlighter.registerLanguage(canonicalLang, definition);
      REGISTERED_LANGUAGES.add(canonicalLang);
      return true;
    })
    .catch(() => false)
    .finally(() => {
      PENDING_LANGUAGE_LOADS.delete(canonicalLang);
    });

  PENDING_LANGUAGE_LOADS.set(canonicalLang, promise);
  return promise;
}

/**
 * The default code theme is dark (One Dark), the loudest block on a light
 * Clarity page. Under light Clarity the default renders as One Light; an
 * explicitly chosen other theme is kept.
 */
export function effectiveCodeBlockTheme(id: string, clarityLight: boolean): string {
  return clarityLight && id === DEFAULT_CODE_BLOCK_THEME ? "oneLight" : id;
}

const MONOSPACE =
  'ui-monospace, SFMono-Regular, Menlo, Monaco, Consolas, "Liberation Mono", "Courier New", monospace';

const PLAIN_LANGS = new Set(["", "text", "txt", "plain", "plaintext", "none"]);
const DEFAULT_CODE_BLOCK_BACKGROUND = "#1f2937";
const DEFAULT_CODE_BLOCK_FOREGROUND = "#e5e7eb";

function getCodeBlockThemeForeground(
  style: Record<string, React.CSSProperties>,
): string | undefined {
  const codeStyle = style['code[class*="language-"]'];
  if (codeStyle && typeof codeStyle.color === "string") {
    return codeStyle.color;
  }

  const preStyle = style['pre[class*="language-"]'];
  if (preStyle && typeof preStyle.color === "string") {
    return preStyle.color;
  }

  return undefined;
}

export default function RichCodeBlock({
  raw,
  lang,
  className,
}: {
  raw: string;
  lang: string;
  className?: string;
}) {
  const { codeBlockTheme, codeBlockShowLineNumbers, codeBlockWrapLongLines, theme } =
    useAppShell();
  const clarityLight = useSkin() === "clarity" && theme !== "dark" && theme !== "glass";
  const normalizedLang = (lang || "").toLowerCase();
  const isPlain = PLAIN_LANGS.has(normalizedLang);
  const canonicalLang = isPlain ? "text" : resolvePrismLanguage(normalizedLang);
  const syntaxTheme = getCodeBlockTheme(effectiveCodeBlockTheme(codeBlockTheme, clarityLight));
  const backgroundColor =
    getCodeBlockThemeBackground(syntaxTheme) ?? DEFAULT_CODE_BLOCK_BACKGROUND;
  const textColor =
    getCodeBlockThemeForeground(syntaxTheme) ?? DEFAULT_CODE_BLOCK_FOREGROUND;

  const containerRef = useRef<HTMLDivElement>(null);
  const [nearViewport, setNearViewport] = useState(false);
  const [idleReady, setIdleReady] = useState(false);
  const [loadedLang, setLoadedLang] = useState<string | null>(null);
  const [fullPrism, setFullPrism] = useState<SyntaxHighlighterComponent | null>(
    () => cachedFullPrism,
  );

  useEffect(() => {
    if (nearViewport) return;
    if (typeof IntersectionObserver === "undefined") {
      const timer = window.setTimeout(() => setNearViewport(true), 0);
      return () => window.clearTimeout(timer);
    }
    const el = containerRef.current;
    if (!el) return;

    const observer = new IntersectionObserver(
      (entries) => {
        if (entries.some((entry) => entry.isIntersecting)) {
          setNearViewport(true);
          observer.disconnect();
        }
      },
      { rootMargin: "300px 0px" },
    );
    observer.observe(el);
    return () => observer.disconnect();
  }, [nearViewport]);

  useEffect(() => {
    if (!nearViewport || idleReady) return;
    const win = window as Window & {
      requestIdleCallback?: (cb: () => void, opts?: { timeout: number }) => number;
      cancelIdleCallback?: (id: number) => void;
    };
    if (typeof win.requestIdleCallback === "function") {
      const id = win.requestIdleCallback(() => setIdleReady(true), { timeout: 200 });
      return () => win.cancelIdleCallback?.(id);
    }
    const timer = window.setTimeout(() => setIdleReady(true), 0);
    return () => window.clearTimeout(timer);
  }, [nearViewport, idleReady]);

  const langIsRegistered =
    isPlain ||
    REGISTERED_LANGUAGES.has(canonicalLang) ||
    loadedLang === canonicalLang;
  const resolvedFullPrism = fullPrism ?? cachedFullPrism;

  useEffect(() => {
    if (!nearViewport || !idleReady || isPlain || langIsRegistered) return;
    let cancelled = false;
    const load = async () => {
      if (LAZY_LANGUAGE_LOADERS[canonicalLang]) {
        const ok = await ensureLanguageLoaded(canonicalLang);
        if (!cancelled && ok) {
          setLoadedLang(canonicalLang);
          return;
        }
      }
      if (resolvedFullPrism) return;
      const comp = await loadFullPrism();
      if (!cancelled && comp) {
        setFullPrism(() => comp);
      }
    };
    void load();
    return () => {
      cancelled = true;
    };
  }, [nearViewport, idleReady, isPlain, langIsRegistered, canonicalLang, resolvedFullPrism]);

  const ActiveHighlighter: SyntaxHighlighterComponent | null =
    isPlain || langIsRegistered ? SyntaxHighlighter : resolvedFullPrism;

  const shouldHighlight =
    nearViewport &&
    idleReady &&
    (isPlain ? codeBlockShowLineNumbers : ActiveHighlighter !== null);

  const preStyle: React.CSSProperties = {
    margin: 0,
    borderRadius: 0,
    background: backgroundColor,
    color: textColor,
    padding: "1rem",
    fontSize: "0.875rem",
    lineHeight: "1.7",
    overflowX: codeBlockWrapLongLines ? "hidden" : "auto",
    whiteSpace: codeBlockWrapLongLines ? "pre-wrap" : "pre",
    wordWrap: codeBlockWrapLongLines ? "break-word" : "normal",
  };

  const codeStyle: React.CSSProperties = {
    fontFamily: MONOSPACE,
    ...(codeBlockWrapLongLines ? { wordWrap: "break-word" } : {}),
  };

  // Reserve the same horizontal gutter width on the initial plain paint when
  // line numbers are enabled so highlighting after idle does not shift layout.
  // react-syntax-highlighter defaults to inline line numbers with
  // minWidth: `${digits}.25em` and paddingRight: `1em` regardless of wrapLongLines.
  const lineCount = raw ? raw.replace(/\n$/, "").split("\n").length : 1;
  const lineNumberDigits = String(Math.max(1, lineCount)).length;
  const plainPreStyle: React.CSSProperties = codeBlockShowLineNumbers
    ? {
        ...preStyle,
        paddingLeft: `calc(1rem + ${lineNumberDigits + 1}.25em)`,
      }
    : preStyle;

  return (
    <div
      ref={containerRef}
      className={`md-code-block overflow-hidden rounded-xl border border-[var(--border)] ${
        className || ""
      }`}
      style={{ backgroundColor, color: textColor }}
    >
      {!isPlain ? (
        <div
          className="border-b border-[var(--border)] px-3 py-2 text-[11px] font-medium uppercase tracking-wider"
          style={{ color: textColor, opacity: 0.8 }}
        >
          {normalizedLang}
        </div>
      ) : null}
      {shouldHighlight && ActiveHighlighter ? (
        <ActiveHighlighter
          language={canonicalLang}
          style={syntaxTheme}
          PreTag="pre"
          customStyle={preStyle}
          codeTagProps={{
            className: "md-code-block__code",
            style: codeStyle,
          }}
          showLineNumbers={codeBlockShowLineNumbers}
          lineNumberStyle={
            codeBlockShowLineNumbers ? { boxSizing: "content-box" } : undefined
          }
          wrapLongLines={codeBlockWrapLongLines}
          // react-syntax-highlighter's highlight.js forces `display:flex` onto
          // each per-line span when BOTH wrapLongLines and showLineNumbers are
          // on (so the line-number gutter can align in a column). That flex
          // layout makes each token span a flex item with the default
          // `min-width:auto`, which cannot shrink below content size — so a
          // long unbreakable token overflows the line wrapper and defeats
          // `overflow-wrap:break-word` set on <pre>/<code>. Overriding the
          // per-line wrapper back to `display:block` lets the tokens flow as
          // normal inline content, where `overflow-wrap:break-word` can
          // actually break long tokens.
          lineProps={
            codeBlockWrapLongLines && codeBlockShowLineNumbers
              ? { style: { display: "block" } }
              : undefined
          }
        >
          {raw}
        </ActiveHighlighter>
      ) : (
        <pre className="md-code-block__pre" style={plainPreStyle}>
          <code className="md-code-block__code" style={codeStyle}>
            {raw}
          </code>
        </pre>
      )}
    </div>
  );
}
