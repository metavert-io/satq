"""solve_until on a pigeonhole formula: a solve that would run far longer than its deadline stops on time.

Needs PySAT (pip install python-sat). Arguments: holes (default 12, i.e. PHP(13,12)), deadline in seconds (5) and a
PySAT solver name (cadical195):

    python3 examples/php_until.py
    python3 examples/php_until.py 9 2 minisat22

Under satq, with a heartbeat file that `lanereg reap --stale` can watch (solve_until touches it):

    satq run --lane demo --mem-gb 1 --cap 60 --heartbeat "$PWD/php.hb" -- python3 examples/php_until.py
"""
import os
import sys
import time

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.realpath(__file__))))
from solve_until import solve_until  # noqa: E402


def main(argv):
    try:
        from pysat.solvers import Solver
        from pysat.examples.genhard import PHP
    except ImportError:
        sys.stderr.write('this example needs PySAT: pip install python-sat\n')
        return 2
    holes = int(argv[1]) if len(argv) > 1 else 12
    deadline = float(argv[2]) if len(argv) > 2 else 5.0
    name = argv[3] if len(argv) > 3 else 'cadical195'
    S = Solver(name=name, bootstrap_with=PHP(nof_holes=holes).clauses)
    st = {}
    t = time.monotonic()
    r = solve_until(S, deadline, heartbeat_every=1, stats=st)     # one heartbeat line per second to stderr
    elapsed = time.monotonic() - t
    S.delete()
    print('%s on PHP(%d,%d): %s after %.2f s (deadline %g s): %d chunks, %s conflicts, longest chunk %.2f s' % (
        name, holes + 1, holes, {True: 'SAT', False: 'UNSAT', None: 'time is up'}[r], elapsed, deadline,
        st['chunks'], st['conflicts'], st['max_chunk_s']))
    return 0


if __name__ == '__main__':
    sys.exit(main(sys.argv))
