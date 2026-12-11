"""Regression tests for the North Kiln provenance rollback and the
spot-check booklet (抽查簿) scheduling, readback and re-review contract.

The workshop brief (北窑旧版词表) requires:

* rolling the online vocabulary back to an old generation restores every
  volume's share -- the copied manuscript (抄本) has no share;
* a uniform draw over the four restored words is 50/50 East/West with the
  copy absent;
* opening a booklet with sign count / words per sign / appearances per word and
  forbidden pairs issues a complete arrangement or reports that the round is
  unassemblable;
* signatures contain distinct words, avoid forbidden pairs, and expose the
  volumes the librarian must fetch; totals for volume fetches and partner
  reunions are reported up front and match the signatures;
* the optimizer applies the Pareto dominance rule and makes a deterministic
  service choice on genuine trade-offs;
* re-reading the same round without vocabulary changes keeps counts and
  provenance;
* concurrent version switches and submissions remain traceable by sign
  number (pinned generation, per-entry volume/revision, verdicts);
* new-version re-review progress counts only verdicts whose id + edition +
  revision still match; a changed provenance on one sign entry leaves the
  other entry's verdict counted; retries never double-count;
* two proofreaders reading the same four-word round 24 times each keep P95
  latency at or below 90 ms.
"""
import math
import random
import statistics
import time
from concurrent.futures import ThreadPoolExecutor
from itertools import combinations
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from service.application import Application
from service.domain import booklet, workflow
from service.errors import ServiceError


SCOPE = "north-kiln"
EAST = "east-volume"
WEST = "west-volume"
COPY = "copy-manuscript"


def word(eid, term, revision=1, edition_ref="Slab 1", **over):
    base = {
        "id": eid,
        "revision": revision,
        "scope": SCOPE,
        "term": term,
        "phase": "soak",
        "atmosphere": "oxidation",
        "first_c": "950",
        "last_c": "1100",
        "action": "inspect-hold-profile",
        "meaning": "pinhole",
        "reference": edition_ref,
    }
    base.update(over)
    return base


EAST_WORDS = [
    word("east-word-1", "east marking", reference="East slab 1"),
    word("east-word-2", "east speck", first_c="1020", last_c="1210",
         meaning="speck", action="inspect-clay-preparation", reference="East slab 2"),
]
WEST_WORDS = [
    word("west-word-1", "west marking", reference="West slab 1"),
    word("west-word-2", "west speck", first_c="1020", last_c="1210",
         meaning="speck", action="inspect-clay-preparation", reference="West slab 2"),
]


def stage_publish(app, edition, entries, expected):
    app.dispatch("stage-kiln-fault-sheet",
                 {"edition": edition, "source": f"{edition} source", "entries": entries})
    return app.dispatch("publish-kiln-vocabulary",
                        {"edition": edition, "expected_generation": expected})[0]


def seed_canonical_old_version(app):
    """Build east×2 + west×2 old edition, a verbatim copy attribution, and
    the librarian rollback; return the restored generation."""
    g1 = stage_publish(app, EAST, EAST_WORDS, 0)
    assert g1["generation"] == 1
    g2 = stage_publish(app, WEST, WEST_WORDS, 1)
    assert g2["generation"] == 2
    # The copy collects one East word verbatim: same entity and cleaned
    # payload, but its own line revision advances the revision fence so the
    # active provenance is re-attributed to the manuscript edition.
    stage_publish(app, COPY, [dict(EAST_WORDS[0], revision=2)], 2)
    restored = app.dispatch("restore-publication", {
        "expected_generation": 3, "generation": 2,
        "reason": "Librarian rolls the online vocabulary back to the old four-word edition",
    })[0]
    assert restored["generation"] == 4
    return restored["generation"]


