"""Underscore-style compatibility alias for :mod:`service.domain.booklet`."""
from .booklet import *  # noqa: F401,F403
from .booklet import (  # noqa: F401
    solve_arrangement,
    arrange_booklet,
    arrangement_metrics,
    normalize_open_params,
    setup,
    open_book,
    read_book,
    read_signature,
    submit_verdict,
    progress,
    draw,
    list_books,
    plan_action,
)
