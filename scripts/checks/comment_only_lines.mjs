import { createRequire } from "node:module";
import path from "node:path";
import { readFileSync, writeFileSync } from "node:fs";
import { pathToFileURL } from "node:url";

const require = createRequire(path.resolve(process.cwd(), "package.json"));
const ts = require("typescript");
export function commentOnlyLines(source, filePath) {
  const extension = path.extname(filePath).toLowerCase();
  const jsx = extension === ".tsx" || extension === ".jsx";
  const scanner = ts.createScanner(
    ts.ScriptTarget.Latest,
    false,
    jsx ? ts.LanguageVariant.JSX : ts.LanguageVariant.Standard,
    source,
  );
  const allowed = new Uint8Array(source.length);
  for (let index = 0; index < source.length; index += 1) {
    if (/\s/u.test(source[index])) allowed[index] = 1;
  }

  while (true) {
    const kind = scanner.scan();
    if (kind === ts.SyntaxKind.EndOfFileToken) break;
    const start = scanner.getTokenPos();
    const end = scanner.getTextPos();
    const comment =
      kind === ts.SyntaxKind.SingleLineCommentTrivia ||
      kind === ts.SyntaxKind.MultiLineCommentTrivia;
    if (comment) {
      allowed.fill(1, start, end);
    }
  }

  if (jsx) {
    const scriptKind = extension === ".tsx" ? ts.ScriptKind.TSX : ts.ScriptKind.JSX;
    const sourceFile = ts.createSourceFile(
      filePath,
      source,
      ts.ScriptTarget.Latest,
      true,
      scriptKind,
    );
    const visit = (node) => {
      if (ts.isJsxText(node)) {
        const start = node.getStart(sourceFile);
        const end = node.getEnd();
        for (let index = start; index < end; index += 1) {
          if (!/\s/u.test(source[index])) allowed[index] = 0;
        }
      } else if (ts.isJsxExpression(node) && !node.expression) {
        const start = node.getStart(sourceFile);
        const end = node.getEnd();
        if (source.slice(start, end).includes("/*") || source.slice(start, end).includes("//")) {
          allowed.fill(1, start, end);
        }
      }
      ts.forEachChild(node, visit);
    };
    visit(sourceFile);
  }

  const lines = [];
  let line = 1;
  let lineStart = 0;
  for (let index = 0; index <= source.length; index += 1) {
    if (index < source.length && source[index] !== "\n") continue;
    let onlyTrivia = true;
    for (let offset = lineStart; offset < index; offset += 1) {
      if (!allowed[offset]) {
        onlyTrivia = false;
      }
    }
    if (onlyTrivia && !(index === source.length && lineStart === source.length)) lines.push(line);
    line += 1;
    lineStart = index + 1;
  }
  return lines;
}

if (process.argv[1] && import.meta.url === pathToFileURL(path.resolve(process.argv[1])).href) {
  const [outputPath, ...sourcePaths] = process.argv.slice(2);
  if (!outputPath || sourcePaths.length === 0) {
    throw new Error("Usage: node comment_only_lines.mjs <output.json> <source...>");
  }
  const result = {};
  for (const sourcePath of sourcePaths) {
    const absolutePath = path.resolve(sourcePath);
    const source = readFileSync(absolutePath, "utf8");
    const relativePath = path.relative(process.cwd(), absolutePath).split(path.sep).join("/");
    result[relativePath] = commentOnlyLines(source, absolutePath);
  }
  writeFileSync(outputPath, `${JSON.stringify(result)}\n`, "utf8");
}