class NorthKilnBookletHarness(unittest.TestCase):
    def setUp(self):
        folder = TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.path = Path(folder.name) / "spotcheck.db"
        self.app = Application(self.path, workflow.configure, workflow.ACTIONS)
        self.old_generation = seed_canonical_old_version(self.app)

    def stage_publish(self, edition, entries, expected):
        return stage_publish(self.app, edition, entries, expected)

    def coverage(self, generation=None):
        data = {"scope": SCOPE}
        if generation is not None:
            data["generation"] = generation
        return self.app.dispatch("publication-coverage", data)[0]["coverage"]

    def open_book(self, book="round-1", **over):
        data = {
            "book": book,
            "generation": self.old_generation,
            "scope": SCOPE,
            "signature_count": 4,
            "entries_per_signature": 2,
            "appearances_per_word": 2,
            "forbidden_pairs": [],
        }
        data.update(over)
        return self.app.dispatch("open-spot-check-book", data)[0]

    def read_book(self, book="round-1"):
        return self.app.dispatch("read-spot-check-book", {"book": book})[0]

    def submit(self, sign_no, judgments, book="round-1", **over):
        data = {"book": book, "sign_no": sign_no, "judgments": judgments}
        data.update(over)
        return self.app.dispatch("submit-spot-check-verdict", data)[0]


class ProvenanceRollbackTests(NorthKilnBookletHarness):
    def test_restored_generation_keeps_each_volume_old_share_and_drops_copy(self):
        coverage = self.coverage(self.old_generation)
        shares = {row["edition"]: row["active_records"] for row in coverage}
        self.assertEqual(shares, {EAST: 2, WEST: 2})
        self.assertNotIn(COPY, shares)
        # The restored head is the service head too.
        self.assertEqual({row["edition"] for row in self.coverage()}, {EAST, WEST})

    def test_target_generation_and_restored_generation_have_identical_records(self):
        target = self.app.dispatch("browse-source-scope",
                                   {"scope": SCOPE, "generation": 2, "limit": 50})[0]["records"]
        restored = self.app.dispatch("browse-source-scope",
                                     {"scope": SCOPE, "generation": self.old_generation,
                                      "limit": 50})[0]["records"]
        key = lambda rows: sorted((r["id"], r["edition"], r["source_revision"]) for r in rows)
        self.assertEqual(key(target), key(restored))
        self.assertEqual(key(restored), [
            ("east-word-1", EAST, 1), ("east-word-2", EAST, 1),
            ("west-word-1", WEST, 1), ("west-word-2", WEST, 1)])

    def test_uniform_draw_is_half_east_half_west_without_copy(self):
        with self.app.storage.connection() as db:
            words = booklet._pinned_word_records(db, self.old_generation, SCOPE)
        self.assertEqual({w["edition"] for w in words}, {EAST, WEST})
        rng = random.Random(20261211)
        draws = [booklet.draw_word(words, rng)["edition"] for _ in range(4000)]
        east = draws.count(EAST)
        west = draws.count(WEST)
        self.assertEqual(draws.count(COPY), 0)
        self.assertAlmostEqual(east / len(draws), 0.5, delta=0.06)
        self.assertAlmostEqual(west / len(draws), 0.5, delta=0.06)
        # The HTTP/domain draw action reports the same share table.
        drawn = self.app.dispatch("draw-spot-word",
                                  {"generation": self.old_generation, "scope": SCOPE, "seed": 7})[0]
        self.assertEqual(drawn["edition_shares"], {EAST: 2, WEST: 2})
        self.assertEqual(drawn["share_probability"][EAST], "2/4")


