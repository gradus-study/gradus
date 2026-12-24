"""Insert `<!-- version: 1 -->` as the first body line of every prompt asset that has none.

Usage: python tools/add_versions.py plugin/runtime/prompts
Merged files (top-level *.md with `<!-- prompt: name -->` markers): one line per section, right after its marker.
Standalone files (subdirectories, or top-level files without markers): one line at the top of the file.
JSON assets are versioned in plugin/runtime/prompts/_versions.json instead.
Idempotent: an asset that already starts with a version line is left alone.
"""
import pathlib, sys
sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent))
from prompt_file import parse, build, with_version, VERSION

root = pathlib.Path(sys.argv[1])
for path in sorted(root.rglob("*.md")):
    text = path.read_text(encoding="utf-8")
    header, secs = parse(text)
    if path.parent == root and secs:
        new = build(header, [[n, with_version(b)] for n, b in secs])
    else:
        new = text if VERSION.match(text) else "<!-- version: 1 -->\n" + text
    if new != text:
        path.write_text(new, encoding="utf-8")
        print("versioned", path.relative_to(root))
