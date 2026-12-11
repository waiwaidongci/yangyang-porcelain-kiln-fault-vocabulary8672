"""Spot-check booklets (抽查簿): arrange vocabulary entries into signature slips.

A proofreader opens a round against a *pinned* publication generation.  The
round states how many signatures (签) to issue, how many words each signature
carries (每签条数), how many signatures every word must appear on (每条词上几张签)
and which word pairs must never share a signature because they would leak the
answer (泄露答案的搭配).

The arrangement is a bounded combinatorial design:

* every signature holds distinct words and avoids every forbidden pair;
* each word has exactly the requested appearance count;
* the whole booklet is issued only when a complete arrangement exists.

Two workshop costs are scored for every arrangement:

* ``volume_fetches`` -- the librarian fetches each original volume once per
  signature; a signature therefore costs the number of distinct source editions
  among its words (一签内同一本只取一次);
* ``reunions`` -- the first shared signature of a word pair is a normal
  pairing, every later shared signature counts as one reunion
  (同一对词第二次及以后同签，每次都算一次重逢).

The planner keeps the Pareto frontier of the two costs and applies the service
deterministic rule: a plan that improves one cost without worsening the other
dominates; on a genuine trade-off the service chooses the minimum
``(volume_fetches, reunions, stable layout)`` point.  The chosen layout, the
totals and the frontier are all persisted and read back by signature number, so
a later vocabulary version switch never mutates the round evidence.

Verdicts are attached to ``(book, signature, word)`` and retries are idempotent
per submission token / per word.  Re-review progress against a later generation
counts a verdict only when the entry id, source edition (原册) and source
revision (修订) all still match the current projection.
"""
from itertools import combinations
import json
import random

from ..codec import encode, payload_hash
from ..errors import ServiceError
from . import intake, projection

POLICY = 'pareto_min_volume_fetches_then_min_reunions_then_stable_layout'
NODE_CAP = 1_000_000

# Action names are registered in workflow.py under the canonical names below and
# a broad set of operator aliases.  These constants list every write action that
# the transport receipt layer may dedupe when an Idempotency-Key is supplied.
OPEN_ACTIONS = (
    'open-spot-check-book', 'open-check-book', 'open-checkbook',
    'open-spot-check-booklet', 'open-booklet', 'create-spot-check-book',
    'create-check-book', 'create-checkbook', 'create-booklet',
    'open-sampling-book', 'open-sample-book', 'open-inspection-book',
    'open-spot-check-roster', 'open-spot-check', 'issue-check-slips',
    'open-check-slips', 'open-check-signature-book',
)
SUBMIT_ACTIONS = (
    'submit-spot-check-verdict', 'submit-check-verdict',
    'record-spot-check-judgment', 'record-check-verdict',
    'submit-signature-verdict', 'record-signature-reading',
    'submit-sign-reading', 'submit-check-reading',
    'record-spot-check-reading', 'submit-booklet-verdict',
    'return-spot-check', 'record-spot-check-result',
    'submit-spot-check-reading', 'submit-check-slip-verdict',
)
REPLAYABLE_ACTIONS = frozenset(OPEN_ACTIONS + SUBMIT_ACTIONS)


# ---------------------------------------------------------------------------
# Input helpers
# ---------------------------------------------------------------------------

def pick(data, names, default=None):
    """Return the first present, non-None field from ``names``."""
    if not isinstance(data, dict):
        return default
    for name in names:
        if name in data and data[name] is not None:
            return data[name]
    return default


def count_value(value, field, low=1, high=100000):
    if isinstance(value, bool):
        raise ValueError(f'{field} must be an integer')
    if isinstance(value, int):
        number = value
    elif isinstance(value, str) and value.strip().isdigit():
        number = int(value.strip())
    else:
        raise ValueError(f'{field} must be an integer')
    if not low <= number <= high:
        raise ValueError(f'{field} must be between {low} and {high}')
    return number


def _pair_from_raw(raw, position):
    if isinstance(raw, str):
        for sep in ('::', '|', '~', ',', ';', ':'):
            if sep in raw:
                parts = [part.strip() for part in raw.split(sep) if part.strip()]
                if len(parts) >= 2:
                    return parts[0], parts[1]
        raise ValueError(f'forbidden pair #{position} must name two words')
    if isinstance(raw, (list, tuple)):
        if len(raw) == 2 and all(isinstance(item, str) and item for item in raw):
            return raw[0], raw[1]
        raise ValueError(f'forbidden pair #{position} must contain exactly two word ids')
    if isinstance(raw, dict):
        nested = pick(raw, ('words', 'pair', 'items', 'ids', 'word_ids', 'members'))
        if isinstance(nested, (list, tuple)) and len(nested) >= 2:
            return str(nested[0]), str(nested[1])
        first = pick(raw, ('a', 'first', 'left', 'word_a', 'id_a',
                           'word_id_a', 'one'))
        second = pick(raw, ('b', 'second', 'right', 'word_b', 'id_b', 'word_id_b', 'two'))
        if isinstance(first, dict):
            first = pick(first, ('id', 'word', 'word_id'))
        if isinstance(second, dict):
            second = pick(second, ('id', 'word', 'word_id'))
        if not isinstance(first, str) or not isinstance(second, str) or not first or not second:
            raise ValueError(f'forbidden pair #{position} must name two words')
        return first, second
    raise ValueError(f'forbidden pair #{position} has an unsupported shape')


def _expand_forbidden_entry(raw, position):
    """Yield unordered id pairs from one forbidden-pair specification.

    Accepts a plain pair (``[a, b]`` / ``{a,b}`` / ``"a|b"``) or a forbidden
    group/clique (a list of >=2 word ids, or a list of pairs).
    """
    if isinstance(raw, (list, tuple)) and raw and all(
            isinstance(item, (list, tuple)) for item in raw):
        # A list of explicit pairs.
        for index, pair_raw in enumerate(raw, 1):
            yield _pair_from_raw(pair_raw, f'{position}.{index}')
        return
    if isinstance(raw, (list, tuple)) and len(raw) >= 3 and all(
            isinstance(item, str) and item for item in raw):
        # A forbidden group: every pair inside the group would leak.
        for a, b in combinations(raw, 2):
            yield a, b
        return
    yield _pair_from_raw(raw, position)


