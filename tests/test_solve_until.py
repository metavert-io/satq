"""Tests for solve_until.py.

TestWithStandIn needs nothing but Python: a stand-in solver that "searches" at a fixed rate of conflicts. The other
classes run real solvers through PySAT (pip install python-sat) and are skipped when it is not installed; solvers
that the installed PySAT does not have are skipped one by one.

    python3 -I tests/test_solve_until.py -v
"""
import contextlib
import io
import os
import sys
import tempfile
import time
import unittest

HERE = os.path.dirname(os.path.realpath(__file__))
sys.path.insert(0, os.path.dirname(HERE))
from solve_until import solve_until, SolveUntilUnsupported, stderr_heartbeat  # noqa: E402

try:
    from pysat.solvers import Solver
    from pysat.examples.genhard import PHP
    HAVE_PYSAT = True
except ImportError:
    HAVE_PYSAT = False

SUPPORTED = ['cadical103', 'cadical153', 'cadical195', 'cadical300', 'glucose3', 'glucose4', 'glucose42',
             'gluecard3', 'gluecard4', 'maplechrono', 'maplecm', 'maplesat', 'mergesat3', 'minicard', 'minisat22',
             'minisatep', 'ergo']
EASY_SAT = [[1, 2], [-1, 2], [1, -2], [3, -2, -1]]
SLACK = 0.5     # seconds of Python overhead allowed on top of "deadline + one chunk"


# ---- a stand-in solver ---------------------------------------------------------------------------------------------

class StandIn(object):
    """The part of PySAT's solver interface that solve_until uses. It answers `answer` once `need` conflicts have been
    spent in all (None: never), spending `rate` conflicts per second while it runs. stall=True: it stops counting
    conflicts (like a MiniSat-style solver with an exhausted propagation budget)."""

    def __init__(self, need=None, answer=True, rate=100000.0, stall=False, stats=True):
        self.need, self.answer, self.rate, self.stall, self.stats = need, answer, rate, stall, stats
        self.conflicts, self.budget, self.budgets, self.assumptions = 0, -1, [], []

    def conf_budget(self, n):
        self.budget = n
        self.budgets.append(n)

    def solve_limited(self, assumptions=(), expect_interrupt=False):
        self.assumptions.append(list(assumptions))
        if self.stall:
            return None
        n = self.budget if self.budget and self.budget > 0 else float('inf')
        left = None if self.need is None else self.need - self.conflicts
        if left is not None and left <= n:
            time.sleep(left / self.rate)
            self.conflicts = self.need
            return self.answer
        if n == float('inf'):
            raise AssertionError('an unlimited call on a stand-in that never answers')
        time.sleep(n / self.rate)
        self.conflicts += n
        return None

    def accum_stats(self):
        if not self.stats:
            raise RuntimeError('no statistics')
        return {'conflicts': self.conflicts}


class Kissat404(StandIn):
    """Named like PySAT's Kissat backend, which can only solve once."""


class Wrapper(object):
    """Like pysat.solvers.Solver: the backend is in .solver and the calls are passed on."""

    def __init__(self, backend):
        self.solver = backend

    def conf_budget(self, n):
        return self.solver.conf_budget(n)

    def solve_limited(self, assumptions=(), expect_interrupt=False):
        return self.solver.solve_limited(assumptions=assumptions)

    def accum_stats(self):
        return self.solver.accum_stats()


