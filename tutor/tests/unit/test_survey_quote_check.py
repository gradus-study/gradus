"""Unit tests for scripts/survey/quote_check.py."""
import json
import subprocess
import sys
from pathlib import Path

SCRIPT = Path(__file__).resolve().parents[2] / "scripts" / "survey" / "quote_check.py"


def _write(tmp_path, name, payload):
    path = tmp_path / name
    path.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")
    return path


def _run(*args):
    return subprocess.run(
        [sys.executable, str(SCRIPT), *map(str, args)],
        capture_output=True,
        text=True,
        encoding="utf-8",
        check=False,
    )


def test_unrelated_text_passes(tmp_path):
    site = _write(tmp_path, "site.json", {"blocks": [["b1", "alpha beta gamma delta"]]})
    anatomy = _write(tmp_path, "anatomy.json", {"summary": "完全不相关的说明"})

    result = _run(site, anatomy)

    assert result.returncode == 0, result.stderr
    assert "ok (<=8)" in result.stdout


def test_nine_token_run_fails(tmp_path):
    shared = "one two three four five six seven eight nine"
    site = _write(tmp_path, "site.json", {"blocks": [["b1", shared + " extra"]]})
    anatomy = _write(tmp_path, "anatomy.json", {"summary": "prefix " + shared})

    result = _run(site, anatomy)

    assert result.returncode == 1, result.stdout
    assert "FAIL:" in result.stdout
    assert "9" in result.stdout


def test_nine_word_run_with_number_inside_fails(tmp_path):
    shared = "one two 3 three four five six seven eight nine"
    site = _write(tmp_path, "site.json", {"blocks": [["b1", shared + " extra"]]})
    anatomy = _write(tmp_path, "anatomy.json", {"summary": "prefix " + shared})

    result = _run(site, anatomy)

    assert result.returncode == 1, result.stdout
    assert "FAIL:" in result.stdout
    assert "9" in result.stdout


def test_eight_token_run_passes(tmp_path):
    shared = "one two three four five six seven eight"
    site = _write(tmp_path, "site.json", {"blocks": [["b1", shared + " extra"]]})
    anatomy = _write(tmp_path, "anatomy.json", {"summary": "prefix " + shared})

    result = _run(site, anatomy)

    assert result.returncode == 0, result.stdout
    assert "ok (<=8)" in result.stdout


def test_eleven_word_sentence_with_single_letters_fails(tmp_path):
    shared = "we add a number then check the result against the limit"
    site = _write(tmp_path, "site.json", {"blocks": [["b1", shared + " too"]]})
    anatomy = _write(tmp_path, "anatomy.json", {"summary": "prefix " + shared})

    result = _run(site, anatomy)

    assert result.returncode == 1, result.stdout
    assert "FAIL:" in result.stdout
    assert "11" in result.stdout


def test_nine_character_chinese_run_fails(tmp_path):
    shared = "甲乙丙丁戊己庚辛壬"
    site = _write(tmp_path, "site.json", {"blocks": [["b1", "前文 " + shared + " 后文"]]})
    anatomy = _write(tmp_path, "anatomy.json", {"summary": "转述 " + shared})

    result = _run(site, anatomy)

    assert result.returncode == 1, result.stdout
    assert "FAIL:" in result.stdout
    assert "9" in result.stdout


def test_nine_character_chinese_run_with_digit_inside_fails(tmp_path):
    shared = "甲乙3丙丁戊己庚辛壬"
    site = _write(tmp_path, "site.json", {"blocks": [["b1", "前文 " + shared + " 后文"]]})
    anatomy = _write(tmp_path, "anatomy.json", {"summary": "转述 " + shared})

    result = _run(site, anatomy)

    assert result.returncode == 1, result.stdout
    assert "FAIL:" in result.stdout
    assert "9" in result.stdout


def test_chinese_run_joins_across_adjacent_blocks(tmp_path):
    left = "甲乙丙丁戊己庚"
    right = "辛壬癸子丑寅卯"
    site = _write(tmp_path, "site.json", {"blocks": [["b1", left], ["b2", right]]})
    anatomy = _write(tmp_path, "anatomy.json", {"summary": left + right})

    result = _run(site, anatomy)

    assert result.returncode == 1, result.stdout
    assert "FAIL:" in result.stdout
    assert "14" in result.stdout