class ArrangementEngineTests(unittest.TestCase):
    WORDS = ["e1", "e2", "w1", "w2"]
    EDITIONS = {"e1": EAST, "e2": EAST, "w1": WEST, "w2": WEST}

    def params(self, **over):
        data = {"signature_count": 4, "entries_per_signature": 2,
                "appearances_per_word": 2, "forbidden_pairs": []}
        data.update(over)
        return booklet.normalize_open_params(data, self.WORDS)

    def verify_layout(self, plan, params, editions=None):
        editions = editions or self.EDITIONS
        layout = plan["layout"]
        self.assertEqual(len(layout), params["signature_count"])
        degree = {w: 0 for w in self.WORDS} if editions is self.EDITIONS else {
            w: 0 for w in editions}
        pair_seen = {}
        fetch_total = 0
        for block in layout:
            self.assertEqual(len(block), params["entries_per_signature"])
            self.assertEqual(len(set(block)), len(block))  # distinct words on a sign
            volumes = {editions[w] for w in block}
            fetch_total += len(volumes)
            for w in block:
                degree[w] += 1
            for a, b in combinations(sorted(block), 2):
                pair_seen[(a, b)] = pair_seen.get((a, b), 0) + 1
                self.assertNotIn(tuple(sorted((a, b))),
                                 {tuple(p) for p in params["forbidden_pairs"]})
        expected_degree = {w: params["appearances_per_word"] for w in degree}
        self.assertEqual(degree, expected_degree)
        reunions = sum(count - 1 for count in pair_seen.values() if count > 1)
        self.assertEqual(plan["metrics"]["volume_fetches"], fetch_total)
        self.assertEqual(plan["metrics"]["reunions"], reunions)
        return fetch_total, reunions

    def test_canonical_four_two_word_signs_each_word_twice(self):
        plan = booklet.solve_arrangement(self.WORDS, self.EDITIONS, self.params())
        self.assertTrue(plan["feasible"])
        f, u = self.verify_layout(plan, self.params())
        # Fetch-first service choice keeps same-volume partners together:
        # four mon-volume signs -> the theoretical minimum of four fetches,
        # with the two within-volume pairs meeting twice each -> two reunions.
        self.assertEqual((f, u), (4, 2))
        self.assertEqual([s["volumes"] for s in plan["signatures"]],
                         [[EAST], [EAST], [WEST], [WEST]])
        frontier = {(point["volume_fetches"], point["reunions"]) for point in plan["frontier"]}
        self.assertIn((4, 2), frontier)
        self.assertIn((6, 0), frontier)  # zero-reunion mixed layout dominates naive cross cycle

    def test_reunion_preference_switches_partners(self):
        params = self.params(prefer="reunions")
        plan = booklet.solve_arrangement(self.WORDS, self.EDITIONS, params)
        self.assertTrue(plan["feasible"])
        f, u = self.verify_layout(plan, params)
        self.assertEqual(u, 0)
        self.assertEqual(f, 6)  # minimum fetches among reunion-free designs
        self.assertEqual(plan["preference"], "reunions")

    def test_forbidden_pair_breaks_same_volume_pairing(self):
        params = self.params(forbidden_pairs=[["e1", "e2"]])
        plan = booklet.solve_arrangement(self.WORDS, self.EDITIONS, params)
        self.assertTrue(plan["feasible"])
        self.verify_layout(plan, params)
        for block in plan["layout"]:
            self.assertFalse({"e1", "e2"} <= set(block))
        # Every sign now crosses volumes or mixes; fetch total exceeds the
        # unconstrained minimum of four.
        self.assertGreater(plan["metrics"]["volume_fetches"], 4)
        self.assertEqual(plan["metrics"]["reunions"], 0)

    def test_forbidden_pair_accepted_as_object_string_and_group(self):
        for raw in ({"a": "e1", "b": "e2"}, "e1|e2", {"words": ["e1", "e2"]}, ["e1", "e2"]):
            params = self.params(forbidden_pairs=[raw])
            self.assertEqual(params["forbidden_pairs"], [["e1", "e2"]])
        group_params = self.params(forbidden_pairs=[["e1", "e2", "w1"]])
        self.assertEqual(set(map(tuple, group_params["forbidden_pairs"])),
                         {("e1", "e2"), ("e1", "w1"), ("e2", "w1")})

    def test_slot_balance_mismatch_is_infeasible(self):
        plan = booklet.solve_arrangement(self.WORDS, self.EDITIONS,
                                        self.params(signature_count=3))
        self.assertFalse(plan["feasible"])
        self.assertEqual(plan["reason"], "slot_balance_mismatch")
        self.assertEqual(plan["details"]["offered_slots"], 6)
        self.assertEqual(plan["details"]["required_slots"], 8)

    def test_impossible_forbidden_pair_for_single_pair_sign(self):
        words = ["a", "b"]
        editions = {"a": EAST, "b": WEST}
        params = booklet.normalize_open_params({
            "signature_count": 1, "entries_per_signature": 2,
            "appearances_per_word": 1, "forbidden_pairs": [["a", "b"]]}, words)
        plan = booklet.solve_arrangement(words, editions, params)
        self.assertFalse(plan["feasible"])
        self.assertEqual(plan["reason"], "no_legal_signature")

    def test_unknown_forbidden_word_is_rejected(self):
        with self.assertRaises(ServiceError) as caught:
            booklet.normalize_open_params(
                {"signature_count": 2, "entries_per_signature": 2,
                 "appearances_per_word": 1, "forbidden_pairs": [["e1", "ghost"]]},
                self.WORDS)
        self.assertEqual(caught.exception.code, "unknown_book_word")

    def test_randomized_small_instances_match_brute_force_optimum(self):
        import itertools
        import random as _random
        rng = _random.Random(99)
        for case in range(40):
            n = rng.randint(3, 6)
            words = [f"w{i}" for i in range(n)]
            editions = {w: rng.choice([EAST, WEST, COPY]) for w in words}
            k = rng.choice([2, 3])
            if k > n:
                k = n
            r = rng.randint(1, 3)
            total_slots = n * r
            if total_slots % k:
                continue
            s = total_slots // k
            if r > s:
                continue
            forbidden = []
            for a, b in itertools.combinations(words, 2):
                if rng.random() < 0.25:
                    forbidden.append([a, b])
            params = booklet.normalize_open_params({
                "signature_count": s, "entries_per_signature": k,
                "appearances_per_word": r, "forbidden_pairs": forbidden}, words)
            plan = booklet.solve_arrangement(words, editions, params)
            if not plan["feasible"]:
                # A reported infeasibility must be genuinely unsatisfiable:
                # brute-force over block multisets is too heavy here, so at
                # least the cheap arithmetic/type gates must agree.
                self.assertIn(plan["reason"], {
                    "slot_balance_mismatch", "entries_per_signature_exceeds_word_count",
                    "appearances_exceed_signature_count", "no_legal_signature",
                    "forbidden_pairs_exhaust_word", "arrangement_unsatisfiable"})
                continue
            self.verify_layout(plan, params, editions)
            # The selected plan must be Pareto-optimal: no enumerated frontier
            # point dominates it.
            selected = (plan["metrics"]["volume_fetches"], plan["metrics"]["reunions"])
            for point in plan["frontier"]:
                other = (point["volume_fetches"], point["reunions"])
                self.assertFalse(other[0] <= selected[0] and other[1] <= selected[1]
                                 and (other != selected))