class TestWithStandIn(unittest.TestCase):
    def test_answers_in_chunks_with_the_same_assumptions(self):
        S = StandIn(need=5500, answer=False)
        st = {}
        self.assertIs(solve_until(S, 30, chunk=1000, assumptions=[-3, 4], heartbeat_every=None, stats=st), False)
        self.assertEqual((st['chunks'], st['conflicts'], st['result']), (6, 5500, False))
        self.assertEqual(S.assumptions, [[-3, 4]] * 6)
        self.assertEqual(S.budgets[-1], -1)                 # the budget is switched off on return
        self.assertIs(solve_until(Wrapper(StandIn(need=10)), 30, heartbeat_every=None), True)

    def test_deadline_with_a_shrinking_last_chunk(self):
        S = StandIn(rate=100000.0)                          # 1 s per full chunk of 100000 conflicts
        st = {}
        t = time.monotonic()
        r = solve_until(S, 2.5, heartbeat_every=None, stats=st)
        el = time.monotonic() - t
        print('    stand-in, 2.5 s deadline: stopped after %.2fs, %d chunks, budgets %s' % (el, st['chunks'],
                                                                                         S.budgets[:-1]),
              file=sys.stderr)
        self.assertIsNone(r)
        self.assertGreaterEqual(el, 2.5)
        self.assertLess(el, 2.5 + 0.5)                      # the last chunk was cut to the time left
        self.assertLess(min(S.budgets[:-1]), 100000)

    def test_deadline_zero_infinite_and_nan(self):
        S = StandIn(need=10)
        st = {}
        self.assertIsNone(solve_until(S, 0, stats=st))
        self.assertEqual((st['chunks'], S.assumptions), (0, []))
        self.assertIsNone(solve_until(S, -5))
        self.assertIsNone(solve_until(S, float('-inf')))
        self.assertIs(solve_until(S, None, heartbeat_every=None), True)
        self.assertIs(solve_until(StandIn(need=10), float('inf'), heartbeat_every=None), True)
        with self.assertRaises(ValueError):
            solve_until(S, float('nan'))
        with self.assertRaises(ValueError):
            solve_until(S, 5, chunk=0)

    def test_heartbeats_and_stopping_from_one(self):
        beats = []
        S = StandIn(rate=1000000.0)
        r = solve_until(S, 1.5, chunk=20000, heartbeat_every=0.3, on_heartbeat=beats.append)
        self.assertIsNone(r)
        self.assertGreaterEqual(len(beats), 3)
        for b in beats:
            self.assertEqual(set(b), {'solver', 'elapsed_s', 'remaining_s', 'chunks', 'conflicts', 'max_chunk_s'})
            self.assertEqual(b['solver'], 'StandIn')
        t = time.monotonic()
        self.assertIsNone(solve_until(StandIn(rate=1000000.0), 30, chunk=20000, heartbeat_every=0.2,
                                      on_heartbeat=lambda info: False))
        self.assertLess(time.monotonic() - t, 2)

    def test_default_heartbeat_line_and_lane_heartbeat_file(self):
        with tempfile.TemporaryDirectory() as d:
            hb = os.path.join(d, 'hb')
            os.environ['LANE_HEARTBEAT'] = hb
            err = io.StringIO()
            try:
                with contextlib.redirect_stderr(err):
                    self.assertIsNone(solve_until(StandIn(rate=1000000.0), 1.2, chunk=20000, heartbeat_every=0.5))
                    stderr_heartbeat({'solver': 'X', 'elapsed_s': 61, 'remaining_s': None, 'chunks': 2,
                                      'conflicts': None})
            finally:
                del os.environ['LANE_HEARTBEAT']
            lines = err.getvalue().splitlines()
            self.assertRegex(lines[0], r'^\d{4}-\d\d-\d\dT\d\d:\d\d:\d\dZ solve_until\[StandIn\]: \d+:\d\d:\d\d '
                                       r'elapsed, \d+:\d\d:\d\d left, \d+ chunks, \d+ conflicts$')
            self.assertTrue(lines[-1].endswith('solve_until[X]: 0:01:01 elapsed, no deadline, 2 chunks, ? conflicts'))
            self.assertTrue(os.path.exists(hb))

    def test_short_solves_keep_the_lane_heartbeat_fresh(self):
        with tempfile.TemporaryDirectory() as d:
            hb = os.path.join(d, 'hb')
            open(hb, 'w').close()
            old = time.time() - 7200
            os.utime(hb, (old, old))
            os.environ['LANE_HEARTBEAT'] = hb
            try:
                for _ in range(3):
                    self.assertIs(solve_until(StandIn(need=100), 30, heartbeat_every=60), True)
            finally:
                del os.environ['LANE_HEARTBEAT']
            self.assertGreater(os.path.getmtime(hb), time.time() - 60)

    def test_refusals_and_stalls(self):
        with self.assertRaises(SolveUntilUnsupported) as cm:
            solve_until(Kissat404(need=10), 5)
        self.assertIn('not incremental', str(cm.exception))
        with self.assertRaises(SolveUntilUnsupported):
            solve_until(Wrapper(Kissat404(need=10)), 5)
        with self.assertRaises(SolveUntilUnsupported):
            solve_until(object(), 5)                        # no conf_budget() / solve_limited()

        class NoBudgets(StandIn):
            def solve_limited(self, assumptions=(), expect_interrupt=False):
                raise NotImplementedError('budgets are not supported')
        with self.assertRaises(SolveUntilUnsupported):
            solve_until(NoBudgets(), 5)

        class Deleted(StandIn):
            minisat = None                                  # how a deleted PySAT backend looks
        with self.assertRaises(ValueError):
            solve_until(Deleted(), 5)
        t = time.monotonic()
        with self.assertRaises(RuntimeError):
            solve_until(StandIn(stall=True), 30, heartbeat_every=None)
        self.assertLess(time.monotonic() - t, 2)

    def test_without_conflict_statistics(self):
        st = {}
        self.assertIsNone(solve_until(StandIn(rate=100000.0, stats=False), 1.0, chunk=20000, heartbeat_every=None,
                                      stats=st))
        self.assertIsNone(st['conflicts'])
        self.assertGreater(st['chunks'], 1)