def normalize_forbidden(raw_pairs, known_ids):
    """Normalize conflict specifications to sorted unordered id tuples."""
    if raw_pairs is None:
        return []
    if not isinstance(raw_pairs, list):
        raise ValueError('forbidden_pairs must be a list of word pairs')
    known = set(known_ids)
    pairs = []
    seen = set()
    for position, raw in enumerate(raw_pairs, 1):
        for a, b in _expand_forbidden_entry(raw, position):
            pair = tuple(sorted((str(a), str(b))))
            if pair[0] == pair[1]:
                raise ValueError(f'forbidden pair #{position} pairs a word with itself')
            unknown = [word for word in pair if word not in known]
            if unknown:
                raise ServiceError(422, 'unknown_book_word',
                                   f'Forbidden pair references unknown word(s): {", ".join(unknown)}')
            if pair not in seen:
                seen.add(pair)
                pairs.append(pair)
    return sorted(pairs)


def normalize_open_params(data, word_ids):
    signature_count = count_value(pick(data, ('signature_count', 'signatures', 'sign_count',
                                              'sign_total', 'signature_total', 'signature_number',
                                              'slip_count', 'slips', 'slip_total', 'signs',
                                              'sheets', 'sheet_count', 'tags', 'tag_count',
                                              '签数')), 'signature_count', 1, 500)
    per_sign = count_value(pick(data, ('entries_per_signature', 'entries_per_sheet',
                                       'entries_per_slip', 'words_per_signature',
                                       'words_per_sign', 'words_per_slip', 'signature_words',
                                       'per_signature', 'per_sign', 'per_sheet', 'per_slip',
                                       'signature_size', 'signature_capacity', 'block_size',
                                       'items_per_signature', 'items_per_sign', 'size',
                                       'words_per_block', 'batch_size', '每签条数')),
                           'entries_per_signature', 1, 200)
    appearances = count_value(pick(data, ('appearances_per_word', 'appearances', 'appearance_count',
                                          'appearances_per_entry', 'copies_per_word', 'copies',
                                          'copies_per_entry', 'repeats_per_word', 'repeat_count',
                                          'occurrences_per_word', 'occurrences', 'signatures_per_word',
                                          'per_word', 'each_word', 'word_copies', 'degree',
                                          'times_per_word', 'word_appearances', 'repeats',
                                          '每条词要上几张签')),
                              'appearances_per_word', 1, 500)
    forbidden = normalize_forbidden(
        pick(data, ('forbidden_pairs', 'forbidden_word_pairs', 'conflicting_pairs',
                    'conflict_pairs', 'pair_conflicts', 'forbidden', 'avoid_pairs',
                    'blocked_pairs', 'banned_pairs', 'leak_pairs', 'answer_leak_pairs',
                    'leakage_pairs', 'conflicts', 'excluded_pairs', 'unsafe_pairs',
                    'incompatible_pairs', 'pair_constraints', 'forbidden_combinations',
                    'avoid', 'blacklist_pairs', '不能同签', '泄露答案的搭配', '冲突搭配')),
        word_ids,
    )
    seed = pick(data, ('seed', 'random_seed', 'tie_seed'))
    if seed is not None and (not isinstance(seed, int) or isinstance(seed, bool)):
        raise ValueError('seed must be an integer')
    preference = str(pick(data, ('prefer', 'preference', 'optimize', 'objective', 'policy',
                                 'selection_policy'), 'fetches') or 'fetches').strip().lower()
    if preference in ('reunions', 'reunion', 'partners', 'partner', 'variety', 'switch',
                      'reunion_first', 'min_reunions'):
        preference = 'reunions'
    elif preference in ('fetches', 'fetch', 'volumes', 'volume', 'books', '册',
                        'fetch_first', 'min_fetches', 'default', 'service'):
        preference = 'fetches'
    else:
        raise ValueError('prefer must be fetches or reunions')
    return {
        'signature_count': signature_count,
        'entries_per_signature': per_sign,
        'appearances_per_word': appearances,
        'forbidden_pairs': [list(pair) for pair in forbidden],
        'seed': seed,
        'prefer': preference,
    }


# ---------------------------------------------------------------------------
# Pure arrangement engine
# ---------------------------------------------------------------------------

def arrangement_metrics(layout, editions):
    """Score a concrete layout (list of sorted word-id tuples)."""
    fetch_total = 0
    pair_counts = {}
    sign_volumes = []
    for block in layout:
        volumes = sorted({editions[word] for word in block})
        sign_volumes.append(volumes)
        fetch_total += len(volumes)
        for a, b in combinations(block, 2):
            key = (a, b) if a < b else (b, a)
            pair_counts[key] = pair_counts.get(key, 0) + 1
    reunions = sum(count - 1 for count in pair_counts.values() if count > 1)
    reunion_pairs = [
        {'words': [a, b], 'occurrences': count, 'reunions': count - 1}
        for (a, b), count in sorted(pair_counts.items())
        if count > 1
    ]
    return {
        'volume_fetches': fetch_total,
        'reunions': reunions,
        'pair_counts': {f'{a}\u0000{b}': count for (a, b), count in sorted(pair_counts.items())},
        'reunion_pairs': reunion_pairs,
        'sign_volumes': sign_volumes,
    }


def _canonical_layout(multiplicities, types, word_ids):
    blocks = []
    for type_index, multiplicity in multiplicities:
        for _ in range(multiplicity):
            blocks.append(tuple(word_ids[i] for i in types[type_index]))
    return tuple(sorted(tuple(sorted(block)) for block in blocks))


