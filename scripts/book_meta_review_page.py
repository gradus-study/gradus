#!/usr/bin/env python3
# MIT-licensed project file (not derived from DeepTutor sources).
"""Local review page for uncertain bibliographic entries.

    book_meta_review_page.py --queue review_queue.json --out DIR [--serve --port N]

Writes ``DIR/review.html``: one self-contained file (inline CSS and JavaScript, no external
resource of any kind). Each item shows the current fields with source and confidence, the
candidates, the Open Library / Crossref summaries and the match scores, with input boxes and an
export button that produces the overrides JSON (``{sha256: {field: value, "accept": true}}``)
for ``book_meta_merge.py --overrides``. All document text is HTML-escaped.

``--serve`` serves ``review.html`` only (no directory listing) on the loopback interface (127.0.0.1) and rejects any other Host header.
"""

from __future__ import annotations

import argparse
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
from pathlib import Path
import re
import sys
from typing import Any

if __package__ in {None, ""}:
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from deeptutor.services.rag.book_meta_merge import dedupe_publishers, esc

LOOPBACK = "127.0.0.1"
EDIT_FIELDS = ("title", "subtitle", "authors", "edition", "publisher", "year", "isbn", "doi", "volume", "container_title")
LOOKUP_REASONS = {"ol_low_score", "cr_low_score", "volume_unverified"}

CSS = """
body{font:14px/1.45 system-ui,sans-serif;margin:1.5rem;max-width:70rem}
.item{border:1px solid #bbb;border-radius:6px;margin:1rem 0;padding:.8rem 1rem}
.item h2{font-size:1rem;margin:0 0 .4rem;word-break:break-all}
.reason{display:inline-block;background:#fde8c8;border-radius:4px;padding:0 .4rem;margin:0 .3rem .3rem 0}
table{border-collapse:collapse}td,th{border:1px solid #ddd;padding:.15rem .5rem;text-align:left;vertical-align:top}
pre{background:#f5f5f5;padding:.4rem;overflow:auto;max-height:14rem;font-size:12px}
input[type=text]{width:32rem}
textarea{width:100%;height:14rem}
details{margin:.3rem 0}
"""

JS = """
function warn(m){
  var w = document.getElementById('warn');
  w.textContent = w.textContent + ' ' + m;
}
function gather(){
  document.getElementById('warn').textContent = '';
  var out = {};
  document.querySelectorAll('.item').forEach(function(item){
    var ov = {}, changed = false;
    var use = item.querySelector('input[data-uselookup]');
    if (use && use.checked) {
      var lk = JSON.parse(item.getAttribute('data-lookup') || '{}');
      Object.keys(lk).forEach(function(k){ ov[k] = lk[k]; changed = true; });
    }
    item.querySelectorAll('input[data-field]').forEach(function(inp){
      var f = inp.getAttribute('data-field');
      var v = inp.value;
      var clr = item.querySelector('input[data-clear="' + f + '"]');
      var edited = v !== inp.getAttribute('data-orig');
      var isUser = inp.getAttribute('data-user') === '1';
      if (clr && clr.checked) { ov[f] = ''; changed = true; return; }
      if (v === '') { return; }
      if (f === 'year') {
        var ym = v.match(/(^|\\D)(1[4-9]\\d\\d|20\\d\\d|2100)(?!\\d)/);
        if (!ym) { warn('year ignored (no 4-digit year): ' + v); return; }
        v = ym[2];
        edited = true;
      }
      if (edited || isUser) {
        ov[f] = (f === 'authors') ? v.split(/\\s*[;\uff1b]\\s*/).filter(Boolean) : v;
        changed = true;
      }
    });
    var acc = item.querySelector('input[data-accept]');
    if (acc && acc.checked) { ov.accept = true; changed = true; }
    if (changed) { out[item.getAttribute('data-sha') || item.getAttribute('data-path')] = ov; }
  });
  return out;
}
function doExport(){
  var text = JSON.stringify(gather(), null, 1);
  document.getElementById('export').value = text;
  var blob = new Blob([text], {type: 'application/json'});
  var a = document.createElement('a');
  a.download = 'overrides.json';
  a.textContent = 'download overrides.json';
  a.setAttribute('href', URL.createObjectURL(blob));
  var box = document.getElementById('dl');
  box.textContent = '';
  box.appendChild(a);
}
"""


