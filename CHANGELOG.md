# Changelog

All notable changes to satq are recorded here. Versions follow [Semantic Versioning](https://semver.org/): the
command line, the exit codes, the `--json` output, the log columns, the environment variables and `solve_until`'s
API are what a version number speaks for.

## 1.1.0 (2026-12-10)

A job waiting for memory no longer holds a slot. [docs/design-1.1.md](docs/design-1.1.md) explains the design.

- `satq run` waits for a slot and for memory together, holding no slot meanwhile, and takes the slot and records its
  admission in one hold of the admission lock. A big job waiting for memory no longer keeps smaller jobs that fit
  from a free slot, and two jobs still never count the same free memory.
- A waiting job looks for a free slot and checks memory without the admission lock, and takes the lock only to be
  admitted, so a crowd of waiting jobs does not queue for it: a job waiting for memory when its check finds room, a
  job waiting for a slot as soon as one is free (the first to get the lock takes it if it fits, and the others find it
  taken at a glance: a freed slot costs one memory check, plus one for each job that gets the lock but lacks memory).
  It waits at most 2 seconds for the lock at a time, and a job whose check found room keeps trying for it without
  checking memory again; it gives `vm_stat` and `ps` at most 10 seconds each. Memory checks are spread out: each job
  checks every `--mem-recheck` seconds, or every 0.25 seconds times the number of jobs waiting if that is longer,
  plus up to a tenth at random.
- Aging: a job that has waited longer than `SATQ_AGING_S` seconds (new; default 600) goes first. Jobs that came after
  it start only if they leave it a free slot and its memory, as long as its satq is still checking and it would fit
  once the running jobs have ended; given a choice of free slots, a newer job takes one the old job cannot use.
  Waiting satq processes find each other through a `satq-wait-<pid>` ticket in the lock folder. A job works out
  whether it goes first as the newer jobs do, and checks every 2 seconds from then on: as soon as it has waited
  `SATQ_AGING_S`, or an older job that went first has started or gone. A newer job that held back tries again as
  soon as another slot is free. Waiting time is measured on the uptime clock, so setting the date or an NTP
  correction changes neither who goes first nor when.
- `satq status` counts each job once, as a busy slot or as waiting, never both: it reads the slots and the waiting
  jobs under the admission lock, waiting at most 2 seconds for it, and lists the processes after it has read the
  slots, so a job admitted meanwhile is shown alive. This fixes `test_slot_limit_3_slots_5_jobs`, which failed now
  and then when a job holding a slot while it waited for memory was counted twice. A waiting job is listed from its
  first check on (1.0 listed it from its start), and its `phase` is what it last found lacking, which a check under
  the admission lock records before letting the lock go, so `satq status` never shows a phase the job has not found.
  A job of satq 1.0 that waits for memory in a slot is shown in its slot, as `waiting for memory`.
- A job whose last check found a free slot and enough memory only after `--admit-timeout` had run out says so
  (`were found too late`), instead of repeating what an earlier check lacked; it still exits 75.
- `SATQ_VM_STAT` (for tests only) names the `vm_stat` program; the tests point it at one that reports a fixed amount
  of free memory.
- New tests: a big job waiting for memory does not block a small one; jobs admitted at once never overcommit memory; a
  job that has waited long goes first, and checks at once when it reaches `SATQ_AGING_S` or when the job that went
  before it has started; the job others hold back for checks every 2 seconds; a newer job takes a slot the first job
  cannot use, or one freed after it held back; waiting jobs check without the admission lock and spread their memory
  checks, and a freed slot brings one memory check when the waiting jobs fit, not one per waiting job; a job whose
  check found room waits out a busy admission lock without checking again; aging survives steps of the wall clock;
  a check that ends past `--admit-timeout` says so; `satq status` counts each job once, next to a stand-in for a satq
  1.0 job, answers while the admission lock is busy, shows a job admitted while it waited as alive, and lists a
  waiting job only from its first check, with what it lacks, even the instant the job lets go of the admission lock.
- Unchanged: the options and their defaults (`--mem-recheck` is lengthened only while many jobs wait), the exit codes
  (75 still covers a job not admitted in time, for want of a slot or of memory), the `satq.tsv` columns (`wait_s` is
  still all the time before the job started), the `--json` fields and the protections. satq 1.0 and 1.1 can run side
  by side during an upgrade: they share the lock files and the slot-file format.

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