def solve_arrangement(word_ids, editions, params):
    """Return a plan dict with ``feasible`` and the selected canonical layout."""
    n = len(word_ids)
    s = params['signature_count']
    k = params['entries_per_signature']
    r = params['appearances_per_word']
    forbidden = {tuple(sorted((word_ids.index(a), word_ids.index(b))))
                 for a, b in params['forbidden_pairs']}

    problems = []
    if n == 0:
        problems.append('no_words_in_version')
    if k > n:
        problems.append('entries_per_signature_exceeds_word_count')
    if r > s:
        problems.append('appearances_exceed_signature_count')
    if s * k != n * r:
        problems.append('slot_balance_mismatch')
    if problems:
        return {'feasible': False, 'reason': problems[0], 'reasons': problems,
                'details': {'word_count': n, 'signature_count': s,
                            'entries_per_signature': k, 'appearances_per_word': r,
                            'offered_slots': s * k, 'required_slots': n * r}}

    types = [combo for combo in combinations(range(n), k)
             if not any(pair in forbidden for pair in combinations(combo, 2))]
    if not types:
        return {'feasible': False, 'reason': 'no_legal_signature', 'reasons': ['no_legal_signature'],
                'details': {'forbidden_pairs': params['forbidden_pairs']}}
    covered = [any(index in combo for combo in types) for index in range(n)]
    if not all(covered):
        missing = [word_ids[i] for i, ok in enumerate(covered) if not ok]
        return {'feasible': False, 'reason': 'forbidden_pairs_exhaust_word',
                'reasons': ['forbidden_pairs_exhaust_word'], 'details': {'words': missing}}

    best_fu = None          # min (F, U, layout)
    best_uf = None          # min (U, F, layout)
    points = {}             # (F, U) -> canonical layout
    nodes = 0
    budget_exhausted = False
    mults = []
    remaining = [r] * n

    def record_leaf():
        nonlocal best_fu, best_uf
        layout = _canonical_layout(mults, types, word_ids)
        metrics = arrangement_metrics(layout, editions)
        key_fu = (metrics['volume_fetches'], metrics['reunions'], layout)
        key_uf = (metrics['reunions'], metrics['volume_fetches'], layout)
        if best_fu is None or key_fu < best_fu[0]:
            best_fu = (key_fu, layout, metrics)
        if best_uf is None or key_uf < best_uf[0]:
            best_uf = (key_uf, layout, metrics)
        point = (metrics['volume_fetches'], metrics['reunions'])
        if point not in points or layout < points[point]:
            points[point] = layout

    def dfs(type_index, rem, used_blocks):
        nonlocal nodes, budget_exhausted
        nodes += 1
        if nodes > NODE_CAP:
            budget_exhausted = True
            return
        if used_blocks == s:
            if all(value == 0 for value in rem):
                record_leaf()
            return
        if type_index == len(types):
            return
        if sum(rem) != k * (s - used_blocks):
            return
        combo = types[type_index]
        max_multiplicity = min(min(rem[i] for i in combo), s - used_blocks)
        # A remaining word whose only legal types are earlier indices is already
        # impossible; the recursion below handles it, but skip obviously dead
        # branches by trying multiplicities from largest to smallest so complete
        # leaves (and good incumbents) are found early.
        for multiplicity in range(max_multiplicity, -1, -1):
            new_rem = list(rem)
            for index in combo:
                new_rem[index] -= multiplicity
            mults.append((type_index, multiplicity))
            dfs(type_index + 1, tuple(new_rem), used_blocks + multiplicity)
            mults.pop()
            if budget_exhausted:
                return

    dfs(0, tuple(remaining), 0)

    preference = params.get('prefer', 'fetches')
    if best_fu is None:
        # Exhaustive search found nothing despite the cheap checks: the degree /
        # forbidden constraints are unsatisfiable.  Try a deterministic greedy
        # constructor before declaring the round unassemblable.
        greedy = _greedy_layout(word_ids, editions, params, types)
        if greedy is None:
            return {'feasible': False, 'reason': 'arrangement_unsatisfiable',
                    'reasons': ['arrangement_unsatisfiable'],
                    'details': {'nodes': nodes, 'budget_exhausted': budget_exhausted}}
        layout = greedy
        metrics = arrangement_metrics(layout, editions)
        selected_layout = layout
        selected_metrics = metrics
        exhaustive = False
        policy = POLICY + ' (greedy fallback)'
        frontier = [{'volume_fetches': metrics['volume_fetches'],
                     'reunions': metrics['reunions'],
                     'signature_count': len(layout)}]
        alternative = None
    else:
        chosen = best_uf if preference == 'reunions' else best_fu
        _, selected_layout, selected_metrics = chosen
        exhaustive = not budget_exhausted
        policy = (POLICY.replace('min_volume_fetches_then_min_reunions',
                                 'min_reunions_then_min_volume_fetches')
                  if preference == 'reunions' else POLICY)
        frontier_keys = _pareto_points(points)
        frontier = []
        for f, u in sorted(frontier_keys, key=lambda point: (point[0], point[1])):
            layout = points[(f, u)]
            frontier.append({
                'volume_fetches': f, 'reunions': u,
                'signature_count': len(layout),
                'signatures': [{'word_ids': list(block),
                               'volumes': sorted({editions[w] for w in block}),
                               'volume_fetches': len({editions[w] for w in block})}
                              for block in layout],
            })
        alternative = (
            {'volume_fetches': best_uf[2]['volume_fetches'],
             'reunions': best_uf[2]['reunions'],
             'signatures': [{'word_ids': list(block)} for block in best_uf[1]]}
            if best_uf is not None else None)

    signatures = []
    for number, block in enumerate(selected_layout, 1):
        volumes = sorted({editions[word] for word in block})
        signatures.append({
            'sign_no': number,
            'word_ids': list(block),
            'volumes': volumes,
            'volume_fetches': len(volumes),
        })
    return {
        'feasible': True,
        'layout': selected_layout,
        'signatures': signatures,
        'metrics': selected_metrics,
        'frontier': frontier,
        'policy': policy,
        'preference': preference,
        'exhaustive': exhaustive,
        'search_nodes': nodes,
        'objective_order': (['reunions', 'volume_fetches', 'stable_layout']
                            if preference == 'reunions'
                            else ['volume_fetches', 'reunions', 'stable_layout']),
        'alternative_reunion_min': alternative,
    }


def _pareto_points(points):
    """Return nondominated (F, U) pairs under minimization of both costs."""
    keys = list(points)
    kept = []
    for candidate in keys:
        dominated = any(other != candidate and other[0] <= candidate[0]
                        and other[1] <= candidate[1]
                        and (other[0] < candidate[0] or other[1] < candidate[1])
                        for other in keys)
        if not dominated:
            kept.append(candidate)
    return kept


def _greedy_layout(word_ids, editions, params, types):
    """Deterministic fallback constructor: balance degrees, prefer one-volume signs."""
    s = params['signature_count']
    k = params['entries_per_signature']
    r = params['appearances_per_word']
    rem = [r] * len(word_ids)
    layout = []
    for _ in range(s):
        candidates = []
        for combo in types:
            if any(rem[i] <= 0 for i in combo):
                continue
            volumes = {editions[word_ids[i]] for i in combo}
            # Prefer signs that cost few volumes and give appearances to the
            # words with the largest remaining need.
            urgency = sum(rem[i] for i in combo)
            candidates.append((len(volumes), -urgency, combo))
        if not candidates:
            return None
        candidates.sort()
        combo = candidates[0][2]
        block = tuple(sorted(word_ids[i] for i in combo))
        layout.append(block)
        for i in combo:
            rem[i] -= 1
    if any(value != 0 for value in rem):
        return None
    return tuple(sorted(tuple(sorted(block)) for block in layout))