def test_english_run_joins_across_adjacent_blocks(tmp_path):
    left = "one two three four"
    right = "five six seven eight nine"
    site = _write(tmp_path, "site.json", {"blocks": [["b1", left], ["b2", right]]})
    anatomy = _write(tmp_path, "anatomy.json", {"summary": left + " " + right})

    result = _run(site, anatomy)

    assert result.returncode == 1, result.stdout
    assert "FAIL:" in result.stdout
    assert "9" in result.stdout


def test_pure_numbers_stay_exempt(tmp_path):
    numbers = "3.14159 26535 89793 23846 26433 83279"
    site = _write(tmp_path, "site.json", {"blocks": [["b1", "数值 " + numbers]]})
    anatomy = _write(tmp_path, "anatomy.json", {"summary": numbers})

    result = _run(site, anatomy)

    assert result.returncode == 0, result.stdout
    assert "ok (<=8)" in result.stdout


def test_numbers_variables_and_formulas_are_exempt(tmp_path):
    numbers = "3.14159 26535 89793 23846 26433 83279 50288 41971 69399 37510"
    formula = r"$E = mc^2 + \frac{x_1 + y_2}{z_3}$"
    text = "值为 " + numbers + "，公式 " + formula
    site = _write(tmp_path, "site.json", {"blocks": [["b1", text]]})
    anatomy = _write(tmp_path, "anatomy.json", {"summary": text})

    result = _run(site, anatomy)

    assert result.returncode == 0, result.stdout
    assert "ok (<=8)" in result.stdout


def test_bad_arguments_exit_two():
    result = _run()

    assert result.returncode == 2
    assert "usage:" in result.stderr


def test_bad_json_and_unreadable_file_exit_two(tmp_path):
    site = _write(tmp_path, "site.json", {"blocks": [["b1", "alpha beta"]]})
    bad = tmp_path / "bad.json"
    bad.write_text("{not json", encoding="utf-8")

    for path in (bad, tmp_path / "missing.json"):
        result = _run(site, path)

        assert result.returncode == 2, result.stdout
        assert "cannot read" in result.stderr


def test_invalid_utf8_exits_two_with_one_line(tmp_path):
    site = _write(tmp_path, "site.json", {"blocks": [["b1", "alpha beta"]]})
    bad = tmp_path / "bad.json"
    bad.write_bytes(b"\xff\xfe\x00")

    result = _run(site, bad)

    assert result.returncode == 2, result.stdout
    assert "cannot read" in result.stderr
    assert len(result.stderr.strip().splitlines()) == 1


def test_nine_word_quote_in_reasons_is_checked(tmp_path):
    shared = "one two three four five six seven eight nine"
    site = _write(tmp_path, "site.json", {"blocks": [["b1", shared + " extra"]]})
    anatomy = _write(tmp_path, "anatomy.json",
                     {"examples": [{"reasons": shared}]})

    result = _run(site, anatomy)

    assert result.returncode == 1, result.stdout
    assert "examples[0].reasons" in result.stdout
    assert "9" in result.stdout


def test_enum_value_in_type_is_ignored(tmp_path):
    shared = "return to the motivating problem"
    site = _write(tmp_path, "site.json",
                  {"blocks": [["b1", "we " + shared + " before the next section"]]})
    anatomy = _write(tmp_path, "anatomy.json", {"closure": {"type": shared}})

    result = _run(site, anatomy)

    assert result.returncode == 0, result.stdout
    assert ".type" not in result.stdout


def test_free_text_in_type_is_checked(tmp_path):
    shared = "one two three four five six seven eight nine"
    site = _write(tmp_path, "site.json", {"blocks": [["b1", shared + " extra"]]})
    anatomy = _write(tmp_path, "anatomy.json", {"entry": {"type": shared}})

    result = _run(site, anatomy)

    assert result.returncode == 1, result.stdout
    assert "entry.type" in result.stdout
    assert "9" in result.stdout
