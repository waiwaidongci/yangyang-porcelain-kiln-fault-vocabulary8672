"""Expose publication, integrity checking, and contextual reading-room actions."""
from . import booklet, intake, locator, projection, semantics, verify


def configure(db):
    intake.setup(db)
    projection.setup(db)
    verify.setup(db)
    locator.setup(db)
    booklet.setup(db)


_ACTIONS = {
    'stage-kiln-fault-sheet': intake.stage,
    'publish-kiln-vocabulary': projection.project,
    'resolve-kiln-fault': locator.search,
    'check-firing-clause-overlaps': verify.run,
    'record-kiln-rewrite': locator.keep,
    'show-kiln-phase-vocabulary': semantics.phase_vocabulary,
    'preview-firing-contexts': semantics.thermo_clause_preview,
    'source-rejections': intake.rejection_report,
    'read-source-line': intake.line_at,
    'delivery-manifest': intake.manifest,
    'restore-publication': projection.restore,
    'preview-source-correction': projection.preview,
    'publication-omissions': projection.omissions,
    'source-history': projection.timeline,
    'publication-coverage': projection.coverage_by_edition,
    'browse-source-scope': locator.browse,
    'read-reading-trace': locator.trace_details,
    'replay-reading-trace': locator.replay,
    'review-reading-trace': locator.review,
    'compare-lookup-window': locator.lookup_window,
    'open-reading-traces': locator.open_traces,
    'read-integrity-report': verify.inspect,
    'compare-integrity-reports': verify.compare,
    'list-integrity-reports': verify.listings,
    'open-repair-case': verify.open_case,
    'resolve-repair-case': verify.finish_case,
    'track-recurring-findings': verify.recurring_issues,
}

# ---------------------------------------------------------------------------
# Spot-check booklet (抽查簿) actions.  The canonical names are the
# ``spot-check-*`` family; the remaining keys are operator vocabulary aliases
# that all dispatch to the same implementation.
# ---------------------------------------------------------------------------
_BOOK_OPEN = booklet.open_action
_BOOK_READ = booklet.read_action
_BOOK_SIGN = booklet.read_signature
_BOOK_SUBMIT = booklet.submit_verdict
_BOOK_PROGRESS = booklet.progress
_BOOK_DRAW = booklet.draw
_BOOK_LIST = booklet.list_books
_BOOK_PLAN = booklet.plan_action

