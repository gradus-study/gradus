// Modified by the Gradus project, 2026.
declare module "react-syntax-highlighter/dist/esm/styles/prism/*" {
  import type { CSSProperties } from "react";

  const theme: Record<string, CSSProperties>;
  export default theme;
}

declare module "react-syntax-highlighter/dist/esm/prism-light" {
  import type * as React from "react";
  import type { SyntaxHighlighterProps } from "react-syntax-highlighter";

  export default class PrismLight extends React.Component<SyntaxHighlighterProps> {
    static registerLanguage(name: string, func: unknown): void;
    static alias(name: string, aliases: string | string[]): void;
  }
}

declare module "react-syntax-highlighter/dist/esm/prism" {
  import type * as React from "react";
  import type { SyntaxHighlighterProps } from "react-syntax-highlighter";

  const Prism: React.ComponentType<SyntaxHighlighterProps>;
  export default Prism;
}

declare module "react-syntax-highlighter/dist/esm/languages/prism/*" {
  const language: unknown;
  export default language;
}
