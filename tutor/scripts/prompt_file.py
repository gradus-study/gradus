"""Parse / rebuild merged prompt files exactly like PromptRegistry._read_sections."""
import re
MARK = re.compile(r"^<!-- prompt: (.+?) -->\r?\n?$")

def parse(text):
    lines = text.splitlines(keepends=True)
    marks, off = [], 0
    for line in lines:
        m = MARK.match(line)
        if m:
            marks.append((off, off + len(line), m.group(1)))
        off += len(line)
    header = text[:marks[0][0]] if marks else text
    secs = []
    for i, (_s, b, name) in enumerate(marks):
        end = marks[i + 1][0] if i + 1 < len(marks) else len(text)
        body = text[b:end]
        if i + 1 < len(marks):
            if body.endswith("\n\n"):
                body = body[:-2]
        elif body.endswith("\n"):
            body = body[:-1]
        secs.append([name, body])
    return header, secs

def build(header, secs):
    out = header
    for i, (name, body) in enumerate(secs):
        out += f"<!-- prompt: {name} -->\n" + body + ("\n\n" if i + 1 < len(secs) else "\n")
    return out

VERSION = re.compile(r"^<!-- version: (\d+) -->\n")

def with_version(body, v=1):
    return body if VERSION.match(body) else f"<!-- version: {v} -->\n" + body

def strip_model(body):
    """Proposed PromptRegistry stripping: drop the version line and maintainer comments (<!-- followed by
    whitespace). A comment that fills whole lines removes those lines; an inline one removes itself and the
    blanks before it. <!--step:n--> (no whitespace) is model-visible and stays."""
    body = VERSION.sub("", body, count=1)
    body = re.sub(r"(?m)^[ \t]*<!--\s.*?-->[ \t]*(?:\n|\Z)", "", body, flags=re.S)
    body = re.sub(r"[ \t]*<!--\s.*?-->", "", body, flags=re.S)
    return body
