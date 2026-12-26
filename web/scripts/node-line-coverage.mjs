// MIT-licensed project file (not derived from DeepTutor sources).
/**
 * Map Node's LCOV output for compiled tests back to their TypeScript sources.
 *
 * Usage: node node-line-coverage.mjs <compiled.lcov> <source.lcov>
 */
import { readdirSync, readFileSync, writeFileSync } from "node:fs";
import path from "node:path";
import { fileURLToPath } from "node:url";

const webRoot = path.resolve(path.dirname(fileURLToPath(import.meta.url)), "..");
const compiledRoot = path.join(webRoot, "dist", "node-tests");
const DIGITS = "ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789+/";

function decodeSegment(segment) {
  const fields = [];
  let value = 0;
  let shift = 0;
  for (const character of segment) {
    const digit = DIGITS.indexOf(character);
    if (digit < 0) throw new Error(`Invalid source-map character: ${character}`);
    value += (digit & 31) << shift;
    shift += 5;
    if (digit & 32) continue;
    fields.push(value & 1 ? -(value >> 1) : value >> 1);
    value = 0;
    shift = 0;
  }
  if (shift !== 0) throw new Error("Incomplete source-map segment.");
  return fields;
}

function sourceLines(mappings, sourceCount) {
  const byGeneratedLine = new Map();
  let sourceIndex = 0;
  let originalLine = 0;
  for (const [generatedIndex, encodedLine] of mappings.split(";").entries()) {
    let generatedColumn = 0;
    const generatedLine = generatedIndex + 1;
    for (const segment of encodedLine.split(",")) {
      if (!segment) continue;
      const fields = decodeSegment(segment);
      generatedColumn += fields[0];
      if (fields.length < 4) continue;
      sourceIndex += fields[1];
      originalLine += fields[2];
      if (sourceIndex < 0 || sourceIndex >= sourceCount) {
        throw new Error("Source-map segment references a missing source.");
      }
      const lines = byGeneratedLine.get(generatedLine) ?? new Map();
      const originalLines = lines.get(sourceIndex) ?? new Set();
      originalLines.add(originalLine + 1);
      lines.set(sourceIndex, originalLines);
      byGeneratedLine.set(generatedLine, lines);
    }
  }
  return byGeneratedLine;
}

function readLcov(file) {
  const records = new Map();
  let current;
  for (const row of readFileSync(file, "utf8").split("\n")) {
    if (row.startsWith("SF:")) {
      const filename = row.slice(3).trim();
      const absolute = filename.startsWith("file:")
        ? fileURLToPath(filename)
        : path.resolve(webRoot, filename);
      current = new Map();
      records.set(absolute, current);
    } else if (row.startsWith("DA:") && current) {
      const [line, count] = row.slice(3).split(",").map(Number);
      current.set(line, count);
    }
  }
  return records;
}

function sourcePath(mapFile, sourceRoot, source) {
  if (source.startsWith("file:")) return fileURLToPath(source);
  return path.resolve(path.dirname(mapFile), sourceRoot, source);
}

function isRuntimeSource(filename) {
  const relative = path.relative(webRoot, filename);
  if (relative.startsWith("..") || path.isAbsolute(relative)) return false;
  const parts = relative.split(path.sep);
  const name = parts.at(-1);
  return (
    /\.(?:[cm]?[jt]s|[jt]sx)$/.test(name) &&
    !parts.some((part) =>
      ["tests", "scripts", "eslint", "probe", "generated", "schema"].includes(part),
    ) &&
    !name.endsWith(".d.ts") &&
    !name.includes(".generated.") &&
    !name.includes(".config.")
  );
}

function mapFiles(directory) {
  const files = [];
  for (const entry of readdirSync(directory, { withFileTypes: true })) {
    const filename = path.join(directory, entry.name);
    if (entry.isDirectory()) files.push(...mapFiles(filename));
    else if (entry.isFile() && filename.endsWith(".js.map")) files.push(filename);
  }
  return files.sort();
}

function convert(input, output) {
  const measured = readLcov(input);
  const counts = new Map();
  for (const mapFile of mapFiles(compiledRoot)) {
    const map = JSON.parse(readFileSync(mapFile, "utf8"));
    const generatedFile = mapFile.slice(0, -4);
    const generatedCounts = measured.get(generatedFile);
    const generatedSources = sourceLines(map.mappings, map.sources.length);
    for (const [sourceIndex, source] of map.sources.entries()) {
      const filename = sourcePath(mapFile, map.sourceRoot ?? "", source);
      if (!isRuntimeSource(filename)) continue;
      const sourceCounts = counts.get(filename) ?? new Map();
      for (const [generatedLine, sourceLinesForFile] of generatedSources) {
        const originalLines = sourceLinesForFile.get(sourceIndex);
        if (!originalLines) continue;
        const hits = generatedCounts?.get(generatedLine) ?? 0;
        for (const originalLine of originalLines) {
          sourceCounts.set(originalLine, (sourceCounts.get(originalLine) ?? 0) + hits);
        }
      }
      counts.set(filename, sourceCounts);
    }
  }

  const rows = [];
  for (const [filename, lines] of [...counts.entries()].sort(([left], [right]) =>
    left.localeCompare(right),
  )) {
    const relative = path.relative(webRoot, filename).split(path.sep).join("/");
    rows.push(`SF:${relative}`);
    for (const [line, hits] of [...lines.entries()].sort(([left], [right]) => left - right)) {
      rows.push(`DA:${line},${hits}`);
    }
    rows.push("end_of_record");
  }
  writeFileSync(output, `${rows.join("\n")}\n`);
}

convert(process.argv[2], process.argv[3]);