# ---- real solvers, through PySAT -----------------------------------------------------------------------------------

def php(holes):
    return PHP(nof_holes=holes).clauses


def available(name):
    try:
        Solver(name=name).delete()
        return True
    except Exception:
        return False


def backend_class(name):
    s = Solver(name=name)
    cls = type(s.solver)
    s.delete()
    return cls


def satisfies(model, clauses):
    m = set(model)
    return all(any(l in m for l in c) for c in clauses)


def solvers():
    return [n for n in SUPPORTED if available(n)]


def need(name):
    if not available(name):
        raise unittest.SkipTest('no %s in this PySAT' % name)


@unittest.skipUnless(HAVE_PYSAT, 'PySAT is not installed (pip install python-sat)')
class TestAnswers(unittest.TestCase):
    def test_easy_sat_and_unsat_every_solver(self):
        names = solvers()
        print('    solvers in this PySAT: %s' % ' '.join(names), file=sys.stderr)
        self.assertIn('minisat22', names)
        for name in names:
            for make in (lambda cl: Solver(name=name, bootstrap_with=cl), lambda cl: backend_class(name)(bootstrap_with=cl)):
                with self.subTest(solver=name):
                    S = make(EASY_SAT)
                    self.assertIs(solve_until(S, 30, heartbeat_every=None), True)
                    self.assertTrue(satisfies(S.get_model(), EASY_SAT))
                    S.delete()
                    S = make(php(3))     # PHP(4,3): unsatisfiable, easy
                    self.assertIs(solve_until(S, 30, heartbeat_every=None), False)
                    S.delete()

    def test_assumptions_and_core(self):
        for name in [n for n in ('cadical195', 'cadical153', 'minisat22') if available(n)]:
            with self.subTest(solver=name):
                S = Solver(name=name, bootstrap_with=[[1, 2], [3]])
                self.assertIs(solve_until(S, 30, assumptions=[-1, -2], heartbeat_every=None), False)
                core = S.get_core()
                self.assertTrue(core and set(core) <= {-1, -2}, core)
                self.assertIs(solve_until(S, 30, assumptions=[-1], heartbeat_every=None), True)
                self.assertIn(2, S.get_model())
                S.delete()


