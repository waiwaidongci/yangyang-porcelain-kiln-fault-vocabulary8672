"""Compatibility alias for :mod:`service.domain.booklet` (抽查簿 / check book)."""
from .booklet import *  # noqa: F401,F403
from .booklet import (  # noqa: F401
    solve_arrangement,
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
    open_action,
    read_action,
    book_view,
)
