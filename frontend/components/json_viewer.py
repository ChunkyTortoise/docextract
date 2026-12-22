"""Extracted fields with their confidence scores."""

import streamlit as st

from frontend.components.document_view import field_list_html, label


def display_extraction(
    data: dict,
    confidences: dict | None = None,
    title: str = "Extracted Data",
) -> None:
    """Display extracted data beside any confidence scores that were supplied.

    Args:
        data: Extracted field data dict
        confidences: Optional dict of field_name -> confidence score (0-1)
        title: Section title
    """
    st.subheader(title)

    if not data:
        st.warning("No data extracted")
        return

    # Keys starting with an underscore are internal.
    fields = {k: v for k, v in data.items() if not k.startswith("_") and v is not None}
    scalars = {k: v for k, v in fields.items() if not isinstance(v, list | dict)}

    if scalars:
        # field_list_html escapes values: they come from untrusted documents.
        st.html(field_list_html(scalars, confidences or {}))

    for key, value in fields.items():
        if isinstance(value, list):
            with st.expander(f"{label(key)} ({len(value)} items)"):
                for item in value:
                    if isinstance(item, dict):
                        st.json(item)
                    else:
                        st.text(str(item))
        elif isinstance(value, dict):
            with st.expander(label(key)):
                st.json(value)
