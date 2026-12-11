"""Compatibility alias for :mod:`service.domain.booklet` (抽查簿).

The spot-check booklet engine lives in ``booklet``; this module re-exports its
public surface so callers can import it under the ``spotcheck`` name as well.
"""
from .booklet import *  # noqa: F401,F403
from . import booklet

# Explicit re-exports of the main entry points.
from .booklet import (  # noqa: F401
    POLICY,
    OPEN_ACTIONS,
    SUBMIT_ACTIONS,
    REPLAYABLE_ACTIONS,
    pick,
    count_value,
    normalize_forbidden,
    normalize_open_params,
    arrangement_metrics,
    solve_arrangement,
    draw_word,
    setup,
    open_book,
    read_book,
    read_signature,
    submit_verdict,
    progress,
    draw,
    list_books,
    plan_action,
    open_action,
    read_action,
    book_view,
)
