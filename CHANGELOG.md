# Changelog

All notable changes to satq are recorded here. Versions follow [Semantic Versioning](https://semver.org/): the
command line, the exit codes, the `--json` output, the log columns, the environment variables and `solve_until`'s
API are what a version number speaks for.

## 1.1.0 (2026-12-10)

A job waiting for memory no longer holds a slot. [docs/design-1.1.md](docs/design-1.1.md) explains the design.

- `satq run` waits for a slot and for memory together, holding no slot meanwhile, and takes the slot and records its
  admission in one hold of the admission lock. A big job waiting for memory no longer keeps smaller jobs that fit
  from a free slot, and two jobs still never count the same free memory.
- Aging: a job that has waited longer than `SATQ_AGING_S` seconds (new; default 600) goes first. Jobs that came after
  it start only if they leave it a free slot and its memory, as long as its satq is still checking and it would fit
  once the running jobs have ended. Waiting satq processes find each other through a `satq-wait-<pid>` ticket in the
  lock folder.
- `satq status` counts each job once, as a busy slot or as waiting, never both: it reads the slots and the waiting
  jobs under the admission lock. This fixes `test_slot_limit_3_slots_5_jobs`, which failed now and then when a job
  holding a slot while it waited for memory was counted twice. A job of satq 1.0 that waits for memory in a slot is
  shown in its slot, as `waiting for memory`.
- `SATQ_VM_STAT` (for tests only) names the `vm_stat` program; the tests point it at one that reports a fixed amount
  of free memory.
- New tests: a big job waiting for memory does not block a small one; jobs admitted at once never overcommit memory;
  a job that has waited long goes first; `satq status` counts each job once, next to a stand-in for a satq 1.0 job.
- Unchanged: the options and their defaults, the exit codes (75 still covers a job not admitted in time, for want of
  a slot or of memory), the `satq.tsv` columns (`wait_s` is still all the time before the job started), the `--json`
  fields and the protections. satq 1.0 and 1.1 can run side by side during an upgrade: they share the lock files and
  the slot-file format.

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