def _fmt(v: Any) -> str:
    if isinstance(v, list):
        parts = []
        for x in v:
            if isinstance(x, dict):
                parts.append(str(x.get("name") or f"{x.get('given') or ''} {x.get('family') or ''}".strip()))
            else:
                parts.append(_fmt(x))
        return "; ".join(parts)
    return "" if v is None else str(v)


def _cell(c: Any) -> dict[str, Any]:
    return c if isinstance(c, dict) else {"value": c}


def _pre(obj: Any) -> str:
    return f"<pre>{esc(json.dumps(obj, ensure_ascii=False, indent=1))}</pre>"


def lookup_overrides(it: dict[str, Any]) -> dict[str, Any]:
    """Override values taken from the lookup record shown in the item (the 'use lookup record' action)."""
    lookup = it.get("lookup") if isinstance(it.get("lookup"), dict) else {}
    out: dict[str, Any] = {}
    ol, cr = lookup.get("openlibrary"), lookup.get("crossref")
    if isinstance(ol, dict):
        m = re.search(r"(?:1[5-9]|20)\d{2}", str(ol.get("publish_date") or ""))
        vals = {"title": ol.get("title"), "authors": ol.get("authors") or None,
                "publisher": "; ".join(dedupe_publishers(ol.get("publishers") or [])) or None,
                "year": m.group(0) if m else None, "edition": ol.get("edition_name")}
    elif isinstance(cr, dict):
        vals = {"title": cr.get("title"), "container_title": cr.get("container_title"), "year": cr.get("issued_year"),
                "volume": cr.get("volume"), "issue": cr.get("issue"), "pages": cr.get("page"), "doi": cr.get("doi"),
                "authors": _fmt(cr.get("authors")) or None}
    else:
        return {}
    for k, v in vals.items():
        if v not in (None, "", []):
            out[k] = v
    return out


def render_item(it: dict[str, Any]) -> str:
    fields = it.get("fields") if isinstance(it.get("fields"), dict) else {}
    rows = []
    for name, raw in fields.items():
        cell = _cell(raw)
        rows.append(
            f"<tr><th>{esc(name)}</th><td>{esc(_fmt(cell.get('value')))}</td>"
            f"<td>{esc(cell.get('source'))}</td><td>{esc(cell.get('confidence'))}</td></tr>"
        )
    inputs = []
    for f in EDIT_FIELDS:
        cell = _cell(fields.get(f))
        cur = _fmt(cell.get("value"))
        user = "1" if cell.get("source") == "user" else "0"
        inputs.append(
            f"<div><label>{esc(f)} <input type=\"text\" data-field=\"{esc(f)}\" data-orig=\"{esc(cur)}\" "
            f"data-user=\"{user}\" value=\"{esc(cur)}\"></label> "
            f"<label><input type=\"checkbox\" data-clear=\"{esc(f)}\"> clear</label></div>"
        )
    review = it.get("review") if isinstance(it.get("review"), list) else []
    reasons = "".join(f"<span class=\"reason\">{esc(r)}</span>" for r in review)
    lk = lookup_overrides(it) if LOOKUP_REASONS & set(review) else {}
    parts = [
        f"<div class=\"item\" data-path=\"{esc(it.get('source_path'))}\" data-sha=\"{esc(it.get('sha256'))}\" "
        f"data-lookup=\"{esc(json.dumps(lk, ensure_ascii=False))}\">",
        f"<h2>{esc(it.get('source_path'))}</h2>",
        f"<div>{esc(it.get('kind'))} | {esc(it.get('kb'))} | label: {esc(it.get('display_label'))}</div>",
        f"<div>{reasons}</div>",
        "<table><tr><th>field</th><th>value</th><th>source</th><th>confidence</th></tr>" + "".join(rows) + "</table>",
    ]
    if it.get("match"):
        parts.append("<details open><summary>match</summary>" + _pre(it["match"]) + "</details>")
    lookup = it.get("lookup") if isinstance(it.get("lookup"), dict) else {}
    for name in ("openlibrary", "crossref"):
        if lookup.get(name):
            parts.append(f"<details><summary>{esc(name)}</summary>" + _pre(lookup[name]) + "</details>")
    parts.append("<details><summary>candidates</summary>" + _pre(it.get("candidates") or {}) + "</details>")
    if lk:
        parts.append("<div><label><input type=\"checkbox\" data-uselookup=\"1\"> use lookup record</label></div>")
    parts.append("<div>" + "".join(inputs) + "</div>")
    parts.append("<label><input type=\"checkbox\" data-accept=\"1\"> accept (clear review)</label>")
    parts.append("</div>")
    return "\n".join(parts)


