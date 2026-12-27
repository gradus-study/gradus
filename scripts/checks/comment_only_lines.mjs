import { createRequire } from "node:module";
import path from "node:path";
import { readFileSync, writeFileSync } from "node:fs";
import { pathToFileURL } from "node:url";

const require = createRequire(path.resolve(process.cwd(), "package.json"));
const ts = require("typescript");
export function commentOnlyLines(source, filePath) {
  const extension = path.extname(filePath).toLowerCase();
  const scriptKind =
    {
      ".tsx": ts.ScriptKind.TSX,
      ".jsx": ts.ScriptKind.JSX,
      ".js": ts.ScriptKind.JS,
      ".mjs": ts.ScriptKind.JS,
    }[extension] ?? ts.ScriptKind.TS;
  const sourceFile = ts.createSourceFile(
    filePath,
    source,
    ts.ScriptTarget.Latest,
    true,
    scriptKind,
  );
  const code = new Uint8Array(source.length);
  const visit = (node) => {
    // JSDoc contains parsed type tokens, but none of them execute.
    if (ts.isJSDoc(node)) return;
    // Empty JSX expressions wrap comments in braces that do not execute.
    if (ts.isJsxExpression(node) && !node.expression) {
      const text = source.slice(node.getStart(sourceFile), node.getEnd());
      if (text.includes("/*") || text.includes("//")) return;
    }
    if (ts.isToken(node)) {
      code.fill(1, node.getStart(sourceFile), node.getEnd());
      return;
    }
    for (const child of node.getChildren(sourceFile)) visit(child);
  };
  visit(sourceFile);

  const lines = [];
  let line = 1;
  let lineStart = 0;
  for (let index = 0; index <= source.length; index += 1) {
    if (index < source.length && source[index] !== "\n") continue;
    let onlyTrivia = true;
    for (let offset = lineStart; offset < index; offset += 1) {
      if (code[offset] && !/\s/u.test(source[offset])) {
        onlyTrivia = false;
      }
    }
    if (onlyTrivia && !(index === source.length && lineStart === source.length))
      lines.push(line);
    line += 1;
    lineStart = index + 1;
  }
  return lines;
}

if (
  process.argv[1] &&
  import.meta.url === pathToFileURL(path.resolve(process.argv[1])).href
) {
  const [outputPath, ...inputs] = process.argv.slice(2);
  if (!outputPath || inputs.length === 0) {
    throw new Error(
      "Usage: node comment_only_lines.mjs <output.json> <source...> | --files-from <nul-list>",
    );
  }
  const sourcePaths =
    inputs[0] === "--files-from"
      ? readFileSync(inputs[1], "utf8").split("\0").filter(Boolean)
      : inputs;
  const result = {};
  for (const sourcePath of sourcePaths) {
    if (
      ![".js", ".jsx", ".mjs", ".ts", ".tsx", ".mts"].includes(
        path.extname(sourcePath),
      )
    ) {
      continue;
    }
    const absolutePath = path.resolve(sourcePath);
    const source = readFileSync(absolutePath, "utf8");
    const relativePath = path
      .relative(process.cwd(), absolutePath)
      .split(path.sep)
      .join("/");
    result[relativePath] = commentOnlyLines(source, absolutePath);
  }
  writeFileSync(outputPath, `${JSON.stringify(result)}\n`, "utf8");
}