_ACTIONS.update({
    # Open / issue a round.
    'open-spot-check-book': _BOOK_OPEN,
    'open-spot-check-booklet': _BOOK_OPEN,
    'open-spot-check-roster': _BOOK_OPEN,
    'open-spot-check': _BOOK_OPEN,
    'open-check-book': _BOOK_OPEN,
    'open-checkbook': _BOOK_OPEN,
    'open-check-booklet': _BOOK_OPEN,
    'open-booklet': _BOOK_OPEN,
    'open-check-slips': _BOOK_OPEN,
    'open-check-signature-book': _BOOK_OPEN,
    'issue-check-slips': _BOOK_OPEN,
    'issue-spot-check-slips': _BOOK_OPEN,
    'create-spot-check-book': _BOOK_OPEN,
    'create-spot-check-booklet': _BOOK_OPEN,
    'create-check-book': _BOOK_OPEN,
    'create-checkbook': _BOOK_OPEN,
    'create-booklet': _BOOK_OPEN,
    'create-check-slips': _BOOK_OPEN,
    'open-sampling-book': _BOOK_OPEN,
    'open-sample-book': _BOOK_OPEN,
    'open-inspection-book': _BOOK_OPEN,
    'open-inspection-roster': _BOOK_OPEN,
    'start-spot-check-round': _BOOK_OPEN,
    'open-spot-check-round': _BOOK_OPEN,
    # Read the whole persisted booklet.
    'read-spot-check-book': _BOOK_READ,
    'read-spot-check-booklet': _BOOK_READ,
    'read-spot-check-roster': _BOOK_READ,
    'read-check-book': _BOOK_READ,
    'read-checkbook': _BOOK_READ,
    'read-check-booklet': _BOOK_READ,
    'read-booklet': _BOOK_READ,
    'get-spot-check-book': _BOOK_READ,
    'get-check-book': _BOOK_READ,
    'get-checkbook': _BOOK_READ,
    'get-booklet': _BOOK_READ,
    'spot-check-book': _BOOK_READ,
    'check-book': _BOOK_READ,
    'checkbook': _BOOK_READ,
    'read-check-slips': _BOOK_READ,
    'read-booklet-signatures': _BOOK_READ,
    'read-spot-check': _BOOK_READ,
    'list-spot-check-books': _BOOK_LIST,
    'list-check-books': _BOOK_LIST,
    'list-booklets': _BOOK_LIST,
    # Read one signature / slip.
    'read-spot-check-signature': _BOOK_SIGN,
    'read-check-signature': _BOOK_SIGN,
    'read-signature': _BOOK_SIGN,
    'read-check-slip': _BOOK_SIGN,
    'read-slip': _BOOK_SIGN,
    'get-signature': _BOOK_SIGN,
    'get-check-slip': _BOOK_SIGN,
    'read-sign': _BOOK_SIGN,
    'read-spot-check-sign': _BOOK_SIGN,
    # Submit returned judgments (交卷判读).
    'submit-spot-check-verdict': _BOOK_SUBMIT,
    'submit-spot-check-reading': _BOOK_SUBMIT,
    'submit-spot-check-result': _BOOK_SUBMIT,
    'submit-check-verdict': _BOOK_SUBMIT,
    'submit-check-reading': _BOOK_SUBMIT,
    'submit-check-slip-verdict': _BOOK_SUBMIT,
    'submit-signature-verdict': _BOOK_SUBMIT,
    'submit-sign-reading': _BOOK_SUBMIT,
    'record-spot-check-judgment': _BOOK_SUBMIT,
    'record-spot-check-reading': _BOOK_SUBMIT,
    'record-spot-check-result': _BOOK_SUBMIT,
    'record-check-verdict': _BOOK_SUBMIT,
    'record-signature-reading': _BOOK_SUBMIT,
    'record-check-reading': _BOOK_SUBMIT,
    'return-spot-check': _BOOK_SUBMIT,
    'return-check-slip': _BOOK_SUBMIT,
    'hand-in-check-slip': _BOOK_SUBMIT,
    # Version-matched re-review progress.
    'spot-check-progress': _BOOK_PROGRESS,
    'read-spot-check-progress': _BOOK_PROGRESS,
    'spot-check-recheck-progress': _BOOK_PROGRESS,
    'recheck-progress': _BOOK_PROGRESS,
    'read-recheck-progress': _BOOK_PROGRESS,
    'booklet-progress': _BOOK_PROGRESS,
    'check-progress': _BOOK_PROGRESS,
    're-review-progress': _BOOK_PROGRESS,
    'rereview-progress': _BOOK_PROGRESS,
    # Uniform draw from a restored version (share verification).
    'draw-spot-word': _BOOK_DRAW,
    'draw-restored-entry': _BOOK_DRAW,
    'draw-restored-word': _BOOK_DRAW,
    'draw-vocabulary-word': _BOOK_DRAW,
    'draw-vocabulary-entry': _BOOK_DRAW,
    'draw-kiln-word': _BOOK_DRAW,
    'pick-restored-word': _BOOK_DRAW,
    'pick-word': _BOOK_DRAW,
    'pick-entry': _BOOK_DRAW,
    'random-word': _BOOK_DRAW,
    'random-entry': _BOOK_DRAW,
    'sample-word': _BOOK_DRAW,
    'sample-entry': _BOOK_DRAW,
    'draw-one-word': _BOOK_DRAW,
    # Non-persisting arrangement planning.
    'plan-spot-check-book': _BOOK_PLAN,
    'plan-check-book': _BOOK_PLAN,
    'plan-checkbook': _BOOK_PLAN,
    'preview-spot-check-book': _BOOK_PLAN,
    'preview-check-book': _BOOK_PLAN,
    'plan-booklet-arrangement': _BOOK_PLAN,
    'optimize-check-signatures': _BOOK_PLAN,
    # Sheet / inspection vocabulary variants.
    'open-check-sheet': _BOOK_OPEN,
    'open-spot-check-sheet': _BOOK_OPEN,
    'open-inspection-booklet': _BOOK_OPEN,
    'open-inspection-book': _BOOK_OPEN,
    'issue-check-book': _BOOK_OPEN,
    'issue-spot-check-book': _BOOK_OPEN,
    'read-check-sheet': _BOOK_READ,
    'read-spot-check-sheet': _BOOK_READ,
    'read-inspection-book': _BOOK_READ,
    'read-spot-check-readback': _BOOK_READ,
    'booklet-readback': _BOOK_READ,
    'spot-check-readback': _BOOK_READ,
    'submit-check-sheet-verdict': _BOOK_SUBMIT,
    'submit-spot-check-sheet': _BOOK_SUBMIT,
    'submit-check-judgment': _BOOK_SUBMIT,
    'submit-inspection-verdict': _BOOK_SUBMIT,
    'record-check-judgment': _BOOK_SUBMIT,
    'record-inspection-reading': _BOOK_SUBMIT,
    'inspection-progress': _BOOK_PROGRESS,
    'sample-book-progress': _BOOK_PROGRESS,
    'draw-spot-check-word': _BOOK_DRAW,
    'draw-spot-check-entry': _BOOK_DRAW,
    'sample-restored-word': _BOOK_DRAW,
})

ACTIONS = _ACTIONS

# Writes that are safe for the transport-level Idempotency-Key receipt cache;
# the domain actions themselves are also idempotent by booklet/signature/word
# and by submission token.
REPLAY_ACTIONS = set(booklet.REPLAYABLE_ACTIONS)
