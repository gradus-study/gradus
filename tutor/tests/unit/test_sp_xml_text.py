"""Text placed in prompt XML can neither open nor close a tag."""

import xml.etree.ElementTree as ET

import pytest

from tm.services.sp_messages import XmlText


def test_xml_data_cannot_open_or_close_a_tag():
    assert XmlText.element("student_question", "a</student_question><x> & b<c") == \
        "<student_question>a&lt;/student_question&gt;&lt;x&gt; &amp; b&lt;c</student_question>"
    assert XmlText.element("notation", "  ") == '<notation status="empty"/>'


@pytest.mark.parametrize("text,escaped", [("a < b", "a &lt; b"), ("x<3", "x&lt;3"), ("x>3", "x&gt;3"),
                                          ("A & B", "A &amp; B"), ("&lt;", "&amp;lt;"),
                                          ('say "hi"', 'say "hi"')])
def test_xml_text_escapes_every_markup_character(text, escaped):
    """A bare ``<`` (``a < b``, ``x<3``), ``>`` or ``&`` in data never leaves the message invalid XML."""
    assert XmlText.text(text) == escaped
    element = XmlText.element("student_question", text, (("note", text),))
    parsed = ET.fromstring(element)
    assert (parsed.text, parsed.get("note")) == (text, text)


def test_xml_attr_escapes_quotes_ampersands_and_angle_brackets():
    value = 'he said "a < b & c > d"'
    assert XmlText.attr(value) == "he said &quot;a &lt; b &amp; c > d&quot;"
    assert XmlText.attr("two\nlines") == "two lines"
    tag = "<turn_flags" + XmlText.attrs((("evidence_gap", value), ("mode", None))) + "/>"
    assert ET.fromstring(tag).attrib == {"evidence_gap": value}