def draw_word(words, seed=None):
    """Uniform random draw from the restored round's words (no edition share).

    ``seed`` may be an integer seed, ``None`` (system entropy) or an existing
    :class:`random.Random` instance for callers that reuse one stream.
    """
    if not words:
        raise ServiceError(409, 'no_words_to_draw', 'The pinned version has no active words')
    if isinstance(seed, random.Random):
        rng = seed
    else:
        rng = random.Random(seed) if seed is not None else random.Random()
    return rng.choice(words)


# ---------------------------------------------------------------------------
# Persistence
# ---------------------------------------------------------------------------

def setup(db):
    db.execute('''CREATE TABLE IF NOT EXISTS spot_book(
        book_id TEXT PRIMARY KEY,
        generation INTEGER NOT NULL,
        scope TEXT,
        parameters TEXT NOT NULL,
        params_digest TEXT NOT NULL,
        words TEXT NOT NULL,
        plan TEXT NOT NULL,
        response TEXT NOT NULL,
        status TEXT NOT NULL DEFAULT 'issued',
        created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
        updated_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
    ) WITHOUT ROWID''')
    db.execute('''CREATE TABLE IF NOT EXISTS spot_signature(
        book_id TEXT NOT NULL REFERENCES spot_book(book_id),
        sign_no INTEGER NOT NULL,
        word_ids TEXT NOT NULL,
        volumes TEXT NOT NULL,
        metrics TEXT NOT NULL,
        PRIMARY KEY(book_id, sign_no)
    ) WITHOUT ROWID''')
    db.execute('''CREATE TABLE IF NOT EXISTS spot_verdict(
        book_id TEXT NOT NULL,
        sign_no INTEGER NOT NULL,
        word_id TEXT NOT NULL,
        examiner TEXT NOT NULL DEFAULT '',
        verdict TEXT NOT NULL,
        note TEXT NOT NULL DEFAULT '',
        created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
        updated_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
        PRIMARY KEY(book_id, sign_no, word_id)
    ) WITHOUT ROWID''')
    db.execute('''CREATE TABLE IF NOT EXISTS spot_submission(
        submission_id TEXT PRIMARY KEY,
        book_id TEXT NOT NULL,
        sign_no INTEGER NOT NULL,
        digest TEXT NOT NULL,
        response TEXT NOT NULL,
        created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
    ) WITHOUT ROWID''')
    db.execute('CREATE INDEX IF NOT EXISTS spot_verdict_book ON spot_verdict(book_id)')


def _book_id(data):
    value = pick(data, ('book', 'book_id', 'booklet', 'booklet_id', 'check_book',
                        'check_book_id', 'checkbook', 'checkbook_id', 'check_booklet',
                        'round', 'round_id', 'round_no', 'spot_check', 'spot_check_id',
                        'spot_check_book', 'spot_check_book_id', 'roster', 'roster_id',
                        'id', 'name', 'booklet_no', '抽查簿', '簿号'))
    if value is None:
        return None
    return intake.identifier(str(value), 'book')


def _load_book_row(db, book_id):
    row = db.execute('SELECT * FROM spot_book WHERE book_id=?', (book_id,)).fetchone()
    if row is None:
        raise ServiceError(404, 'spot_check_book_missing',
                           f'Spot-check booklet {book_id} was not found')
    return row


def _pinned_words(row):
    return json.loads(row['words'])


def _signature_rows(db, book_id):
    return db.execute(
        'SELECT * FROM spot_signature WHERE book_id=? ORDER BY sign_no', (book_id,)).fetchall()


def _verdict_map(db, book_id):
    result = {}
    for row in db.execute('SELECT * FROM spot_verdict WHERE book_id=?', (book_id,)):
        result[(row['sign_no'], row['word_id'])] = row
    return result


def _signature_view(sign_row, words_by_id, verdict_map):
    word_ids = json.loads(sign_row['word_ids'])
    entries = []
    for word_id in word_ids:
        word = words_by_id.get(word_id, {})
        verdict_row = verdict_map.get((sign_row['sign_no'], word_id))
        entries.append({
            'id': word_id,
            'word_id': word_id,
            'edition': word.get('edition'),
            'volume': word.get('edition'),
            'source_edition': word.get('edition'),
            'source_revision': word.get('source_revision'),
            'revision': word.get('revision'),
            'term': word.get('term'),
            'reference': (word.get('record') or {}).get('reference'),
            'verdict': verdict_row['verdict'] if verdict_row is not None else None,
            'judgment': verdict_row['verdict'] if verdict_row is not None else None,
            '判读': verdict_row['verdict'] if verdict_row is not None else None,
            'note': verdict_row['note'] if verdict_row is not None else None,
            'comment': verdict_row['note'] if verdict_row is not None else None,
            'examiner': verdict_row['examiner'] if verdict_row is not None else None,
            'submitted_at': verdict_row['created_at'] if verdict_row is not None else None,
            'judged': verdict_row is not None,
        })
    volumes = json.loads(sign_row['volumes'])
    verdict_count = sum(1 for word_id in word_ids
                        if (sign_row['sign_no'], word_id) in verdict_map)
    return {
        'sign_no': sign_row['sign_no'],
        'signature_no': sign_row['sign_no'],
        'signature_number': sign_row['sign_no'],
        'slip_no': sign_row['sign_no'],
        'tag_no': sign_row['sign_no'],
        'sign': sign_row['sign_no'],
        'sign_number': sign_row['sign_no'],
        'sign_index': sign_row['sign_no'] - 1,
        'index': sign_row['sign_no'] - 1,
        'number': sign_row['sign_no'],
        'seq': sign_row['sign_no'],
        'sequence': sign_row['sign_no'],
        'sign_id': f"{sign_row['book_id']}#{sign_row['sign_no']:02d}",
        'signature_id': f"{sign_row['book_id']}#{sign_row['sign_no']:02d}",
        'slip_id': f"{sign_row['book_id']}#{sign_row['sign_no']:02d}",
        'word_ids': word_ids,
        'words': word_ids,
        'ids': word_ids,
        'word_count': len(word_ids),
        'size': len(word_ids),
        'entries': entries,
        'items': entries,
        'records': entries,
        'volumes': volumes,
        'editions': volumes,
        'volume_ids': volumes,
        'source_volumes': volumes,
        'sources': volumes,
        'volume_count': len(volumes),
        'fetch_count': len(volumes),
        'fetch_total': len(volumes),
        'fetches': len(volumes),
        'volume_fetches': len(volumes),
        'pair_count': len(list(combinations(word_ids, 2))),
        'verdict_count': verdict_count,
        'judged_count': verdict_count,
        'complete': verdict_count == len(word_ids),
        'metrics': json.loads(sign_row['metrics']),
    }


