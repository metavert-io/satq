# Changelog

All notable changes to satq are recorded here. Versions follow [Semantic Versioning](https://semver.org/): the
command line, the exit codes, the `--json` output, the log columns, the environment variables and `solve_until`'s
API are what a version number speaks for.

## 1.0.0 (2026-12-09)

First public release. macOS, Python 3.9 or later, standard library only.

- `satq run`: runs a job in one of N machine-wide slots (default: the number of performance cores, or
  `SATQ_SLOTS`), once free memory minus what admitted jobs may still grow into covers its `--mem-gb` plus a reserve,
  with a hard wall-clock cap that stops the job's whole process tree (SIGTERM, `--grace`, SIGKILL), including
  processes that moved to a new session or process group. Exit codes: the job's own, 124 capped, 75 not admitted in
  time, 127 could not start, 128+N signal, 70 internal error, 2 usage or setup error.
- `satq status` and `satq log`: slots, memory, running and waiting jobs; one row per job (status, exit code, wall and
  waiting time, peak memory, CPU seconds), with `sat`, `unsat` and `unknown` for SAT solvers' exit codes. `--json`
  for both.
- `lanereg add | list | reap --stale [--kill] | end`: a registry of long-running jobs that finds and stops those
  past twice their cap, with a quiet heartbeat file, or whose parent has died.
- Protected processes, never signalled and never run as jobs: the caller and its ancestors, other users' processes,
  system, remote-access and desktop programs, apps, AI coding agents, and anything `SATQ_PROTECT` matches.
- `solve_until.py`: a wall-clock limit for PySAT solves through conflict-budget chunks on the same solver object,
  for solvers whose `interrupt()` does not work, with heartbeats and a heartbeat file for `lanereg`.
- Tests (toy jobs only, a stand-in solver, and PySAT's solvers when installed), runnable examples, CI on macOS, and
  documentation: a README, a guide, worked examples, a command reference, a module reference and solve_until's API.
