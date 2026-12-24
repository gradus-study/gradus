// MIT-licensed project file (not derived from DeepTutor sources).
//
// Tokyo Night Storm — a Prism syntax theme for react-syntax-highlighter.
// The colour palette is taken from the Tokyo Night Storm variant of
// enkia/tokyo-night-vscode-theme (MIT, Copyright (c) 2018-present Enkia);
// see THIRD_PARTY_NOTICES.md. The Prism style object below is an independent
// implementation modelled on the shape of the shipped prism styles. It is a
// dark theme: the editor surface is #24283b with light #a9b1d6 text, the same
// way the other dark prism styles carry their own dark background.
//
// No fontFamily is declared so code blocks inherit the app's configured
// monospace font instead of naming platform fonts.

import type { CSSProperties } from "react";

type PrismTheme = { [key: string]: CSSProperties };

const BACKGROUND = "#24283b";
const FOREGROUND = "#a9b1d6";
const COMMENT = "#565f89";
const PURPLE = "#bb9af7";
const GREEN = "#9ece6a";
const ORANGE = "#ff9e64";
const BLUE = "#7aa2f7";
const LIGHT_BLUE = "#c0caf5";
const CYAN = "#89ddff";
const TEAL = "#2ac3de";
const AQUA = "#73daca";
const RED = "#f7768e";
const REGEX = "#b4f9f8";
const SELECTION = "#364a82";
const LINE_NUMBERS = "#3b4261";

const base: CSSProperties = {
  background: BACKGROUND,
  color: FOREGROUND,
  direction: "ltr",
  textAlign: "left",
  whiteSpace: "pre",
  wordSpacing: "normal",
  wordBreak: "normal",
  lineHeight: "1.5",
  MozTabSize: "2",
  OTabSize: "2",
  tabSize: "2",
  WebkitHyphens: "none",
  MozHyphens: "none",
  msHyphens: "none",
  hyphens: "none",
};

const selection: CSSProperties = {
  background: SELECTION,
  color: "inherit",
  textShadow: "none",
};

const tokyoNightStorm: PrismTheme = {
  'code[class*="language-"]': { ...base },
  'pre[class*="language-"]': {
    ...base,
    padding: "1em",
    margin: "0.5em 0",
    overflow: "auto",
    borderRadius: "0.3em",
  },
  'code[class*="language-"]::-moz-selection': selection,
  'code[class*="language-"] *::-moz-selection': selection,
  'pre[class*="language-"] *::-moz-selection': selection,
  'code[class*="language-"]::selection': selection,
  'code[class*="language-"] *::selection': selection,
  'pre[class*="language-"] *::selection': selection,
  ':not(pre) > code[class*="language-"]': {
    background: BACKGROUND,
    padding: "0.2em 0.3em",
    borderRadius: "0.3em",
    whiteSpace: "normal",
  },
  comment: { color: COMMENT, fontStyle: "italic" },
  prolog: { color: COMMENT },
  cdata: { color: COMMENT },
  doctype: { color: FOREGROUND },
  punctuation: { color: CYAN },
  entity: { color: FOREGROUND, cursor: "help" },
  "attr-name": { color: AQUA },
  "class-name": { color: TEAL },
  boolean: { color: ORANGE },
  constant: { color: ORANGE },
  number: { color: ORANGE },
  atrule: { color: PURPLE },
  keyword: { color: PURPLE },
  property: { color: AQUA },
  tag: { color: RED },
  symbol: { color: ORANGE },
  deleted: { color: RED },
  important: { color: PURPLE },
  selector: { color: GREEN },
  string: { color: GREEN },
  char: { color: GREEN },
  builtin: { color: TEAL },
  inserted: { color: GREEN },
  regex: { color: REGEX },
  "attr-value": { color: GREEN },
  "attr-value > .token.punctuation": { color: GREEN },
  variable: { color: LIGHT_BLUE },
  operator: { color: CYAN },
  function: { color: BLUE },
  url: { color: REGEX },
  "attr-value > .token.punctuation.attr-equals": { color: FOREGROUND },
  ".line-numbers-rows": {
    color: LINE_NUMBERS,
    borderColor: LINE_NUMBERS,
  },
  bold: { fontWeight: "bold" },
  italic: { fontStyle: "italic" },
};

export default tokyoNightStorm;
