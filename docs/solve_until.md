# solve_until: a wall-clock limit for PySAT solves

PySAT's CaDiCaL classes (`Cadical103`, `Cadical153`, `Cadical195`, `Cadical300`) raise `NotImplementedError` from
`interrupt()`, so the usual `threading.Timer(TL, S.interrupt)` never fires: the error is raised in the timer thread
and the solve runs on with no limit. Conflict budgets do work. `solve_until` calls `S.conf_budget(n)` and
`S.solve_limited()` in a loop until the solver answers or the deadline passes. It is the same solver object
throughout, so learned clauses, scores and phases carry over from one chunk to the next: one long search that looks
at the clock every `chunk` conflicts.

`solve_until.py` is a single file that needs only the standard library: copy it next to your script, or put the
satq folder on `sys.path`. It does not need satq, but it works with it (see [heartbeats](#heartbeats)). The solvers
come from PySAT: `pip install python-sat`, in a virtual environment as in the README's
[Install](../README.md#install) section. Complete, runnable uses are in the README's
[solve_until](../README.md#solve_until) section, in [examples/php_until.py](../examples/php_until.py) and in the
[worked examples](examples.md).

## API

```python
from solve_until import solve_until, SolveUntilUnsupported, stderr_heartbeat

solve_until(S, deadline_s, chunk=100000, heartbeat_every=60, on_heartbeat=None, assumptions=(), stats=None)
```

| parameter | meaning |
|---|---|
| `S` | a `pysat.solvers.Solver`, or a backend such as `pysat.solvers.Cadical195`, holding the formula; in fact any object with `conf_budget()` and `solve_limited()` (and, optionally, `accum_stats()` returning a dict with `'conflicts'`) |
| `deadline_s` | seconds from now (int or float). `None` or `+inf`: no deadline (chunks and heartbeats only). 0 or less: returns `None` at once, without solving. NaN: `ValueError` |
| `chunk` | conflicts per `solve_limited()` call (default 100,000). Smaller chunks follow the deadline more closely, but each call starts again from the root of the search (learned clauses and scores are kept) |
| `heartbeat_every` | seconds between heartbeats, checked after each chunk (default 60). `None` or 0: no heartbeats |
| `on_heartbeat` | a callable given an info dict at each heartbeat (default: `stderr_heartbeat`, one line to stderr). If it returns `False`, the solve stops and `solve_until` returns `None` |
| `assumptions` | assumption literals, passed to every `solve_limited()` call |
| `stats` | an optional dict; on return it holds the info fields plus `'result'` |

Returns `True` (SAT: read the model with `S.get_model()`), `False` (UNSAT under the assumptions: `S.get_core()`)
or `None` (the deadline passed, or `on_heartbeat` returned `False`).

The info dict (heartbeats and `stats`): `solver` (the backend's class name), `elapsed_s`, `remaining_s` (`None`
without a deadline), `chunks` (calls to `solve_limited()` so far), `conflicts` (in this call; `None` if the solver
does not count them) and `max_chunk_s` (the longest single call).

Raises:

- `SolveUntilUnsupported` (a subclass of `NotImplementedError`) for solvers that cannot be run in budgeted chunks:
  Lingeling (no conflict budgets) and Kissat404 (not incremental: PySAT cannot call it twice, and a second call
  aborts the whole Python process), and any object without `conf_budget()` and `solve_limited()`. Raised before
  anything is solved, except when the solver itself refuses a budgeted call.
- `RuntimeError` if the solver answers "unknown" three times in a row without a single conflict (an exhausted
  `prop_budget` or `dec_budget` on a MiniSat-style solver, for example), instead of spinning until the deadline.
- `ValueError` for a deleted solver, a NaN deadline or a `chunk` below 1.

On return, also after an exception, the conflict budget is switched off (`conf_budget(-1)`), so a later
`solve_limited()` call is unlimited.

## Replacing a Timer cap

A fragment, from a script that already has a solver `S`, a time limit `TL` in seconds, its start time `t0` (from
`time.time()`) and a list of assumption literals `asm`:

```python
# before: never fires on PySAT's CaDiCaL classes (the NotImplementedError is raised in the timer thread)
t = threading.Timer(TL, S.interrupt); t.start()
r = S.solve_limited(expect_interrupt=True)
t.cancel()

# after
r = solve_until(S, TL)                                          # True / False / None
r = solve_until(S, TL - (time.time() - t0), assumptions=asm)    # what is left of an overall budget
```

## Heartbeats

Every `heartbeat_every` seconds one line goes to stderr, for example:

```
2026-12-05T01:37:24Z solve_until[Cadical195]: 0:01:00 elapsed, 0:09:00 left, 42 chunks, 4200000 conflicts
```

Pass `on_heartbeat=f` to log elsewhere, or to stop on a condition such as a stop file. A complete script (save it
in the repository folder, or next to a copy of `solve_until.py`;
[worked example 5](examples.md#5-a-search-you-can-stop-with-a-file) runs it under satq):

```python
# stop_file.py: a search that reports every 2 seconds and stops once a file named "stop" exists
import os

from pysat.examples.genhard import PHP
from pysat.solvers import Solver
from solve_until import solve_until


def beat(info):
    print('%.0f s: %d chunks, %s conflicts' % (info['elapsed_s'], info['chunks'], info['conflicts']), flush=True)
    return not os.path.exists('stop')          # False stops the solve


if os.path.exists('stop'):
    os.remove('stop')                          # left over from an earlier run
st = {}
with Solver(name='cadical195', bootstrap_with=PHP(nof_holes=12).clauses) as S:     # PHP(13,12): hard
    r = solve_until(S, 120, heartbeat_every=2, on_heartbeat=beat, stats=st)
print('result: %s after %.1f s, %d chunks' % (r, st['elapsed_s'], st['chunks']))
```

Heartbeats happen between chunks: nothing runs while a chunk is being solved.

If the environment variable `LANE_HEARTBEAT` names a file, `solve_until` touches it at each heartbeat and when each
call starts and returns (at most every 5 seconds), so a loop of short solves keeps it fresh too. `satq run
--heartbeat FILE` sets the variable and registers the file, and `lanereg reap --stale` treats a file that has not
been touched for 30 minutes (`--heartbeat-min`) as a sign of a hung job.

## Accuracy

The clock is read between chunks, so a call can end later than its deadline by up to one chunk. Once the conflict
rate is known, the last chunk is cut to fit the time left (never below 1,000 conflicts, or `chunk` if that is
smaller), so the overrun is usually
small; but one chunk of a hard formula can take seconds, and work outside conflicts (preprocessing at the start of a
call, for example) has no limit at all. For a hard limit on a whole process, run it under `satq run --cap`.

Measured on an Apple-silicon Mac with PySAT 1.9.dev25, on the pigeonhole formula PHP(12,11) (12 pigeons, 11 holes;
unsatisfiable and far too hard to finish in these times), with another job running alongside:

| solver | deadline | chunk | stopped after |
|---|---|---|---|
| Cadical195 (CaDiCaL 1.9.5) | 3 s | 100,000 | 3.06 s |
| Cadical153 (CaDiCaL 1.5.3) | 3 s | 100,000 | 3.03 s |
| Cadical103, Cadical153, Cadical195, Cadical300 | 1 s | 2,000 | 1.00 to 1.01 s |
| Minisat22, MinisatEP, Minicard, Ergo | 1 s | 2,000 | 1.00 s |
| Glucose3, Gluecard3, Glucose42, MapleCM, Maplesat, Mergesat3 | 1 s | 2,000 | 1.02 to 1.16 s |
| Gluecard4 | 1 s | 2,000 | 1.47 s (one chunk took 1.25 s) |
| Glucose4 | 1 s | 2,000 | 1.74 s (one chunk took 1.46 s) |

(MapleChrono refuted the formula in 0.81 s.) With PySAT 1.9.dev26, on the same Mac under heavier load, the same
1 s test gave 1.00 to 1.24 s for 14 solvers, 1.57 s for Glucose4 and 2.00 s for Gluecard4 (one chunk took 1.73 s),
and CaDiCaL 1.9.5 stopped at 3.05 s for the 3 s deadline: the overrun grows with the time one chunk takes.
`python3 -I tests/test_solve_until.py -v` prints these figures for your machine.

## Supported solvers

Tested with PySAT 1.9.dev25 and 1.9.dev26: Cadical103, Cadical153, Cadical195, Cadical300, Glucose3, Glucose4, Glucose42,
Gluecard3, Gluecard4, MapleChrono, MapleCM, Maplesat, Mergesat3, Minicard, Minisat22, MinisatEP and Ergo, both as
`pysat.solvers.Solver(name=...)` and as the classes themselves. Lingeling and Kissat404 are refused with
`SolveUntilUnsupported`, as above.

A runnable example: [examples/php_until.py](../examples/php_until.py).