def render_page(items: list[dict[str, Any]]) -> str:
    body = "\n".join(render_item(it) for it in items) or "<p>The review queue is empty.</p>"
    return (
        "<!doctype html>\n<html lang=\"en\"><head><meta charset=\"utf-8\">"
        "<title>BOOK-META review</title><style>" + CSS + "</style></head><body>\n"
        f"<h1>BOOK-META review</h1><p>{len(items)} item(s). Edit values, tick accept, then export.</p>\n"
        + body
        + "\n<h2>Export</h2><button type=\"button\" onclick=\"doExport()\">Export overrides JSON</button> "
        "<span id=\"dl\"></span> <span id=\"warn\"></span>\n<textarea id=\"export\" readonly></textarea>\n"
        "<script>" + JS + "</script></body></html>\n"
    )


def make_handler(page: Path, port: int) -> type[BaseHTTPRequestHandler]:
    """Handler that serves only ``review.html`` and only for a loopback Host header."""
    allowed = {f"127.0.0.1:{port}", f"localhost:{port}"}

    class Handler(BaseHTTPRequestHandler):
        def _send(self, code: int, body: bytes = b"", ctype: str = "text/plain; charset=utf-8") -> None:
            self.send_response(code)
            self.send_header("Content-Type", ctype)
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            if self.command != "HEAD":
                self.wfile.write(body)

        def do_GET(self) -> None:  # noqa: N802
            if self.headers.get("Host", "") not in allowed:
                self._send(403, b"forbidden host")
            elif self.path.split("?", 1)[0] in ("/", "/review.html"):
                self._send(200, page.read_bytes(), "text/html; charset=utf-8")
            else:
                self._send(404, b"not found")

        do_HEAD = do_GET  # noqa: N815

        def log_message(self, *args: Any) -> None:  # keep the console quiet
            return

    return Handler


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--queue", required=True, type=Path)
    ap.add_argument("--out", required=True, type=Path)
    ap.add_argument("--serve", action="store_true", help="serve review.html on the loopback interface")
    ap.add_argument("--port", type=int, default=8765)
    args = ap.parse_args(argv)

    try:
        data = json.loads(args.queue.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        print(f"cannot read queue: {exc}", file=sys.stderr)
        return 2
    items = data.get("items") if isinstance(data, dict) else data
    if not isinstance(items, list):
        print("invalid queue: expected a list or an object with 'items'", file=sys.stderr)
        return 2
    args.out.mkdir(parents=True, exist_ok=True)
    page = args.out / "review.html"
    page.write_text(render_page([i for i in items if isinstance(i, dict)]), encoding="utf-8")
    print(f"wrote {page} ({len(items)} items)")
    if args.serve:
        with ThreadingHTTPServer((LOOPBACK, args.port), make_handler(page, args.port)) as srv:
            print(f"serving http://{LOOPBACK}:{args.port}/review.html (Ctrl-C to stop)", flush=True)
            try:
                srv.serve_forever()
            except KeyboardInterrupt:
                pass
    return 0


if __name__ == "__main__":
    sys.exit(main())
