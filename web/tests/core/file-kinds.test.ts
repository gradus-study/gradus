// Modified by the Gradus project, 2026.
import test from "node:test";
import assert from "node:assert/strict";

import { classifyFile, isSvgFilename, officeKind } from "../../core/composer/file-kinds";

function makeFile(name: string, type = "", size = 0): File {
  // File constructor available in modern Node runtimes.
  return new File([new Uint8Array(size)], name, { type });
}

// classifyFile ---------------------------------------------------------------

test("classifyFile: image via MIME", () => {
  assert.equal(classifyFile(makeFile("x.png", "image/png")), "image");
  assert.equal(classifyFile(makeFile("x.jpg", "image/jpeg")), "image");
});

test("classifyFile: doc via MIME", () => {
  assert.equal(
    classifyFile(
      makeFile(
        "a.docx",
        "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
      ),
    ),
    "doc",
  );
  assert.equal(classifyFile(makeFile("b.pdf", "application/pdf")), "doc");
});

test("classifyFile: doc via extension fallback when MIME empty", () => {
  assert.equal(classifyFile(makeFile("report.pptx")), "doc");
  assert.equal(classifyFile(makeFile("REPORT.XLSX")), "doc");
});

test("classifyFile: accepts text & code", () => {
  assert.equal(classifyFile(makeFile("notes.txt", "text/plain")), "doc");
  assert.equal(classifyFile(makeFile("README.md", "text/markdown")), "doc");
  assert.equal(classifyFile(makeFile("main.py", "text/x-python")), "doc");
  // Empty MIME (common for code files) still accepted via extension
  assert.equal(classifyFile(makeFile("script.js")), "doc");
  assert.equal(classifyFile(makeFile("config.yaml")), "doc");
  assert.equal(classifyFile(makeFile("data.csv")), "doc");
});

test("classifyFile: SVG classified as doc (not image)", () => {
  // SVG has an image/* MIME but we route it through text extraction so the
  // LLM gets its XML source. Thumbnail preview still renders via <img>.
  assert.equal(classifyFile(makeFile("logo.svg", "image/svg+xml")), "doc");
  assert.equal(classifyFile(makeFile("icon.SVG")), "doc");
});

test("isSvgFilename: case-insensitive extension check", () => {
  assert.equal(isSvgFilename("foo.svg"), true);
  assert.equal(isSvgFilename("FOO.SVG"), true);
  assert.equal(isSvgFilename("foo.svg.bak"), false);
  assert.equal(isSvgFilename("foo.png"), false);
});

test("classifyFile: rejects unsupported", () => {
  assert.equal(classifyFile(makeFile("a.zip", "application/zip")), null);
  assert.equal(
    classifyFile(makeFile("a.exe", "application/x-msdownload")),
    null,
  );
  assert.equal(classifyFile(makeFile("noext")), null);
});

test("officeKind: by extension or MIME type, nothing for other files", () => {
  const names = ["a.DOCX", "a.xlsm", "a.pptx", "a.doc", "a.pdf", "noext"];
  assert.deepEqual(
    names.map((name) => officeKind(name)),
    ["docx", "xlsx", "office-text", "office-text", null, null],
  );
  assert.equal(officeKind("noext", "application/msword"), "office-text");
});