@unittest.skipUnless(HAVE_PYSAT, 'PySAT is not installed (pip install python-sat)')
class TestDeadline(unittest.TestCase):
    def check_hard(self, name, holes, deadline, **kw):
        S = Solver(name=name, bootstrap_with=php(holes))
        st = {}
        beats = []
        t = time.monotonic()
        r = solve_until(S, deadline, stats=st, on_heartbeat=beats.append, **kw)
        el = time.monotonic() - t
        S.delete()
        print('    %s PHP(%d,%d) deadline %.1fs: result %s after %.2fs, %d chunks, max chunk %.3fs, %s conflicts, '
              '%d heartbeats' % (name, holes + 1, holes, deadline, r, el, st['chunks'], st['max_chunk_s'],
                                 st['conflicts'], len(beats)), file=sys.stderr)
        self.assertLessEqual(el, deadline + st['max_chunk_s'] + SLACK)
        return r, el, st, beats

    # Heartbeats every 0.5 s, not 1 s: they fire only between chunks, so with 1 s a first chunk just under 1 s and
    # a second one over 1 s would leave room for only one heartbeat in 3 s on a slower or busier machine.
    def test_php_12_11_minisat_3s(self):
        # MiniSat refutes PHP(10,9) after about 1.03 million conflicts, under 3 s on a fast Mac; PHP(12,11) stays
        # unsolved for well over 30 s.
        need('minisat22')
        r, el, st, beats = self.check_hard('minisat22', 11, 3.0, heartbeat_every=0.5)
        self.assertIsNone(r)
        self.assertGreaterEqual(el, 3.0)
        self.assertGreaterEqual(len(beats), 2)
        self.assertEqual(st['result'], None)
        for b in beats:
            self.assertEqual(set(b), {'solver', 'elapsed_s', 'remaining_s', 'chunks', 'conflicts', 'max_chunk_s'})

    def test_php_12_11_cadical_3s(self):
        # CaDiCaL 1.9.5 refutes PHP(10,9) in about 2 s, so the "hard" case for CaDiCaL is PHP(12,11).
        for name in [n for n in ('cadical195', 'cadical153') if available(n)]:
            with self.subTest(solver=name):
                r, el, st, beats = self.check_hard(name, 11, 3.0, heartbeat_every=0.5)
                self.assertIsNone(r)
                self.assertGreaterEqual(len(beats), 2)
                self.assertGreater(st['conflicts'], 0)

    def test_every_solver_stops_1s(self):
        for name in solvers():
            with self.subTest(solver=name):
                r, el, st, beats = self.check_hard(name, 11, 1.0, chunk=2000, heartbeat_every=None)
                self.assertIn(r, (None, False))

    def test_deadline_zero_and_none(self):
        need('cadical195')
        S = Solver(name='cadical195', bootstrap_with=php(11))
        st = {}
        self.assertIsNone(solve_until(S, 0, stats=st))
        self.assertEqual(st['chunks'], 0)
        S.delete()
        S = Solver(name='cadical195', bootstrap_with=php(3))
        self.assertIs(solve_until(S, None, chunk=10, heartbeat_every=None), False)   # no deadline: runs to the end
        S.delete()
        S = Solver(name='cadical195', bootstrap_with=php(3))
        self.assertIs(solve_until(S, float('inf'), chunk=10, heartbeat_every=None), False)   # inf = no deadline
        self.assertIsNone(solve_until(S, float('-inf')))
        with self.assertRaises(ValueError):
            solve_until(S, float('nan'))
        S.delete()

    def test_heartbeat_can_stop(self):
        need('cadical195')
        S = Solver(name='cadical195', bootstrap_with=php(11))
        t = time.monotonic()
        st = {}
        r = solve_until(S, 30, heartbeat_every=0.5, on_heartbeat=lambda info: False, stats=st)
        self.assertIsNone(r)
        self.assertLess(time.monotonic() - t, 5)
        S.delete()

    def test_default_heartbeat_and_lane_heartbeat_file(self):
        need('cadical195')
        with tempfile.TemporaryDirectory() as d:
            hb = os.path.join(d, 'hb')
            os.environ['LANE_HEARTBEAT'] = hb
            err = io.StringIO()
            try:
                with contextlib.redirect_stderr(err):
                    S = Solver(name='cadical195', bootstrap_with=php(11))
                    t = time.time()
                    self.assertIsNone(solve_until(S, 2.5, heartbeat_every=1))
                    S.delete()
            finally:
                del os.environ['LANE_HEARTBEAT']
            lines = [l for l in err.getvalue().splitlines() if 'solve_until[Cadical195]' in l]
            print('    default heartbeat line: %s' % (lines[:1],), file=sys.stderr)
            self.assertGreaterEqual(len(lines), 1)
            self.assertRegex(lines[0], r'^\d{4}-\d\d-\d\dT\d\d:\d\d:\d\dZ solve_until\[Cadical195\]: \d+:\d\d:\d\d '
                                       r'elapsed, \d+:\d\d:\d\d left, \d+ chunks, \d+ conflicts$')
            self.assertTrue(os.path.exists(hb))
            self.assertGreaterEqual(os.path.getmtime(hb), t - 1)

    def test_short_solves_keep_lane_heartbeat_fresh(self):
        # each call finishes long before a heartbeat is due; the file is still touched when calls start and end
        need('cadical195')
        with tempfile.TemporaryDirectory() as d:
            hb = os.path.join(d, 'hb')
            open(hb, 'w').close()
            old = time.time() - 7200
            os.utime(hb, (old, old))
            os.environ['LANE_HEARTBEAT'] = hb
            try:
                for _ in range(3):
                    S = Solver(name='cadical195', bootstrap_with=php(3))
                    self.assertIs(solve_until(S, 30, heartbeat_every=60), False)
                    S.delete()
            finally:
                del os.environ['LANE_HEARTBEAT']
            self.assertGreater(os.path.getmtime(hb), time.time() - 60)

    def test_budget_switched_off_afterwards(self):
        # PHP(12,11) with an escape literal e in every clause: hard under the assumption -e, trivial under e.
        # MiniSat-style budgets persist between calls, so a stale budget would make the second call return None.
        for name in [n for n in ('minisat22', 'glucose4', 'cadical195') if available(n)]:
            with self.subTest(solver=name):
                cl = php(11)
                e = max(abs(l) for c in cl for l in c) + 1
                S = Solver(name=name, bootstrap_with=[c + [e] for c in cl])
                self.assertIsNone(solve_until(S, 1.0, assumptions=[-e], heartbeat_every=None))
                self.assertIs(S.solve_limited(assumptions=[e]), True)
                S.delete()


