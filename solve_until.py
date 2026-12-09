"""solve_until: a wall-clock limit for PySAT solvers that cannot be interrupted.

Why: PySAT's CaDiCaL classes (Cadical103/153/195/300) raise NotImplementedError from interrupt(), so the usual
`Timer(TL, S.interrupt)` cap never fires: the error is raised in the timer thread and the solve runs on with no
limit. Conflict budgets do work. solve_until calls S.conf_budget(n) and S.solve_limited() in a loop until the
solver answers or the deadline passes. It is the same solver object throughout, so learned clauses, scores and
phases carry over from one chunk to the next: one long search that looks at the clock every `chunk` conflicts.

    from solve_until import solve_until     # standard library only: copy this file next to your script, or put
                                             # the satq folder on sys.path
    r = solve_until(S, 600)      # True = SAT (S.get_model()), False = UNSAT (S.get_core()), None = time is up

The clock is only read between chunks, so a call can end later than its deadline by up to one chunk. Once the
conflict rate is known, the last chunk is shrunk to fit the time left, so the overrun is usually small; but one
chunk of a hard CNF can take seconds, and work outside conflicts (preprocessing at the start of a call, for
example) has no limit at all. For a hard limit on a whole process, run it under `satq run --cap`.
Any object with conf_budget(), solve_limited() and, optionally, accum_stats() works the same way.

Tested (tests/test_solve_until.py, PySAT 1.9.dev25 and 1.9.dev26): Cadical103, Cadical153, Cadical195, Cadical300,
Glucose3, Glucose4, Glucose42, Gluecard3, Gluecard4, MapleChrono, MapleCM, Maplesat, Mergesat3, Minicard,
Minisat22, MinisatEP, Ergo, both as pysat.solvers.Solver(name=...) and as the classes themselves. Lingeling (no conflict
budgets) and Kissat404 (not incremental: a second solve call aborts the whole Python process) are refused with
SolveUntilUnsupported.
"""
import math
import os
import sys
import time

__all__ = ['solve_until', 'SolveUntilUnsupported', 'stderr_heartbeat']

_NON_INCREMENTAL = ('kissat',)      # class-name prefixes: one solve call per object, then a fatal abort
_HANDLES = ('cadical', 'glucose', 'gluecard', 'lingeling', 'maplesat', 'maplechrono', 'maplecm', 'mergesat',
            'minicard', 'minisat', 'ergo', 'kissat')   # attributes PySAT backends set to None in delete()
_MIN_CHUNK = 1000                   # the shrunk last chunk is never smaller than this
_STALL_CHUNKS = 3                   # this many "unknown" answers in a row without a conflict: not searching
_TOUCH_EVERY = 5.0                  # LANE_HEARTBEAT is touched when a call starts or ends, at most this often
_hb_state = {'last': None, 'path': None, 'warned': False}


class SolveUntilUnsupported(NotImplementedError):
    """This solver cannot be run in conflict-budget chunks."""


def _utc():
    return time.strftime('%Y-%m-%dT%H:%M:%SZ', time.gmtime())


def _conflicts(S):
    """Conflicts so far (all calls), from S.accum_stats(), or None when the solver does not report them."""
    try:
        st = S.accum_stats()
        return int(st['conflicts']) if st and 'conflicts' in st else None
    except Exception:
        return None


def _deleted(b):
    hs = [h for h in _HANDLES if hasattr(b, h)]
    return bool(hs) and all(getattr(b, h) is None for h in hs)


