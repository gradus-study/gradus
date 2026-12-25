// MIT-licensed project file (not derived from DeepTutor sources).
/** Formulas between `$$` that a model has written with one `$$` too many or too few. The Markdown
 *  parser pairs them in the order they come, so one of them turns every formula after it inside out:
 *  words become formulas and formulas become words. Here the damage stays with the broken one. */
import { mapMarkdownProse } from "./latex-normalize";

const MATH = /\\[a-zA-Z]+|\\\\|[\^_]/;
const HAN = /[\p{Script=Han}\p{Script=Hiragana}\p{Script=Katakana}\p{Script=Hangul}]/u;
/** What can stand before a formula that has its line for itself: quote marks and a list marker. */
const LEAD = /^\s*(?:>\s?)*(?:(?:[-+*]|\d{1,9}[.)])\s+)?/;

interface Line {
  text: string;
  /** Where each `$$` is; one in a code span or after a backslash is none. */
  at: number[];
  /** Up to where the line is a quote or a list item. */
  start: number;
  /** It starts, or ends, with a `$$`. */
  opens: boolean;
  closes: boolean;
  isBlank: boolean;
  /** Nothing but a `$$`. */
  isFence: boolean;
}

function read(text: string): Line {
  const words = text.replace(/(`+)[^`]+\1/g, (code) => "`".repeat(code.length));
  const at: number[] = [];
  for (let i = 0; i < words.length; i += 1) {
    if (words[i] === "\\") i += 1;
    else if (words.startsWith("$$", i)) {
      at.push(i);
      i += 1;
    }
  }
  const start = LEAD.exec(text)![0].length;
  const end = text.trimEnd().length;
  const opens = at[0] === start;
  const closes = at.length > 0 && at.at(-1)! + 2 === end;
  return {
    text, at, start, opens, closes, isBlank: start >= end,
    isFence: at.length === 1 && opens && closes,
  };
}

/** Whether a formula can end here: all of its braces and environments are closed. */
function isWhole(body: string): boolean {
  let braces = 0;
  let environments = 0;
  for (const [token] of body.matchAll(/\\begin\b|\\end\b|\\[^a-zA-Z]|[{}]/g)) {
    if (token === "{") braces += 1;
    else if (token === "}") braces -= 1;
    else if (token === "\\begin") environments += 1;
    else if (token === "\\end") environments -= 1;
  }
  return braces <= 0 && environments <= 0 && !/\\\\\s*$/.test(body);
}

/** Words outside of all braces: those of a formula are in some, as in `\text{...}`, which can
 *  still be being written. */
function isProse(text: string): boolean {
  let outside = text;
  for (let before = ""; before !== outside; ) {
    before = outside;
    outside = before.replace(/\{[^{}]*(?:\}|$)/g, "");
  }
  return HAN.test(outside);
}

/** The line that ends the formula which line `from` leaves open, or `stop`: the line before which
 *  it must end, as nothing ends it. Undefined: the text is not that far yet. */
function findEnd(lines: Line[], from: number): number | { stop: number } | undefined {
  const { isFence, closes } = lines[from];
  for (let i = from + 1; i < lines.length; i += 1) {
    const line = lines[i];
    if (line.isBlank) {
      if (i === lines.length - 1) return undefined;
      const body = lines.slice(isFence ? from + 1 : from, i).map(({ text }) => text).join("\n");
      if (!isFence && isWhole(body)) return { stop: i };
      // A formula can have blank lines, but no words after them.
      const next = lines.slice(i).find(({ isBlank }) => !isBlank);
      if (next && next.at.length === 0 && isProse(next.text)
        && (!isFence || !body.trim() || (MATH.test(body) && isWhole(body)))) return { stop: i };
    } else if (line.at.length === 0) {
      // Words with a formula of their own.
      if (/(?<!\\)\$/.test(line.text) && isProse(line.text)) return { stop: i };
    } else if (line.at.length % 2 === 0) {
      // Between `$$` are the words after one formula and before the next: too unusual to mend.
      const inside = line.text.slice(line.at[0] + 2, line.at[1]);
      return isProse(inside) && !/[=+\-*/<>^_\\]/.test(inside) ? undefined : { stop: i };
    } else if (line.isFence) {
      // `a = b$$` lacks its beginning: this `$$` belongs to the next formula.
      return closes && !isFence && i === from + 1 ? { stop: i } : i;
    } else {
      return line.opens && MATH.test(line.text) ? { stop: i } : i;
    }
  }
  return undefined;
}

const withoutFences = (text: string, at: number[]) =>
  at.reduceRight((rest, index) => rest.slice(0, index) + rest.slice(index + 2), text);
const asText = (text: string, index: number) =>
  `${text.slice(0, index)}\\$\\$${text.slice(index + 2)}`;

function mend(text: string): string {
  if (!text.includes("$$")) return text;
  const lines = text.split("\n").map(read);
  const mended = lines.map((line) => line.text);
  for (let i = 0; i < lines.length; i += 1) {
    const { text: words, at, opens, closes, isFence, start } = lines[i];
    if (at.length % 2 === 0) continue;
    // The last line can still be going on.
    const isLast = i === lines.length - 1;
    if (at.length > 1 && opens && closes) {
      if (!isLast) mended[i] = withoutFences(words, at.slice(1, -1));
      continue;
    }
    const last = at.at(-1)!;
    if (words[start] === "|") {
      if (!isLast) mended[i] = asText(words, last);
      continue;
    }
    const end = findEnd(lines, i);
    if (end === undefined) break;
    if (typeof end === "number") {
      i = end;
      continue;
    }
    const first = isFence ? i + 1 : i;
    let close = first;
    while (close + 1 < end.stop && !isWhole(mended.slice(first, close + 1).join("\n"))) close += 1;
    const isFormula = opens && at.length === 1 && close < end.stop
      && (!isFence || MATH.test(mended.slice(first, close + 1).join("\n")));
    if (isFormula) {
      const fence = isFence ? `\n${words.slice(0, start)}$$` : "$$";
      mended[close] = mended[close].trimEnd() + fence;
      i = close;
    } else if (closes && !opens && at.length === 1
      && MATH.test(words) && !isProse(words.slice(start, last))) {
      mended[i] = `${words.slice(0, start)}$$${words.slice(start)}`;
    } else {
      mended[i] = asText(words, last);
    }
  }
  return mended.join("\n");
}

/** What is right stays as it is, and so does the end of a text that is still being written. */
export function mendDisplayMath(content: string): string {
  return mapMarkdownProse(content, mend);
}