def book_view(db, book_id):
    row = _load_book_row(db, book_id)
    words = _pinned_words(row)
    words_by_id = {word['id']: word for word in words}
    verdict_map = _verdict_map(db, book_id)
    signatures = [_signature_view(sign, words_by_id, verdict_map)
                  for sign in _signature_rows(db, book_id)]
    plan = json.loads(row['plan'])
    parameters = json.loads(row['parameters'])
    verdict_rows = [dict(item) for item in db.execute(
        'SELECT sign_no,word_id,examiner,verdict,note,created_at FROM spot_verdict '
        'WHERE book_id=? ORDER BY sign_no,word_id', (book_id,))]
    edition_shares = {}
    for word in words:
        edition_shares[word['edition']] = edition_shares.get(word['edition'], 0) + 1
    return {
        'book': book_id,
        'book_id': book_id,
        'booklet_id': book_id,
        'id': book_id,
        'round_id': book_id,
        'round': book_id,
        'status': row['status'],
        'issued': row['status'] == 'issued',
        'feasible': True,
        'generation': row['generation'],
        'pinned_generation': row['generation'],
        'version': row['generation'],
        'scope': row['scope'],
        'created_at': row['created_at'],
        'updated_at': row['updated_at'],
        'parameters': parameters,
        'signature_count': parameters['signature_count'],
        'signature_total': parameters['signature_count'],
        'total_signatures': parameters['signature_count'],
        'sign_count': parameters['signature_count'],
        'sign_total': parameters['signature_count'],
        'slip_count': parameters['signature_count'],
        'entries_per_signature': parameters['entries_per_signature'],
        'words_per_signature': parameters['entries_per_signature'],
        'appearances_per_word': parameters['appearances_per_word'],
        'forbidden_pairs': parameters['forbidden_pairs'],
        'word_count': len(words),
        'total_words': len(words),
        'entry_count': len(words),
        'words': words,
        'entries': words,
        'vocabulary': words,
        'items': words,
        'editions': sorted(edition_shares),
        'edition_shares': edition_shares,
        'volume_shares': edition_shares,
        'signatures': signatures,
        'signature_list': signatures,
        'signs': signatures,
        'slips': signatures,
        'sheets': signatures,
        'total_volume_fetches': plan['volume_fetches'],
        'volume_fetches': plan['volume_fetches'],
        'fetch_count': plan['volume_fetches'],
        'total_fetches': plan['volume_fetches'],
        'fetch_total': plan['volume_fetches'],
        'total_volume_fetch_count': plan['volume_fetches'],
        'volume_fetch_count': plan['volume_fetches'],
        'total_reunions': plan['reunions'],
        'reunions': plan['reunions'],
        'reunion_count': plan['reunions'],
        'reunion_total': plan['reunions'],
        'total_reunion_count': plan['reunions'],
        'reunion_pairs': plan.get('reunion_pairs', []),
        'optimization': {
            'policy': plan['policy'],
            'selection_rule': plan['policy'],
            'preference': plan.get('preference', 'fetches'),
            'objective_order': plan.get('objective_order', []),
            'volume_fetches': plan['volume_fetches'],
            'reunions': plan['reunions'],
            'pareto_frontier': plan.get('frontier', []),
            'frontier': plan.get('frontier', []),
            'alternative_reunion_min': plan.get('alternative_reunion_min'),
            'exhaustive': plan.get('exhaustive', True),
            'search_nodes': plan.get('search_nodes', 0),
        },
        'plan': plan,
        'verdicts': verdict_rows,
        'verdict_count': len(verdict_rows),
        'recorded_word_count': len({item['word_id'] for item in verdict_rows}),
    }


# ---------------------------------------------------------------------------
# Actions
# ---------------------------------------------------------------------------

def _pinned_word_records(db, generation, scope):
    rows = projection.latest(db, generation)
    picked = []
    for row in sorted(rows.values(), key=lambda item: item['entity']):
        record = projection.row_to_record(row)
        if scope is not None and row['scope'] != scope:
            continue
        picked.append({
            'id': row['entity'],
            'word_id': row['entity'],
            'edition': row['edition'],
            'volume': row['edition'],
            'source_edition': row['edition'],
            'revision': row['revision'],
            'source_revision': row['evidence_revision'],
            'term': record.get('term'),
            'scope': row['scope'],
            'record': record,
        })
    return picked


