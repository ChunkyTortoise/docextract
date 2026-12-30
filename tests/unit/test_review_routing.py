"""The replay of the review rules on the saved held-out run. No key, no model call.

The saved documents are development data. These limits catch a rule change that lets through
a wrong document that is caught today. They say nothing about new documents.
"""

from scripts.review_routing import ALL, AS_RUN, EVERY, held_out, table


def test_silent_errors_on_the_saved_run_do_not_rise():
    documents = held_out()
    assert len(documents) == 30
    rows = table(documents)
    assert rows[AS_RUN]["silent"] == 5
    assert rows[ALL]["silent"] <= 1
    assert rows[EVERY]["silent"] == 0
