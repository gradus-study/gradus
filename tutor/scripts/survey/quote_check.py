"""Check that an anatomy file does not reproduce source prose.

usage: python3 quote_check.py <site.json> <anatomy.json>

Reports, per string field, the longest run of consecutive tokens (English) or
characters (Chinese) shared with the source.  A run longer than 8 fails.

Pure numbers and formula tokens (a digit mixed with letters, as in ``h2o``) are
exempt, as the method allows formulas and numeric values to be copied
verbatim.  Exempt tokens are transparent: they neither count toward a run nor
break it.  An ordinary word, including a single-letter word, is never exempt.
English token runs and Chinese character runs may cross adjacent block
boundaries; Chinese runs stop at punctuation marks.
Fields are skipped by value, not by name: only strings that exactly match one
of the explicit closed-enum values below are ignored.  Free text in a field that
also accepts an enum (for example ``reasons``) is still checked.
Bad arguments or unreadable inputs exit with status 2; a quote-check failure
exits with status 1.
"""
import argparse
import json
import re
import sys

EN = re.compile(r"[a-z0-9]+(?:['’][a-z0-9]+)?", re.I)
CJK = re.compile(r"[\u3400-\u9fff]")
NUMBER = re.compile(r"^\d+(?:[.,]\d+)*$")
FORMULA_TOKEN = re.compile(r"^(?=.*\d)(?=.*[a-z])[a-z0-9]+$", re.I)
MATH_SPAN = re.compile(r"\$\$.*?\$\$|\$[^$\n]*\$|\\\(.*?\\\)|\\\[.*?\\\]", re.S)
LATEX_COMMAND = re.compile(r"\\[a-zA-Z]+")
ENUM_VALUES = {
    'kind': {'concept', 'opener'},
    'type': {
        # entry.type
        'problem', 'phenomenon', "prior concept's limitation", 'example first',
        'definition first', 'historical motive', 'other',
        # notation_terms.type
        'symbol', 'term',
        # student_activity.type
        'inline question', 'exercise', 'try-this', 'check-your-understanding',
        # closure.type
        'summary', 'link forward', 'return to the motivating problem',
        'nothing', 'mixed',
    },
    'label': {'MOT', 'INT', 'DEF', 'UNP', 'PEX', 'NEX', 'WEX', 'FRM',
              'PRF', 'CHK', 'EXE', 'FIG', 'PRE', 'COR', 'REC', 'FWD',
              'SUM', 'APP', 'MAP', 'OBJ'},
    'role': {'typical', 'boundary', 'counterexample', 'application',
             'computation'},
    'timing': {'pre-empted', 'corrected after the fact'},
    'device': {'warning', 'contrast', 'common-mistake note',
               'question to reader', 'other'},
    'introduced': {'motivated', 'stated'},
    'confidence': {'high', 'medium', 'low'},
    'entry_style': {'problem', 'phenomenon', 'application', 'example',
                    'objectives-list', 'none', 'other'},
    'present': {'full', 'partial', 'none'},
    'recurs_later': {'yes', 'no', 'unclear'},
    'why_needed_explained': {'yes', 'partial', 'no'},
    'worked': {'yes', 'no', 'partial'},
    'reasons': {'all', 'some', 'none'},
    'does': {'shows structure', 'compares', 'shows a process', 'gives data',
             'other'},
    'how': {'example', 'counterexample', 'picture', 'remark'},
    'form': {'section list', 'concept list', 'objectives',
             'roadmap paragraph', 'diagram'},
}


def _exempt(token):
    """True for tokens the method permits to stay verbatim."""
    return bool(NUMBER.match(token) or FORMULA_TOKEN.match(token))


def _normalize(text):
    """Remove math spans and commands, then blank exempt number/formula tokens.

    A blanked token becomes whitespace, so the words or characters on either
    side stay in one run: the exempt token neither counts nor breaks.
    """
    text = LATEX_COMMAND.sub(" ", MATH_SPAN.sub(" ", text))
    return EN.sub(lambda match: " " if _exempt(match.group(0)) else match.group(0),
                  text)


def token_runs(text):
    """English token runs; exempt numbers/formulas are transparent."""
    tokens = [match.group(0).lower() for match in EN.finditer(_normalize(text))]
    return [tokens] if tokens else []


def char_runs(text):
    """Chinese runs in the supplied text, split at every punctuation mark.

    Whitespace is transparent so a line break inside an extracted paragraph does
    not hide a copy, while punctuation always ends the run.  Adjacent blocks are
    concatenated before this function is called, so a run may span their boundary.
    """
    text = _normalize(text)
    runs = []
    current = []
    for char in text:
        if CJK.match(char):
            current.append(char)
        elif char.isspace():
            continue
        elif char.isdigit():
            continue
        elif current:
            runs.append(current)
            current = []
    if current:
        runs.append(current)
    return runs


def longest(a, b, cap=60):
    if not a or not b:
        return 0
    best = 0
    hi = min(len(a), len(b), cap)
    for n in range(1, hi + 1):
        grams = {tuple(a[i:i + n]) for i in range(len(a) - n + 1)}
        if any(tuple(b[j:j + n]) in grams for j in range(len(b) - n + 1)):
            best = n
        else:
            break
    return best


def longest_runs(left, right, cap=60):
    return max((longest(a, b, cap) for a in left for b in right), default=0)


def walk(o, path='', key=None):
    if isinstance(o, dict):
        for k, v in o.items():
            yield from walk(v, path + '.' + k, k)
    elif isinstance(o, list):
        for i, v in enumerate(o):
            yield from walk(v, path + '[%d]' % i, key)
    elif isinstance(o, str):
        if key in ENUM_VALUES and o in ENUM_VALUES[key]:
            return
        yield path, o


def _load(path, parser):
    try:
        with open(path, encoding='utf-8') as handle:
            return json.load(handle)
    except (OSError, UnicodeDecodeError, json.JSONDecodeError) as exc:
        parser.exit(2, 'cannot read %s: %s\n' % (path, exc))


def main(argv=None):
    parser = argparse.ArgumentParser(
        description='Report the longest prose run shared by a site and an anatomy file.')
    parser.add_argument('site', help='site JSON with a "blocks" array of [id, text] pairs')
    parser.add_argument('anatomy', help='anatomy JSON to scan')
    args = parser.parse_args(argv)

    site = _load(args.site, parser)
    anatomy = _load(args.anatomy, parser)
    if not isinstance(site, dict) or not isinstance(site.get('blocks'), list):
        parser.error('site JSON must contain a "blocks" array')
    if any(not isinstance(block, (list, tuple)) or len(block) != 2
           or not isinstance(block[1], str) for block in site['blocks']):
        parser.error('each "blocks" entry must be an [id, text] pair')
    # A quote can run from the end of one block into the start of the next.  The
    # space keeps the last and first words distinct while letting the run continue.
    source_tokens = token_runs(' '.join(block[1] for block in site['blocks']))
    source_chars = char_runs(''.join(block[1] for block in site['blocks']))
    worst = (0, '')
    bad = []
    for path, text in walk(anatomy):
        width = max(longest_runs(source_tokens, token_runs(text)),
                    longest_runs(source_chars, char_runs(text)))
        if width >= 6:
            print('%2d  %s' % (width, path))
        if width > worst[0]:
            worst = (width, path)
        if width > 8:
            bad.append((path, width))
    print('longest shared run: %d (%s)' % worst)
    if bad:
        print('FAIL:', bad)
        return 1
    print('ok (<=8)')
    return 0


if __name__ == '__main__':
    sys.exit(main())