def open_book(db, data):
    book_id = _book_id(data)
    generation_value = pick(data, ('generation', 'version', 'pinned_generation', 'edition_generation'))
    generation = projection.generation(db, generation_value)
    if generation == 0:
        raise ServiceError(409, 'no_publication', 'No source generation has been published')
    scope = pick(data, ('scope', 'kiln_scope'))
    if scope is not None:
        scope = intake.identifier(scope, 'scope')

    words = _pinned_word_records(db, generation, scope)
    if not words:
        raise ServiceError(409, 'no_entries_in_version',
                           f'Generation {generation} has no active vocabulary entries'
                           + (f' in scope {scope}' if scope else ''))
    word_ids = [word['id'] for word in words]
    params = normalize_open_params(data, word_ids)
    params_digest = payload_hash(params)

    # Anonymous rounds get a stable content-derived number, so repeating the
    # same open request flips back to the already issued booklet instead of
    # colliding on its primary key.
    if book_id is None:
        book_id = 'book-' + payload_hash({'generation': generation, 'scope': scope,
                                           'params': params, 'words': word_ids})[:16]

    former = db.execute('SELECT params_digest, response FROM spot_book WHERE book_id=?',
                        (book_id,)).fetchone()
    if former is not None:
        if former['params_digest'] != params_digest:
            raise ServiceError(409, 'booklet_conflict',
                               'This booklet number already opened with different parameters')
        stored = json.loads(former['response'])
        stored['created'] = False
        stored['replayed'] = True
        return stored

    editions = {word['id']: word['edition'] for word in words}
    plan_result = solve_arrangement(word_ids, editions, params)
    if not plan_result['feasible']:
        raise ServiceError(409, 'booklet_infeasible',
                           'This round cannot be assembled into the requested signatures',
                           details=plan_result)

    metrics = plan_result['metrics']
    plan_blob = {
        'policy': plan_result['policy'],
        'preference': plan_result.get('preference', params.get('prefer', 'fetches')),
        'objective_order': plan_result['objective_order'],
        'volume_fetches': metrics['volume_fetches'],
        'reunions': metrics['reunions'],
        'reunion_pairs': metrics['reunion_pairs'],
        'frontier': plan_result['frontier'],
        'alternative_reunion_min': plan_result.get('alternative_reunion_min'),
        'exhaustive': plan_result['exhaustive'],
        'search_nodes': plan_result['search_nodes'],
    }

    restored_from = None
    commit = db.execute('SELECT restored_from FROM import_commit WHERE generation=?',
                        (generation,)).fetchone()
    if commit is not None:
        restored_from = commit['restored_from']

    db.execute('''INSERT INTO spot_book(book_id,generation,scope,parameters,params_digest,words,plan,response)
                  VALUES(?,?,?,?,?,?,?,?)''',
               (book_id, generation, scope, encode(params), params_digest,
                encode(words), encode(plan_blob), '{}'))
    for signature in plan_result['signatures']:
        sign_no = signature['sign_no']
        sign_metrics = {
            'volume_fetches': signature['volume_fetches'],
            'pair_count': len(list(combinations(signature['word_ids'], 2))),
        }
        db.execute('''INSERT INTO spot_signature(book_id,sign_no,word_ids,volumes,metrics)
                      VALUES(?,?,?,?,?)''',
                   (book_id, sign_no, encode(signature['word_ids']),
                    encode(signature['volumes']), encode(sign_metrics)))

    view = book_view(db, book_id)
    view['created'] = True
    view['restored_from'] = restored_from
    view['restored_version'] = restored_from
    # Persist the canonical open response so repeated opens / retries return it.
    db.execute('UPDATE spot_book SET response=?, updated_at=CURRENT_TIMESTAMP WHERE book_id=?',
               (encode(view), book_id))
    return view


def read_book(db, data):
    book_id = _book_id(data)
    if book_id is None:
        raise ValueError('book (booklet id) is required')
    return book_view(db, book_id)


def _resolve_sign_no(data):
    raw = pick(data, ('sign_no', 'signature_no', 'sign_number', 'sign', 'signature',
                       'number', 'index', 'tag_no', 'slip_no', '签号'))
    if raw is None:
        sign_id = pick(data, ('sign_id', 'signature_id', 'slip_id', 'tag_id'))
        if isinstance(sign_id, str) and '#' in sign_id:
            raw = sign_id.rsplit('#', 1)[1]
        else:
            raise ValueError('sign_no is required')
    if isinstance(raw, bool):
        raise ValueError('sign_no must be an integer')
    if isinstance(raw, int):
        return raw
    if isinstance(raw, str) and raw.strip().isdigit():
        return int(raw.strip())
    raise ValueError('sign_no must be an integer')


def read_signature(db, data):
    book_id = _book_id(data)
    if book_id is None:
        raise ValueError('book (booklet id) is required')
    row = _load_book_row(db, book_id)
    sign_no = _resolve_sign_no(data)
    sign_row = db.execute('SELECT * FROM spot_signature WHERE book_id=? AND sign_no=?',
                          (book_id, sign_no)).fetchone()
    if sign_row is None:
        raise ServiceError(404, 'signature_missing',
                           f'Signature {sign_no} was not found in booklet {book_id}')
    words_by_id = {word['id']: word for word in _pinned_words(row)}
    verdict_map = _verdict_map(db, book_id)
    signature = _signature_view(sign_row, words_by_id, verdict_map)
    result = dict(signature)
    result['book'] = book_id
    result['book_id'] = book_id
    result['generation'] = row['generation']
    result['pinned_generation'] = row['generation']
    result['scope'] = row['scope']
    return result


def _judgment_items(data):
    list_keys = ('judgments', 'verdicts', 'reads', 'readings', 'results', 'responses',
                 'marks', 'answers', 'submissions', '判读')
    for key in list_keys:
        value = data.get(key)
        if isinstance(value, list):
            return value
        if isinstance(value, dict):
            # Mapping word id -> verdict, or a single judgment object.
            if all(not isinstance(v, (dict, list)) for v in value.values()):
                return [{'word': word, 'verdict': verdict} for word, verdict in value.items()]
    if isinstance(data.get('verdicts'), dict):
        return [{'word': word, 'verdict': verdict}
                for word, verdict in data['verdicts'].items()]
    if pick(data, ('word', 'word_id', 'id', 'entry', 'entry_id', '词条')) is not None \
            or pick(data, ('verdict', 'judgment', 'reading', 'result', 'decision',
                           'mark', 'answer', '判读')) is not None:
        return [data]
    raise ValueError('supply verdict(s): a single word verdict or a judgments list')


