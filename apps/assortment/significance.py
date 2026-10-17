"""Core significance of the assortment matrix.

What the field means
--------------------
The calculation answers one question: which articles are needed to cover the target
share of demand, at one target. The reader needs a second answer: of those, which are
the CORE - carrying demand on their own - and which are interchangeable, present only
to close the last few points of coverage.

The measure is the LOWEST target at which an article is still in the matrix. Re-run the
same CP-SAT model at twelve targets, 40 to 95, and record where each article first
becomes unnecessary:

    present down to 40%  -> core, the solver needs it early and by itself   -> green
    only present at 95%  -> interchangeable, needed only to close the gap  -> red

Lower entry means more important. A low threshold can only happen if the article
covers a substantial slice of demand by itself; reaching a high threshold needs many
articles together, so each contributes little and any of them could be swapped.

Note that an article appearing in a single-SKU order is NOT automatically in the
matrix - that depends on the rest of the order and on the total value the article
carries elsewhere. Measured on the distribution channels, articles with only one or
two single-SKU orders reach the matrix about a third of the time.

How it is produced
------------------
`compute_significance` runs inside the main calculation, on the order data the task
has already built, so the twelve passes add no queries and no second walk over the
sales rows. It is deliberately fed the same inputs the calculation used - same
channels, same grouping by business line, same exclusion of inactive and discontinued
articles, same criterion weighting - so the thresholds describe the matrix that was
actually produced rather than a different one.

The targets are walked ASCENDING and the entry kept as a minimum. Walking them
downwards made the 95% pass claim every article first and left all lower targets at
zero, which is a flat, meaningless field.
"""
from __future__ import annotations

import logging
from collections import defaultdict

logger = logging.getLogger(__name__)

# Twelve passes, 40 up to 95. Ascending order, minimum wins - see the module docstring.
SIGNIFICANCE_TARGETS = [40, 45, 50, 55, 60, 65, 70, 75, 80, 85, 90, 95]


def _cpsat_solve(orders, skus, total_value, target_frac, timeout=120):
    """CP-SAT: minimise SKU count while covering >= target_frac of total_value.

    A private copy of the calculation's solver rather than an import, so the two can
    never drift into each other through a shared signature, and so a change to the
    calculation's calling convention cannot silently move these numbers.
    """
    import math
    from ortools.sat.python import cp_model

    model = cp_model.CpModel()
    x = {s: model.NewBoolVar(f'x{s}') for s in skus}
    y = {o['id']: model.NewBoolVar(f'y{o["id"]}') for o in orders}

    for order in orders:
        for sku in order['skus']:
            model.Add(y[order['id']] <= x[sku])

    target_value = math.ceil(target_frac * float(total_value) - 1e-7)
    # Scale values to keep the integer constraint away from float precision trouble.
    scale = 100
    scaled_values = {o['id']: max(1, round(float(o['value']) * scale)) for o in orders}
    model.Add(sum(scaled_values[o['id']] * y[o['id']] for o in orders) >= target_value * scale)
    model.Minimize(sum(x.values()))

    solver = cp_model.CpSolver()
    solver.parameters.max_time_in_seconds = timeout
    solver.parameters.num_search_workers = min(8, __import__('os').cpu_count() or 1)
    solver.parameters.log_search_progress = False

    status = solver.Solve(model)
    if status not in (cp_model.OPTIMAL, cp_model.FEASIBLE):
        raise RuntimeError(f"CP-SAT failed: {solver.StatusName(status)}")

    selected = {s for s in skus if solver.Value(x[s]) == 1}
    fulfilled = {o['id'] for o in orders if solver.Value(y[o['id']]) == 1}
    fulfilled_value = sum(o['value'] for o in orders if o['id'] in fulfilled)
    coverage = float(fulfilled_value) / float(total_value) * 100 if total_value > 0 else 0
    return selected, fulfilled, coverage


