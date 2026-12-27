"""A study turn with a single web page as its only evidence does not teach from it."""

from types import SimpleNamespace

import pytest

from tm.services.contract import ContractBuilder
from tm.services.writer_budget import evidence, single_web_source_rows

URL = "https://example.org/article"


def _item(identity="web", url=URL):
    return SimpleNamespace(source_identity=identity, material_role="none", url=url)


def _source(index, kind="web", url=URL):
    return f"[来源: {kind}|{url}; 定义; 0.5; c{index}] 第 {index} 条定义正文。"


@pytest.mark.parametrize("count", [1, 2])
def test_rows_of_one_page_are_counted(count):
    sources = [_source(i) for i in range(count)]
    assert single_web_source_rows(sources, [_item()] * count, sources) == count


@pytest.mark.parametrize("other,item", [
    (_source(2, url=URL + "/other"), _item(url=URL + "/other")),      # another page of the same site
    (_source(2, url="https://other.org/a"), _item(url="https://other.org/a")),
    ("[来源: 教材; 定义; 0.5; c2] 教材的定义正文。", _item("course_material")),   # a book with the same URL
    ("[来源: 教材; 定义; 0.5; c2] 教材树的定义正文。", _item("public_reference", url="")),
])
def test_another_page_or_a_book_keeps_the_evidence(other, item):
    sources = [_source(1), other]
    assert single_web_source_rows(sources, [_item(), item], sources) == 0


def test_only_sources_that_fit_the_budget_count():
    sources = [_source(1), _source(2, url=URL + "/other")]
    items = [_item(), _item(url=URL + "/other")]
    retained = []
    for limit in range(1, 1000):
        evidence(sources, items, limit, retained_sources=retained)
        if len(retained) == 2 and retained[0].strip() and not retained[1].strip():
            break
    else:
        pytest.fail("No budget retains only the first source")
    assert single_web_source_rows(sources, items, retained) == 1


@pytest.mark.parametrize("metadata", [{}, None, {"deeptutor": None},
                                      {"workspace_mode": "mastery_path"}])
def test_workspace_mode_is_read_from_deeptutor_metadata_only(metadata):
    contract = {"workspace_mode": "mastery_path"}
    ContractBuilder.attach_request_fields(contract, metadata)
    assert contract["workspace_mode"] is None