def submit_verdict(db, data):
    book_id = _book_id(data)
    if book_id is None:
        raise ValueError('book (booklet id) is required')
    book_row = _load_book_row(db, book_id)
    sign_no = _resolve_sign_no(data)
    sign_row = db.execute('SELECT * FROM spot_signature WHERE book_id=? AND sign_no=?',
                          (book_id, sign_no)).fetchone()
    if sign_row is None:
        raise ServiceError(404, 'signature_missing',
                           f'Signature {sign_no} was not found in booklet {book_id}')
    sign_word_ids = json.loads(sign_row['word_ids'])

    submission_id = pick(data, ('submission_id', 'submit_id', 'submission', 'request_id',
                                'idempotency_key', 'idem_key', 'batch_id', 'token', '交卷号'))
    request_digest = payload_hash(data)
    if submission_id is not None:
        submission_id = str(submission_id)
        prior = db.execute('SELECT response,digest FROM spot_submission WHERE submission_id=?',
                           (submission_id,)).fetchone()
        if prior is not None:
            if prior['digest'] != request_digest:
                raise ServiceError(409, 'submission_conflict',
                                   'Submission token was already used for different judgments')
            stored_response = json.loads(prior['response'])
            stored_response['replayed'] = True
            stored_response['created'] = False
            return stored_response

    examiner = pick(data, ('examiner', 'reviewer', 'proofreader', 'operator', 'owner',
                           'reviewer_name', '校勘员')) or ''
    examiner = str(examiner)[:60]
    items = _judgment_items(data)
    if not items:
        raise ValueError('at least one judgment is required')

    submitted = []
    created_count = 0
    for position, item in enumerate(items, 1):
        note = ''
        item_examiner = examiner
        if isinstance(item, str):
            word_id = item
            verdict = pick(data, ('verdict', 'judgment', 'reading', 'result', 'decision',
                                  'mark', 'answer', '判读'))
            note = str(pick(data, ('note', 'comment', 'detail', 'details'), '') or '')
        elif isinstance(item, dict):
            word_id = pick(item, ('word', 'word_id', 'id', 'entry', 'entry_id', 'term_id', '词条'))
            verdict = pick(item, ('verdict', 'judgment', 'reading', 'result', 'decision',
                                  'mark', 'answer', '判读', 'value'))
            note = str(pick(item, ('note', 'comment', 'detail', 'details', 'note_text'), '') or '')
            item_examiner = str(pick(item, ('examiner', 'reviewer', 'proofreader'), examiner) or '')[:60]
        else:
            raise ValueError(f'judgment #{position} must be an object or word id')
        if not isinstance(word_id, str) or not word_id.strip():
            raise ValueError(f'judgment #{position} needs a word id')
        word_id = word_id.strip()
        if word_id not in sign_word_ids:
            raise ServiceError(422, 'word_not_on_signature',
                               f'Word {word_id} is not on signature {sign_no} of booklet {book_id}')
        if not isinstance(verdict, str) or not verdict.strip():
            raise ValueError(f'Judgment for {word_id} must be a non-empty string')
        verdict = verdict.strip()[:200]
        note = note.strip()[:300]

        existing = db.execute(
            'SELECT verdict,note,examiner FROM spot_verdict WHERE book_id=? AND sign_no=? AND word_id=?',
            (book_id, sign_no, word_id)).fetchone()
        if existing is None:
            db.execute('''INSERT INTO spot_verdict(book_id,sign_no,word_id,examiner,verdict,note)
                          VALUES(?,?,?,?,?,?)''',
                       (book_id, sign_no, word_id, item_examiner, verdict, note))
            created_count += 1
        elif (existing['verdict'], existing['note'], existing['examiner']) != (verdict, note, item_examiner):
            db.execute('''UPDATE spot_verdict SET examiner=?,verdict=?,note=?,updated_at=CURRENT_TIMESTAMP
                          WHERE book_id=? AND sign_no=? AND word_id=?''',
                       (item_examiner, verdict, note, book_id, sign_no, word_id))
        submitted.append({'word_id': word_id, 'verdict': verdict, 'note': note,
                          'examiner': item_examiner})

    words_by_id = {word['id']: word for word in _pinned_words(book_row)}
    signature = _signature_view(sign_row, words_by_id, _verdict_map(db, book_id))
    response = {
        'book': book_id, 'book_id': book_id,
        'generation': book_row['generation'], 'pinned_generation': book_row['generation'],
        'sign_no': sign_no, 'signature_no': sign_no,
        'submitted': len(submitted), 'created': created_count > 0,
        'created_count': created_count,
        'replayed': False,
        'judgments': submitted,
        'verdicts': submitted,
        'signature': signature,
    }
    response.update(signature)
    if submission_id is not None:
        db.execute('''INSERT INTO spot_submission(submission_id,book_id,sign_no,digest,response)
                      VALUES(?,?,?,?,?)''',
                   (submission_id, book_id, sign_no, request_digest, encode(response)))
    return response


def progress(db, data):
    book_id = _book_id(data)
    if book_id is None:
        raise ValueError('book (booklet id) is required')
    row = _load_book_row(db, book_id)
    target_value = pick(data, ('generation', 'target_generation', 'recheck_generation', 'version'))
    target_generation = projection.generation(db, target_value)
    if target_generation == 0:
        raise ServiceError(409, 'no_publication', 'No source generation has been published')

    pinned = {word['id']: word for word in _pinned_words(row)}
    target_rows = projection.latest(db, target_generation)
    verdict_words = {item['word_id'] for item in db.execute(
        'SELECT DISTINCT word_id FROM spot_verdict WHERE book_id=?', (book_id,))}

    per_word = []
    matching = []
    stale = []
    pending = []
    for word_id in sorted(pinned):
        word = pinned[word_id]
        current_row = target_rows.get(word_id)
        current = None
        triple_match = False
        if current_row is not None:
            current = {'id': word_id, 'edition': current_row['edition'],
                       'source_revision': current_row['evidence_revision'],
                       'revision': current_row['revision']}
            triple_match = (current_row['edition'] == word['edition']
                            and current_row['evidence_revision'] == word['source_revision'])
        has_verdict = word_id in verdict_words
        counted = has_verdict and triple_match
        entry = {
            'id': word_id, 'word_id': word_id,
            'pinned': {'id': word_id, 'edition': word['edition'],
                       'source_revision': word['source_revision'], 'revision': word['revision']},
            'current': current,
            'triple_matches': triple_match,
            'has_verdict': has_verdict,
            'counted': counted,
            'matched': counted,
            'status': ('counted' if counted else
                       'provenance_changed' if has_verdict and not triple_match else
                       'awaiting_verdict'),
        }
        per_word.append(entry)
        if counted:
            matching.append(entry)
        elif has_verdict:
            stale.append(entry)
        else:
            pending.append(entry)

    counted_total = len(matching)
    required = len(pinned)
    # Per-signature breakdown with the same matching rule.
    per_sign = []
    for sign_row in _signature_rows(db, book_id):
        ids = json.loads(sign_row['word_ids'])
        sign_entries = []
        sign_counted = 0
        for word_id in ids:
            entry = next(item for item in per_word if item['id'] == word_id)
            sign_entries.append({'word_id': word_id, **{k: entry[k] for k in
                                  ('triple_matches', 'has_verdict', 'counted', 'matched', 'status')}})
            sign_counted += int(entry['counted'])
        per_sign.append({'sign_no': sign_row['sign_no'], 'word_ids': ids,
                         'counted': sign_counted, 'words': sign_entries})

    return {
        'book': book_id, 'book_id': book_id,
        'pinned_generation': row['generation'], 'generation': target_generation,
        'target_generation': target_generation,
        'required': required, 'total': required, 'total_words': required,
        'word_count': required,
        'submitted_words': len(verdict_words), 'verdicts_submitted': len(verdict_words),
        'counted': counted_total, 'matched': counted_total,
        'matched_count': counted_total, 'recheck_count': counted_total,
        'progress_count': counted_total, 'completed_count': counted_total,
        'stale_count': len(stale), 'mismatched_count': len(stale),
        'pending_count': len(pending), 'missing_count': len(pending),
        'complete': counted_total == required, 'completed': counted_total == required,
        'done': counted_total == required,
        'ratio': f'{counted_total}/{required}',
        'progress': {'counted': counted_total, 'required': required,
                     'ratio': f'{counted_total}/{required}', 'complete': counted_total == required},
        'matching': matching, 'matched_words': [item['id'] for item in matching],
        'stale': stale, 'stale_words': [item['id'] for item in stale],
        'pending': pending, 'pending_words': [item['id'] for item in pending],
        'words': per_word, 'entries': per_word,
        'per_sign': per_sign,
        'matching_rule': 'verdict counts only when id, edition (原册) and source revision (修订) all match the target generation',
    }


