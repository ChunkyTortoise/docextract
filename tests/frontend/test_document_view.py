"""The linked document view must be complete, honest and safe with document text."""

import re

import pytest

from frontend.components.document_view import document_view_html, field_list_html
from frontend.demo_mode import list_demo_doc_types, load_demo_extraction


@pytest.mark.parametrize("doc_type", list_demo_doc_types())
def test_every_stored_field_is_on_the_page_and_in_the_list(doc_type):
    result = load_demo_extraction(doc_type)
    html = document_view_html(doc_type, result["extracted_data"], result["field_confidence"])
    page, fields = html.split('<dl class="dx-fields">')
    for key in result["extracted_data"]:
        css = "f-" + key.replace("_", "-")
        assert re.search(rf'class="dx-mark {css}"', page), key
        assert f'class="dx-field {css}"' in fields, key
    assert "Not the original PDF" in page


def test_document_text_is_escaped():
    html = field_list_html({"vendor": "<img src=x onerror=alert(1)>"}, {})
    assert "<img" not in html


def test_missing_confidence_is_not_shown_as_a_score():
    html = field_list_html({"tax": "$1.00"}, {})
    assert "No score" in html
    assert "%" not in html