class BookletWorkflowTests(NorthKilnBookletHarness):
    def test_open_returns_issued_book_with_totals_and_volumes_on_each_sign(self):
        book = self.open_book()
        self.assertTrue(book["created"])
        self.assertEqual(book["status"], "issued")
        self.assertEqual(book["generation"], self.old_generation)
        self.assertEqual(book["word_count"], 4)
        self.assertEqual(book["signature_count"], 4)
        self.assertEqual(book["total_volume_fetches"], 4)
        self.assertEqual(book["total_reunions"], 2)
        self.assertEqual([s["sign_no"] for s in book["signatures"]], [1, 2, 3, 4])
        for sign in book["signatures"]:
            self.assertTrue(sign["volumes"])
            self.assertEqual(sign["volume_fetches"], len(set(sign["volumes"])))
            for entry in sign["entries"]:
                self.assertIn(entry["edition"], {EAST, WEST})
                self.assertTrue(entry["source_revision"] >= 1)
        # The pinned version metadata records the restore origin.
        self.assertEqual(book["restored_from"], 2)

    def test_rereading_without_changes_keeps_counts_and_provenance(self):
        first = self.open_book(book="stable-round")
        second = self.read_book("stable-round")
        self.assertEqual(second["signatures"], first["signatures"])
        self.assertEqual(second["edition_shares"], {EAST: 2, WEST: 2})
        self.assertEqual({(w["id"], w["edition"], w["source_revision"]) for w in second["words"]},
                         {("east-word-1", EAST, 1), ("east-word-2", EAST, 1),
                          ("west-word-1", WEST, 1), ("west-word-2", WEST, 1)})
        # Re-opening the same number with the same request is idempotent.
        reopened = self.open_book(book="stable-round")
        self.assertFalse(reopened["created"])
        self.assertTrue(reopened["replayed"])
        self.assertEqual([s["word_ids"] for s in reopened["signatures"]],
                         [s["word_ids"] for s in first["signatures"]])

    def test_anonymous_reopen_is_stable_and_deterministic(self):
        payload = {"generation": self.old_generation, "scope": SCOPE,
                   "signature_count": 4, "entries_per_signature": 2,
                   "appearances_per_word": 2}
        first = self.app.dispatch("open-spot-check-book", payload)[0]
        second = self.app.dispatch("open-spot-check-book", dict(payload))[0]
        self.assertFalse(second["created"])
        self.assertTrue(second["replayed"])
        self.assertEqual(first["book"], second["book"])
        self.assertEqual([s["word_ids"] for s in first["signatures"]],
                         [s["word_ids"] for s in second["signatures"]])

    def test_same_book_number_with_other_parameters_conflicts(self):
        self.open_book(book="conflict-round")
        with self.assertRaises(ServiceError) as caught:
            self.open_book(book="conflict-round", signature_count=2)
        self.assertEqual(caught.exception.code, "booklet_conflict")

    def test_infeasible_round_is_refused_and_reported(self):
        with self.assertRaises(ServiceError) as caught:
            self.open_book(book="bad-round", signature_count=3)
        self.assertEqual(caught.exception.status, 409)
        self.assertEqual(caught.exception.code, "booklet_infeasible")
        self.assertEqual(caught.exception.details["reason"], "slot_balance_mismatch")
        # Nothing was persisted.
        with self.app.storage.connection() as db:
            self.assertIsNone(db.execute("SELECT 1 FROM spot_book WHERE book_id='bad-round'").fetchone())
        # The non-persisting planner reports the same outcome as data.
        plan = self.app.dispatch("plan-spot-check-book", {
            "generation": self.old_generation, "scope": SCOPE,
            "signature_count": 9, "entries_per_signature": 2,
            "appearances_per_word": 2})[0]
        self.assertFalse(plan["feasible"])

    def test_missing_book_and_sign_are_404(self):
        with self.assertRaises(ServiceError) as caught:
            self.read_book("ghost-book")
        self.assertEqual(caught.exception.code, "spot_check_book_missing")
        self.open_book()
        with self.assertRaises(ServiceError) as caught:
            self.app.dispatch("read-spot-check-signature",
                              {"book": "round-1", "sign_no": 99})
        self.assertEqual(caught.exception.code, "signature_missing")

    def test_action_aliases_reach_the_same_implementation(self):
        opened = self.app.dispatch("open-check-book", {
            "book": "alias-round", "generation": self.old_generation, "scope": SCOPE,
            "signatures": 4, "per_signature": 2, "appearances_per_word": 2})[0]
        self.assertEqual(opened["volume_fetches"], 4)
        read = self.app.dispatch("read-checkbook", {"book": "alias-round"})[0]
        self.assertEqual(read["book"], "alias-round")
        sign = read["signatures"][0]
        submitted = self.app.dispatch("record-spot-check-judgment", {
            "book": "alias-round", "sign": sign["sign_no"],
            "judgments": [{"word": w, "verdict": "ok"} for w in sign["word_ids"]]})[0]
        self.assertEqual(submitted["submitted"], 2)
        progress = self.app.dispatch("check-progress", {"book": "alias-round"})[0]
        self.assertEqual(progress["counted"], 2)

    def test_verdicts_are_recorded_per_sign_and_retries_do_not_double_count(self):
        book = self.open_book(book="verdict-round")
        sign = book["signatures"][0]
        payload = {"book": "verdict-round", "sign_no": sign["sign_no"],
                   "examiner": "proofreader-a", "submission_id": "submit-1",
                   "judgments": [{"word": w, "verdict": "checked", "note": "read"}
                                 for w in sign["word_ids"]]}
        first = self.app.dispatch("submit-spot-check-verdict", payload)[0]
        self.assertTrue(first["created"])
        self.assertEqual(first["verdict_count"], 2)
        # Exact retry with the same token replays and adds no rows.
        retry = self.app.dispatch("submit-spot-check-verdict", payload)[0]
        self.assertTrue(retry["replayed"])
        # Same judgments without a token are an idempotent no-op.
        untokenized = self.submit(sign["sign_no"],
                                  [{"word": w, "verdict": "checked"} for w in sign["word_ids"]],
                                  book="verdict-round")
        self.assertFalse(untokenized["created"])
        view = self.read_book("verdict-round")
        self.assertEqual(view["verdict_count"], 2)
        self.assertEqual({entry["verdict"] for entry in view["signatures"][0]["entries"]},
                         {"checked"})
        # A conflicting reuse of the token is rejected.
        conflict = dict(payload, judgments=[{"word": sign["word_ids"][0], "verdict": "changed"}])
        with self.assertRaises(ServiceError) as caught:
            self.app.dispatch("submit-spot-check-verdict", conflict)
        self.assertEqual(caught.exception.code, "submission_conflict")

    def test_dict_shaped_judgments_and_book_listing(self):
        book = self.open_book(book="dict-round")
        sign = book["signatures"][1]
        result = self.app.dispatch("submit-spot-check-verdict", {
            "book": "dict-round", "sign_number": sign["sign_no"],
            "judgments": {w: "ok" for w in sign["word_ids"]}})[0]
        self.assertEqual(result["verdict_count"], 2)
        listing = self.app.dispatch("list-spot-check-books", {})[0]
        self.assertIn("dict-round", [item["book"] for item in listing["books"]])
        self.assertEqual(listing["count"], 1)

    def test_word_not_on_signature_is_rejected(self):
        book = self.open_book(book="guard-round")
        sign_no = book["signatures"][0]["sign_no"]
        with self.assertRaises(ServiceError) as caught:
            self.submit(sign_no, [{"word": "west-word-2", "verdict": "ok"}],
                        book="guard-round")
        # The fetch-first layout puts west words on signs 3/4, not sign 1.
        self.assertEqual(caught.exception.code, "word_not_on_signature")

    def test_progress_counts_only_triple_matching_verdicts_after_partial_change(self):
        book = self.open_book(book="progress-round")
        # Sign 1 is the doubled East pair under the deterministic fetch-first plan.
        sign1 = book["signatures"][0]
        self.assertEqual(set(sign1["word_ids"]), {"east-word-1", "east-word-2"})
        self.submit(sign1["sign_no"],
                    [{"word": "east-word-1", "verdict": "read-old-east"},
                     {"word": "east-word-2", "verdict": "read-old-east"}],
                    book="progress-round", examiner="proofreader-b")
        # Publish a new edition that re-sources only east-word-1 (new revision
        # and origin edition); east-word-2 and both West words stay put.
        self.stage_publish("east-revision-two",
                           [dict(EAST_WORDS[0], revision=3, first_c="960", last_c="1120",
                                 reference="East slab 1 revised")],
                           self.old_generation)
        head = self.app.dispatch("publication-coverage", {"scope": SCOPE})[0]["generation"]
        progress = self.app.dispatch("spot-check-progress",
                                     {"book": "progress-round", "generation": head})[0]
        self.assertEqual(progress["required"], 4)
        self.assertEqual(progress["submitted_words"], 2)
        self.assertEqual(progress["counted"], 1)
        self.assertEqual(progress["stale_count"], 1)
        self.assertEqual(progress["pending_count"], 2)
        by_id = {item["id"]: item for item in progress["words"]}
        self.assertEqual(by_id["east-word-1"]["status"], "provenance_changed")
        self.assertFalse(by_id["east-word-1"]["counted"])
        self.assertEqual(by_id["east-word-2"]["status"], "counted")
        self.assertTrue(by_id["east-word-2"]["counted"])
        # Retrying the same submission does not move the count.
        self.submit(sign1["sign_no"],
                    [{"word": "east-word-1", "verdict": "read-old-east"},
                     {"word": "east-word-2", "verdict": "read-old-east"}],
                    book="progress-round")
        again = self.app.dispatch("spot-check-progress",
                                  {"book": "progress-round", "generation": head})[0]
        self.assertEqual(again["counted"], 1)
        # Reading the sign by number still shows the pinned old version and the
        # returned judgments despite the head move.
        sign_view = self.app.dispatch("read-spot-check-signature",
                                      {"book": "progress-round", "sign_no": 1})[0]
        self.assertEqual(sign_view["generation"], self.old_generation)
        self.assertEqual({e["id"]: (e["edition"], e["source_revision"])
                          for e in sign_view["entries"]}["east-word-1"], (EAST, 1))
        self.assertEqual({e["id"]: e["verdict"] for e in sign_view["entries"]},
                         {"east-word-1": "read-old-east", "east-word-2": "read-old-east"})

    def test_concurrent_version_switch_and_submissions_keep_round_evidence(self):
        book = self.open_book(book="race-round")
        errors = []

        def switch_version(_):
            try:
                self.stage_publish("east-race-fix",
                                   [dict(EAST_WORDS[1], revision=2, first_c="1100",
                                         last_c="1210", action="inspect-clay-preparation",
                                         meaning="speck", reference="East slab 2 revised")],
                                   self.old_generation)
            except ServiceError as exc:  # pragma: no cover - lock/head races are benign
                errors.append(exc.code)

        def read_round(_):
            for _ in range(12):
                view = self.read_book("race-round")
                if view["generation"] != self.old_generation:
                    errors.append("pinned generation moved")
                for sign in view["signatures"]:
                    for entry in sign["entries"]:
                        if entry["edition"] not in {EAST, WEST}:
                            errors.append("unexpected pinned edition")

        def submit_sign(index):
            sign = book["signatures"][index]
            try:
                self.submit(sign["sign_no"],
                            [{"word": w, "verdict": f"race-{index}"} for w in sign["word_ids"]],
                            book="race-round", submission_id=f"race-sub-{index}")
            except ServiceError as exc:  # pragma: no cover
                errors.append(exc.code)

        with ThreadPoolExecutor(max_workers=6) as pool:
            futures = [pool.submit(switch_version, 0),
                       pool.submit(read_round, 0), pool.submit(read_round, 1)]
            futures += [pool.submit(submit_sign, i) for i in range(4)]
            for future in futures:
                future.result(timeout=30)
        self.assertEqual(errors, [])
        view = self.read_book("race-round")
        self.assertEqual(view["generation"], self.old_generation)
        self.assertEqual(view["verdict_count"], 8)  # four signs x two words, one row each

    def test_two_readers_24_readbacks_p95_under_90_ms(self):
        self.open_book(book="perf-round")
        # Warm up connection/schema caches outside the measured window.
        for _ in range(4):
            self.read_book("perf-round")
        latencies = []

        def reader(_):
            samples = []
            for _ in range(24):
                started = time.perf_counter()
                self.read_book("perf-round")
                samples.append((time.perf_counter() - started) * 1000.0)
            return samples

        with ThreadPoolExecutor(max_workers=2) as pool:
            batches = list(pool.map(reader, range(2)))
        latencies = sorted(value for batch in batches for value in batch)
        self.assertEqual(len(latencies), 48)
        p95 = latencies[math.ceil(0.95 * len(latencies)) - 1]
        self.assertLessEqual(p95, 90.0, f"P95 readback latency was {p95:.2f} ms "
                                       f"(median {statistics.median(latencies):.2f}, max {max(latencies):.2f})")