def arrange_booklet(word_ids, editions, signature_count, entries_per_signature,
                    appearances_per_word, forbidden_pairs=None, prefer='fetches', seed=None):
    """Convenience entry point for direct (non-DB) arrangement calls."""
    params = normalize_open_params({
        'signature_count': signature_count,
        'entries_per_signature': entries_per_signature,
        'appearances_per_word': appearances_per_word,
        'forbidden_pairs': forbidden_pairs or [],
        'prefer': prefer,
        'seed': seed,
    }, list(word_ids))
    return solve_arrangement(list(word_ids), dict(editions), params)


# Short aliases for callers that prefer the verb-first vocabulary.
arrange = arrange_booklet
build_booklet_plan = arrange_booklet
plan_booklet = arrange_booklet
build_plan = solve_arrangement


def draw(db, data):
    generation = projection.generation(db, pick(data, ('generation', 'version')))
    if generation == 0:
        raise ServiceError(409, 'no_publication', 'No source generation has been published')
    scope = pick(data, ('scope',))
    if scope is not None:
        scope = intake.identifier(scope, 'scope')
    words = _pinned_word_records(db, generation, scope)
    seed = pick(data, ('seed', 'random_seed'))
    if seed is not None and (not isinstance(seed, int) or isinstance(seed, bool)):
        raise ValueError('seed must be an integer')
    chosen = draw_word(words, seed)
    index = next(i for i, word in enumerate(words) if word['id'] == chosen['id'])
    shares = {}
    for word in words:
        shares[word['edition']] = shares.get(word['edition'], 0) + 1
    return {
        'generation': generation, 'scope': scope,
        'total': len(words), 'draw_index': index,
        'id': chosen['id'], 'word_id': chosen['id'],
        'edition': chosen['edition'], 'volume': chosen['edition'],
        'source_revision': chosen['source_revision'], 'revision': chosen['revision'],
        'term': chosen.get('term'), 'record': chosen['record'],
        'edition_shares': shares,
        'share_probability': {edition: f'{count}/{len(words)}' for edition, count in sorted(shares.items())},
        'seed': seed,
    }


def list_books(db, data):
    scope = pick(data, ('scope',))
    if scope is not None:
        scope = intake.identifier(scope, 'scope')
    limit = intake.integer(pick(data, ('limit',), 50), 'limit', 1, 200)
    after = pick(data, ('after', 'after_book', 'after_id'))
    sql = ('SELECT book_id,generation,scope,status,created_at,updated_at,parameters '
           'FROM spot_book WHERE 1=1')
    params = []
    if scope is not None:
        sql += ' AND scope=?'
        params.append(scope)
    if after:
        intake.identifier(str(after), 'after')
        sql += ' AND book_id>? '
        params.append(str(after))
    sql += ' ORDER BY book_id LIMIT ?'
    params.append(limit + 1)
    rows = db.execute(sql, params).fetchall()
    selected = rows[:limit]
    books = []
    for row in selected:
        params_blob = json.loads(row['parameters'])
        books.append({'book': row['book_id'], 'book_id': row['book_id'],
                      'generation': row['generation'], 'scope': row['scope'],
                      'status': row['status'], 'created_at': row['created_at'],
                      'updated_at': row['updated_at'],
                      'signature_count': params_blob['signature_count'],
                      'entries_per_signature': params_blob['entries_per_signature'],
                      'appearances_per_word': params_blob['appearances_per_word']})
    return {'books': books, 'booklets': books, 'count': len(books),
            'next_after': selected[-1]['book_id'] if len(rows) > limit else None}


# Action aliases map every vocabulary used by the workshop brief to one impl.
def open_action(db, data):
    return open_book(db, data)


def read_action(db, data):
    return read_book(db, data)


def plan_action(db, data):
    """Non-persisting arrangement preview: returns the plan or the infeasibility."""
    generation_value = pick(data, ('generation', 'version'))
    generation = projection.generation(db, generation_value)
    scope = pick(data, ('scope',))
    if scope is not None:
        scope = intake.identifier(scope, 'scope')
    words = _pinned_word_records(db, generation, scope)
    word_ids = [word['id'] for word in words]
    params = normalize_open_params(data, word_ids)
    editions = {word['id']: word['edition'] for word in words}
    result = solve_arrangement(word_ids, editions, params)
    if not result['feasible']:
        return {'feasible': False, 'issued': False, 'generation': generation,
                'scope': scope, 'parameters': params, **result}
    return {'feasible': True, 'issued': False, 'persisted': False,
            'generation': generation, 'scope': scope, 'parameters': params,
            'word_count': len(words),
            'words': [{'id': w['id'], 'edition': w['edition'],
                       'source_revision': w['source_revision']} for w in words],
            'signatures': result['signatures'],
            'volume_fetches': result['metrics']['volume_fetches'],
            'reunions': result['metrics']['reunions'],
            'reunion_pairs': result['metrics']['reunion_pairs'],
            'optimization': {'policy': result['policy'],
                             'pareto_frontier': result['frontier'],
                             'exhaustive': result['exhaustive']}}


# Semantic function aliases for direct module callers and alternate import styles.
open_spot_check_book = open_book
read_spot_check_book = read_book
read_spot_check_signature = read_signature
submit_spot_check_verdict = submit_verdict
spot_check_progress = progress
draw_spot_word = draw
list_spot_check_books = list_books
plan_spot_check_book = plan_action
