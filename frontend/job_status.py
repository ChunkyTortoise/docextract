"""Job states after which no further work happens.

The frontend image holds only frontend/, so this repeats app.schemas.events.TERMINAL_STATUSES.
A test keeps the two equal.
"""

TERMINAL_STATUSES = frozenset({"completed", "needs_review", "failed", "cancelled"})