def _dur(s):
    s = int(s)
    return '%d:%02d:%02d' % (s // 3600, s // 60 % 60, s % 60)


def _touch_lane_heartbeat(force=False):
    """Touch the file named by LANE_HEARTBEAT, if any (at most every _TOUCH_EVERY seconds unless forced)."""
    path = os.environ.get('LANE_HEARTBEAT')
    if not path:
        return
    now = time.monotonic()
    if not force and path == _hb_state['path'] and now - _hb_state['last'] < _TOUCH_EVERY:
        return
    _hb_state['last'], _hb_state['path'] = now, path
    try:
        if os.path.exists(path):
            os.utime(path, None)
        else:
            open(path, 'a').close()
    except OSError as e:
        if not _hb_state['warned']:
            _hb_state['warned'] = True
            sys.stderr.write('solve_until: cannot touch LANE_HEARTBEAT %s: %s\n' % (path, e))


def stderr_heartbeat(info):
    """The default heartbeat: one line to stderr, e.g.
    2026-12-05T01:40:00Z solve_until[Cadical195]: 0:01:00 elapsed, 0:09:00 left, 42 chunks, 4200000 conflicts"""
    left = 'no deadline' if info['remaining_s'] is None else _dur(info['remaining_s']) + ' left'
    sys.stderr.write('%s solve_until[%s]: %s elapsed, %s, %d chunks, %s conflicts\n' % (
        _utc(), info['solver'], _dur(info['elapsed_s']), left, info['chunks'],
        '?' if info['conflicts'] is None else info['conflicts']))
    sys.stderr.flush()


def solve_until(S, deadline_s, chunk=100000, heartbeat_every=60, on_heartbeat=None, assumptions=(), stats=None):
    """Solve with S until it answers or `deadline_s` seconds have passed.

    S                a pysat.solvers.Solver, or a backend such as pysat.solvers.Cadical195, holding the formula.
    deadline_s       seconds from now (int or float). None: no deadline (chunks and heartbeats only).
                     0 or less: returns None at once, without calling the solver.
    chunk            conflicts per solve_limited() call (default 100000). Smaller chunks follow the deadline more
                     closely, but each call starts again from the root of the search (learned clauses and scores
                     are kept), so they restart the search more often.
    heartbeat_every  seconds between heartbeats (checked after each chunk). None or 0: no heartbeats.
    on_heartbeat     callable(info) for each heartbeat; default stderr_heartbeat (one line to stderr). info is a
                     dict: solver, elapsed_s, remaining_s (None without a deadline), chunks, conflicts (this call,
                     None if the solver does not count them), max_chunk_s. If the callable returns False the
                     solve stops and solve_until returns None (e.g. to honour a stop file).
                     Heartbeats happen between chunks: none can run while one chunk is being solved.
                     If the environment variable LANE_HEARTBEAT names a file (`satq run --heartbeat FILE` sets
                     it), that file is touched at every heartbeat, and when each call starts and returns (at most
                     every 5 s), so a loop of short solves keeps it fresh too (for `lanereg reap --stale`).
    assumptions      assumption literals, passed to every solve_limited() call.
    stats            optional dict; on return it holds the info fields above plus 'result'.

    Returns True (SAT), False (UNSAT under the assumptions) or None (deadline reached, or stopped by on_heartbeat).
    Raises SolveUntilUnsupported for solvers without conflict budgets or without incremental solving, and
    RuntimeError if the solver keeps answering "unknown" without any conflicts (an exhausted dec_budget or
    prop_budget, for example), instead of spinning until the deadline.
    On return the conflict budget is switched off (conf_budget(-1)), so later solve_limited() calls are unlimited.
    """
    chunk = int(chunk)
    if chunk < 1:
        raise ValueError('solve_until: chunk must be a positive number of conflicts, not %r' % chunk)
    if deadline_s is not None:
        deadline_s = float(deadline_s)
        if math.isnan(deadline_s):
            raise ValueError('solve_until: deadline_s is NaN')
        if math.isinf(deadline_s) and deadline_s > 0:
            deadline_s = None
    b = getattr(S, 'solver', S)          # pysat.solvers.Solver keeps the backend in .solver
    if b is None or _deleted(b):
        raise ValueError('solve_until: this solver has been deleted')
    name = type(b).__name__
    if name.lower().startswith(_NON_INCREMENTAL):
        raise SolveUntilUnsupported(
            'solve_until: %s is not incremental: PySAT cannot call it twice (Kissat aborts the whole process), '
            'so it cannot be solved in chunks. Use a CaDiCaL class (e.g. Cadical195), or one plain solve() under '
            '"satq run --cap".' % name)
    if not callable(getattr(S, 'conf_budget', None)) or not callable(getattr(S, 'solve_limited', None)):
        raise SolveUntilUnsupported('solve_until: %s has no conf_budget()/solve_limited()' % name)

    asm = list(assumptions)
    t0 = time.monotonic()
    end = None if deadline_s is None else t0 + deadline_s
    hb_every = float(heartbeat_every or 0)
    callback = stderr_heartbeat if on_heartbeat is None else on_heartbeat
    c_start = c_prev = _conflicts(S)
    info = {'solver': name, 'elapsed_s': 0.0, 'remaining_s': None if end is None else max(0.0, end - t0),
            'chunks': 0, 'conflicts': None if c_start is None else 0, 'max_chunk_s': 0.0}

    def refresh(now):
        info['elapsed_s'] = round(now - t0, 3)
        info['remaining_s'] = None if end is None else round(max(0.0, end - now), 3)
        c = _conflicts(S)
        info['conflicts'] = None if c is None or c_start is None else c - c_start

    r = None
    rate = None          # conflicts per second, measured on the last full chunk
    stalls = 0
    last_hb = t0
    _touch_lane_heartbeat()
    try:
        while True:
            now = time.monotonic()
            if end is not None and now >= end:
                r = None
                break
            budget = chunk
            if end is not None and rate:
                budget = max(min(chunk, _MIN_CHUNK), min(chunk, int(rate * (end - now)) + 1))
            try:
                S.conf_budget(budget)
                a = time.monotonic()
                r = S.solve_limited(assumptions=asm)
            except NotImplementedError as e:
                raise SolveUntilUnsupported('solve_until: %s cannot do budgeted solve_limited() calls: %s'
                                            % (name, e)) from e
            z = time.monotonic()
            info['chunks'] += 1
            info['max_chunk_s'] = round(max(info['max_chunk_s'], z - a), 3)
            if r is not None:
                break
            c = _conflicts(S)
            if c is not None and c_prev is not None:
                stalls = stalls + 1 if c == c_prev else 0
                if stalls >= _STALL_CHUNKS:
                    raise RuntimeError(
                        'solve_until: %s answered "unknown" %d times in a row without a single conflict: it is not '
                        'searching (an exhausted dec_budget/prop_budget?)' % (name, stalls))
                if z > a and c > c_prev:
                    rate = (c - c_prev) / (z - a)
            elif z > a:
                rate = budget / (z - a)
            c_prev = c
            if hb_every > 0 and z - last_hb >= hb_every:
                last_hb = z
                refresh(z)
                _touch_lane_heartbeat(force=True)
                if callback(dict(info)) is False:
                    r = None
                    break
    finally:
        try:
            S.conf_budget(-1)           # PySAT: 0 or -1 switches the budget off
        except Exception:
            pass
        _touch_lane_heartbeat()
        refresh(time.monotonic())
        if stats is not None:
            stats.update(info)
            stats['result'] = r
    return r