def _greedy_fallback(orders, skus, total_value, target_frac):
    """Used when CP-SAT cannot produce a feasible solution at some target.

    Same shape as the fallback in the calculation, so a target that fails there fails
    here for the same reason and the sweep stays comparable with the matrix.
    """
    target_val = target_frac * float(total_value)
    contribution = defaultdict(float)
    for o in orders:
        per = float(o['value']) / len(o['skus']) if o['skus'] else 0
        for s in o['skus']:
            contribution[s] += per
    selected = set()
    covered = 0.0
    for s in sorted(contribution, key=lambda k: -contribution[k]):
        selected.add(s)
        for o in orders:
            if s in o['skus'] and o['skus']:
                covered += float(o['value']) / len(o['skus'])
        if covered >= target_val:
            break
    fulfilled = {o['id'] for o in orders if o['skus'] and o['skus'] <= selected}
    fulfilled_value = sum(o['value'] for o in orders if o['id'] in fulfilled)
    coverage = float(fulfilled_value) / float(total_value) * 100 if total_value > 0 else 0
    return selected, fulfilled, coverage


def compute_significance(bl_inputs, base_target=95, timeout=120, progress=None):
    """Entry threshold per article, from the task's own order data.

    Args:
        bl_inputs: {business_line: {'orders': [...], 'total_value': float, 'skus': set}}
            exactly the inputs the calculation built for that line.
        base_target: the document's own target, stored alongside so the UI can say
            what the thresholds are relative to.
        timeout: per-solve limit in seconds.
        progress: optional callable(line_name, target, sku_count, coverage) for logging.

    Returns:
        {sku_id: lowest_target}, and a per-line/target trace for the run log.
    """
    entry = {}
    trace = []

    for line_name, data in (bl_inputs or {}).items():
        orders = data.get('orders') or []
        skus = list(data.get('skus') or [])
        total_value = float(data.get('total_value') or 0)
        if not orders or not skus or total_value <= 0:
            continue

        for target in SIGNIFICANCE_TARGETS:
            try:
                selected, _fulfilled, coverage = _cpsat_solve(
                    orders, skus, total_value, target / 100.0, timeout=timeout)
            except RuntimeError as exc:
                logger.warning('  %s @ %s%%: %s, greedy fallback', line_name, target, exc)
                selected, _fulfilled, coverage = _greedy_fallback(
                    orders, skus, total_value, target / 100.0)

            # Ascending targets, minimum wins: the lowest target at which the article
            # is still needed is the threshold that means something.
            for sku_id in selected:
                previous = entry.get(sku_id)
                if previous is None or target < previous:
                    entry[sku_id] = target

            trace.append({'line': line_name, 'target': target,
                          'skus': len(selected), 'coverage': round(coverage, 2)})
            if progress:
                progress(line_name, target, len(selected), coverage)

            # Early exit: when the solver has placed every input SKU in the
            # matrix and those SKU already cover the whole period, every higher
            # target is constrained harder, so the optimum cannot shrink back
            # below "all SKU". The entry thresholds are already recorded for the
            # current target; the remaining targets can only repeat the same
            # selection, so the sweep stops here.
            if selected == set(skus) and coverage == 100.0:
                for remaining_target in SIGNIFICANCE_TARGETS[SIGNIFICANCE_TARGETS.index(target) + 1:]:
                    trace.append({'line': line_name, 'target': remaining_target,
                                  'skus': len(skus), 'coverage': 100.0})
                break

        logger.info('  significance: %s scored, %d SKUs', line_name, len(skus))

    return entry, trace


def significance_summary(entry):
    """Distribution of thresholds, for the document header and the run log."""
    from collections import Counter
    dist = Counter(entry.values())
    bands = {'core': 0, 'significant': 0, 'noticeable': 0, 'peripheral': 0}
    for value in entry.values():
        if value <= 50:
            bands['core'] += 1
        elif value <= 70:
            bands['significant'] += 1
        elif value <= 85:
            bands['noticeable'] += 1
        else:
            bands['peripheral'] += 1
    return {'by_target': {str(k): v for k, v in sorted(dist.items())},
            'scored': len(entry), 'bands': bands}