@unittest.skipUnless(HAVE_PYSAT, 'PySAT is not installed (pip install python-sat)')
class TestRefusals(unittest.TestCase):
    def test_lingeling_refused(self):
        if not available('lingeling'):
            self.skipTest('no Lingeling in this PySAT')
        S = Solver(name='lingeling', bootstrap_with=EASY_SAT)
        with self.assertRaises(SolveUntilUnsupported) as cm:
            solve_until(S, 5)
        print('    lingeling: %s' % cm.exception, file=sys.stderr)
        S.delete()

    def test_kissat_refused_without_crashing(self):
        if not available('kissat404'):
            self.skipTest('no Kissat in this PySAT')
        S = Solver(name='kissat404', bootstrap_with=EASY_SAT)
        with self.assertRaises(SolveUntilUnsupported) as cm:
            solve_until(S, 5)
        self.assertIn('not incremental', str(cm.exception))
        S.delete()
        K = backend_class('kissat404')(bootstrap_with=EASY_SAT)
        with self.assertRaises(SolveUntilUnsupported):
            solve_until(K, 5)
        K.delete()

    def test_deleted_solver(self):
        for name in [n for n in ('cadical195', 'minisat22') if available(n)]:
            S = Solver(name=name, bootstrap_with=EASY_SAT)
            S.delete()
            with self.assertRaises(ValueError):
                solve_until(S, 5)
            B = backend_class(name)(bootstrap_with=EASY_SAT)
            B.delete()
            with self.assertRaises(ValueError):
                solve_until(B, 5)

    def test_stall_raises_instead_of_spinning(self):
        need('minisat22')
        S = Solver(name='minisat22', bootstrap_with=php(11))
        S.prop_budget(1)                 # a stale propagation budget: every call returns None at once
        t = time.monotonic()
        with self.assertRaises(RuntimeError):
            solve_until(S, 30, heartbeat_every=None)
        self.assertLess(time.monotonic() - t, 5)
        S.delete()


if __name__ == '__main__':
    unittest.main()
