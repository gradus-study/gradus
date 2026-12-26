// Modified by the Gradus project, 2026.
import test from "node:test";
import assert from "node:assert/strict";

import { formatBytes } from "../lib/doc-attachments";
import { docIconFor } from "../components/common/doc-icon";

// formatBytes ----------------------------------------------------------------

test("formatBytes: B / KB / MB", () => {
  assert.equal(formatBytes(0), "0 B");
  assert.equal(formatBytes(512), "512 B");
  assert.equal(formatBytes(1024), "1.0 KB");
  assert.equal(formatBytes(1024 * 1024), "1.0 MB");
  assert.equal(formatBytes(5 * 1024 * 1024), "5.0 MB");
});

test("formatBytes: negative / NaN returns empty string", () => {
  assert.equal(formatBytes(-1), "");
  assert.equal(formatBytes(Number.NaN), "");
});

// docIconFor -----------------------------------------------------------------

test("docIconFor: office labels & tints", () => {
  assert.equal(docIconFor("report.pdf").label, "PDF");
  assert.ok(docIconFor("report.pdf").tint.includes("red"));
  assert.equal(docIconFor("report.docx").label, "DOCX");
  assert.equal(docIconFor("report.xlsx").label, "XLSX");
  assert.equal(docIconFor("report.pptx").label, "PPTX");
});

test("docIconFor: code files share a code icon", () => {
  assert.ok(docIconFor("main.py").tint.includes("violet"));
  assert.ok(docIconFor("main.js").tint.includes("violet"));
  assert.ok(docIconFor("main.rs").tint.includes("violet"));
});

test("docIconFor: json/config/data/markup categories", () => {
  assert.ok(docIconFor("data.json").tint.includes("amber"));
  assert.ok(docIconFor("config.yaml").tint.includes("slate"));
  assert.ok(docIconFor("run.sh").tint.includes("slate"));
  assert.ok(docIconFor("table.csv").tint.includes("emerald"));
  assert.ok(docIconFor("doc.md").tint.includes("sky"));
  assert.ok(docIconFor("style.css").tint.includes("pink"));
});

test("docIconFor: fallback for unknown extension", () => {
  assert.equal(docIconFor("mystery.bin").label, "BIN");
  assert.equal(docIconFor("noext").label, "FILE");
});

test("docIconFor: SVG gets its own label", () => {
  assert.equal(docIconFor("logo.svg").label, "SVG");
  assert.ok(docIconFor("logo.svg").tint.includes("teal"));
});
