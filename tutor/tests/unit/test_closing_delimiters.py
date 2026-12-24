"""What is added after a reply must not land in a code block or formula the reply stops in."""
from __future__ import annotations

import pytest

from tm.services.presentation import closing_delimiters


@pytest.mark.parametrize("text, closer", [
    ("判别式是 $$b^2-4ac", "$$"),
    ("判别式是\n\n$$\nb^2-4ac", "\n$$"),
    ("判别式是\n\n$$\nb^2\n\n-4ac", "\n$$"),
    ("$$b^2-4ac", "\n$$"),
    ("判别式是 \\[b^2-4ac", "\\]"),
    ("\\[\nb^2-4ac\n", "\\]"),
    ("代码：\n\n```python\nx = 1", "\n```"),
    ("~~~~\n```\nx\n", "\n~~~~"),
    ("1. 代码：\n   ```py\n   x = 1", "\n   ```"),
    ("- ```py\n  x = 1", "\n  ```"),
    ("> ```\n> x", "\n> ```"),
    ("```\nx\n```\n\n```\ny", "\n```"),
    # nothing is open
    ("", ""),
    ("正文。", ""),
    ("$$x^2$$", ""),
    ("$$\nx\n$$", ""),
    ("$$x = 1\\\\\ny = 2$$", ""),
    ("$$x$$ 和 $$y$$", ""),
    ("\\[x\\]", ""),
    ("```\n$$\n```", ""),
    ("```\n\n$$ \\[\n```", ""),
    ("价格是 $5", ""),
    ("行内代码 `$$` 不算", ""),
    # an opener left behind in an earlier paragraph holds nothing back, and closing it would
    ("前面 $$x\n\n后面。", ""),
    ("前面 \\[x\n\n后面。", ""),
    # a list item that ended took its block with it
    ("1. 代码：\n   ```py\n   x\n\n后面。", ""),
])
def test_what_closes_the_reply(text, closer):
    assert closing_delimiters(text) == closer
    assert closing_delimiters(text + closer) == ""