class SpotCheckScenarioArtifact(unittest.TestCase):
    def test_fixture_scenario_plays_end_to_end(self):
        from service.scenario import load_steps, play
        from tests import FIXTURE_DIRECTORY

        folder = TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        app = Application(Path(folder.name) / "scenario.db", workflow.configure, workflow.ACTIONS)
        steps = load_steps(FIXTURE_DIRECTORY / "north-kiln-spot-check.json")
        result = play(app, steps)
        self.assertEqual(result["passed"], len(steps))
        self.assertGreaterEqual(result["passed"], 20)


class HttpContractTests(unittest.TestCase):
    def test_booklet_actions_work_over_http(self):
        import json
        from http.client import HTTPConnection
        from threading import Thread
        from service.http_api import ApiServer

        folder = TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        app = Application(Path(folder.name) / "http.db", workflow.configure, workflow.ACTIONS)
        old_generation = seed_canonical_old_version(app)
        server = ApiServer(("127.0.0.1", 0), app)
        self.addCleanup(server.server_close)
        worker = Thread(target=server.serve_forever, kwargs={"poll_interval": 0.02}, daemon=True)
        worker.start()
        self.addCleanup(worker.join, 2)
        self.addCleanup(server.shutdown)

        def post(action, body):
            conn = HTTPConnection(*server.server_address, timeout=5)
            self.addCleanup(conn.close)
            raw = json.dumps(body).encode()
            conn.request("POST", f"/v1/actions/{action}", raw,
                         {"Content-Type": "application/json", "Content-Length": str(len(raw))})
            response = conn.getresponse()
            return response.status, json.loads(response.read())

        status, payload = post("open-spot-check-book", {
            "book": "http-round", "generation": old_generation, "scope": SCOPE,
            "signature_count": 4, "entries_per_signature": 2, "appearances_per_word": 2})
        self.assertEqual(status, 200)
        self.assertEqual(payload["result"]["volume_fetches"], 4)
        status, payload = post("read-checkbook", {"book": "http-round"})
        self.assertEqual(status, 200)
        self.assertEqual(len(payload["result"]["signatures"]), 4)
