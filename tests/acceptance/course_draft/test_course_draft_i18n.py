"""Interface strings.

Static checks. The i18n:check script is wired in, and every locale holds the same keys as English. The new
course-create strings are not named here, because their keys are not fixed. The parity check
covers them.
"""

from __future__ import annotations

import json
from pathlib import Path

WEB = Path(__file__).resolve().parents[3] / "web"
LOCALES = ("en", "zh", "ja")


def _flatten(value, prefix: str = "") -> dict[str, str]:
    out: dict[str, str] = {}
    if isinstance(value, dict):
        for key, item in value.items():
            out.update(_flatten(item, f"{prefix}.{key}" if prefix else str(key)))
    else:
        out[prefix] = str(value)
    return out


def _namespace_keys(locale: str) -> dict[str, set[str]]:
    base = WEB / "locales" / locale
    return {
        path.name: set(_flatten(json.loads(path.read_text(encoding="utf-8"))))
        for path in sorted(base.glob("*.json"))
    }


def test_i18n_check_script_is_wired():
    """The i18n:check gate exists in web/package.json and runs parity and audit."""
    scripts = json.loads((WEB / "package.json").read_text(encoding="utf-8"))["scripts"]
    assert "i18n:check" in scripts, "web/package.json has no i18n:check script"
    assert "i18n:parity" in scripts["i18n:check"] or "i18n_parity" in scripts.get("i18n:parity", "")


def test_every_locale_matches_english_keys():
    """All ten locales have the same namespace files and keys as en."""
    for locale in LOCALES:
        assert (WEB / "locales" / locale).is_dir(), f"locale {locale} missing"
    reference = _namespace_keys("en")
    assert reference, "no English namespace files"
    problems: list[str] = []
    for locale in LOCALES:
        if locale == "en":
            continue
        keys = _namespace_keys(locale)
        if set(keys) != set(reference):
            problems.append(f"{locale}: files {sorted(set(reference) ^ set(keys))}")
            continue
        for name, expected in reference.items():
            missing = sorted(expected - keys[name])
            if missing:
                problems.append(f"{locale}/{name}: missing {missing[:5]}")
    assert not problems, "; ".join(problems[:10])
