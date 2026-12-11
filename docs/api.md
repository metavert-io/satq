# The code, module by module

satq is four files of Python, standard library only. This page says what each provides, what its main functions
do, and how they fit together, for anyone reading or changing the code. For the commands themselves see the
[reference](reference.md).

The interface meant for users is the command line (options, exit codes, the `--json` output, the `satq.tsv`
columns), the environment variables and `solve_until`'s API. `proctree.py` and the functions inside `satq` and
`lanereg` are internals: documented here to make the code easy to follow, but they may change in any release.

- [How the pieces fit together](#how-the-pieces-fit-together)
- [satq](#satq)
- [lanereg](#lanereg)
- [proctree.py](#proctreepy)
- [solve_until.py](#solve_untilpy)
- [Using proctree from Python](#using-proctree-from-python)

## How the pieces fit together

```
satq ──────┐                       solve_until.py (standalone; touches $LANE_HEARTBEAT)
           ├── proctree.py                    │
lanereg ───┘    snapshots, trees,             │ satq run --heartbeat FILE sets LANE_HEARTBEAT
                kill_tree, protection,        │ and registers FILE; lanereg reads its age
                TSV files, the registry  ◄────┘
```

`satq` and `lanereg` are scripts (no `.py` extension) that import `proctree.py` from the folder they really live
in, so symbolic links to them work. `solve_until.py` imports nothing from the others; it meets them only through
the heartbeat file.

**What `satq run` does, in terms of the functions below.** `main` checks the platform and settings
(`proctree.setup_error`, `default_slots`) and calls `cmd_run`, which refuses protected programs
(`protected_command`), creates the state folders (`proctree.ensure_home`), waits for a slot and for memory together
(`admit`: every 2 seconds it looks, without the admission lock, for a free slot (`slot_state`) and, when a memory
check is due, at `vm_available_gb`, at what the admitted jobs may still grow into (`promised`) and at the jobs that go
first (`tickets`, `goes_first`); when that look finds room, or a free slot turns up while it waits for one, it takes
`admit_lock`, checks again, takes the slot (`take_slot`) and records the admission in the slot file), then starts the
job in a new session with the slot's file descriptor passed on (`subprocess.Popen(..., start_new_session=True,
pass_fds=...)`).
It registers the job (`proctree.registry_add`), waits for it with kqueue, and samples its tree (`sample`, which
calls `proctree.snapshot` and records new processes with `proctree.seen_update`). At the cap, or when the job
exits and leaves processes behind, it stops the tree with `proctree.kill_tree`. It then reaps the job with
`os.wait4`, decides the status (`job_status`), closes or keeps the registry entry (`proctree.registry_end`) and
appends the log row (`proctree.append_tsv`).

**What `lanereg reap --stale --kill` does.** `statuses` takes one snapshot and, for each registered entry
(`proctree.registry_entries`), finds its live processes (`proctree.observe`) and its state and stale reasons
(`proctree.entry_status`). The stale entries whose trees do not hold lanereg's own ancestors are stopped together
by `proctree.kill_tree`; an entry is ended (`proctree.registry_end`) only if a fresh snapshot shows none of its
processes left.

## satq

The command `satq run | status | log`. Constants:

| name | value | meaning |
|---|---|---|
| `TSV`, `RUN` | `$SATQ_HOME/satq.tsv`, `$SATQ_HOME/run` | the job log; one small file per satq process, saying what it waits for (read by `satq status`) |
| `COLS` | 16 names | the columns of `satq.tsv` (see [satq log](reference.md#satq-log)) |
| `SAT_SOLVERS`, `WRAPPERS` | sets of program names | programs whose exit codes 10, 20 and 0 mean SAT, UNSAT and unknown; wrappers looked through to find the program (`nice`, `env`, `timeout`, ...) |
| `SAMPLE_FAST_S`, `FAST_FOR_S`, `SAMPLE_S` | 1, 10, 5 | sample the job's tree every second for the first 10 seconds, then every 5 seconds |
| `ABORT_GRACE_S` | 10 | the most grace a job gets once satq itself has been asked to stop |
| `POLL_S` | 2 | how often a waiting satq looks for a free slot; also the longest it waits for the admission lock |
| `CHECK_S` | 10 | the longest a waiting satq lets `vm_stat` or `ps` run in one check |
| `MEM_SPREAD_S` | 0.25 | a waiting satq checks memory every `--mem-recheck` seconds, or every `MEM_SPREAD_S` times the number of jobs waiting if that is longer |
| `AGING_S` | 600 | the default `SATQ_AGING_S`: a job that has waited this long goes first |
| `CHECKIN_S` | 60 | a waiting satq that has not checked for this long does not go first (it may be stopped) |
| `CHECKIN_AHEAD_S` | 5 | nor does one whose ticket is dated further ahead than this (touched before the clock was set back) |
| `STATUS_LOCK_S` | 2 | how long `satq status` waits for the admission lock before it reads without it |
| `VM_STAT` | `SATQ_VM_STAT`, else `/usr/bin/vm_stat` | the `vm_stat` program (the override is for tests only) |
| `UPTIME_CLOCK` | `time.CLOCK_UPTIME_RAW` | the clock waiting times are measured on: never stepped, the same in every process |

Functions:

| function | what it does |
|---|---|
| `job_program(cmd)` | the program a command line runs, past wrappers such as `nice -n 5`, `env A=B` or `timeout 60` |
| `job_status(cmd, rc, ok_rc=None)` | the log's status for a job that ran to its end: `ok` or `fail`; `sat`, `unsat`, `unknown` or `fail` for SAT solvers; `--ok-rc` overrides both |
| `say(msg)` | prints a `satq:` message to stderr |
| `Abort`, `hold_signals()` | SIGTERM, SIGINT and SIGHUP raise `Abort` while satq waits; once the job is being started or stopped, a signal is only recorded, and acted on when it is safe |
| `remaining(deadline)` | the seconds left until a `time.monotonic()` deadline (never below 0), or None if there is no deadline |
| `uptime()` | the time on `UPTIME_CLOCK`, in seconds |
| `vm_available_gb(timeout=30)` | free + inactive + speculative memory from `vm_stat`, in GB (None if `vm_stat` fails or takes longer than `timeout` seconds) |
| `slot_path(k)`, `slot_numbers()` | the lock file of slot k; the slot numbers that exist in the lock folder |
| `read_slot(f)`, `write_slot(f, info)` | read or rewrite the JSON details a slot's holder keeps in its lock file |
| `slot_state(k)` | None if slot k is free, else its holder's details; it looks with a shared `flock`, let go at once |
| `admit_lock(timeout)` | the admission lock, held while a waiting job checks memory once more and takes its slot (or, not admitted, records what it lacks), while it makes its ticket, while a slot file is rewritten and while `satq status` reads the slots and the waiting jobs |
| `take_slot(k)` | under the admission lock, takes slot k (an exclusive `flock`, waiting up to 0.2 s for a look to end); returns the open file, or None if the slot is taken |
| `promised(infos, procs)` | `(growth, held)` over the admitted jobs among some slot details: what they may still grow into (each one's `--mem-gb` minus the resident memory of its process group) and what they hold now |
| `ticket_take(me)`, `ticket_drop(f)` | this satq's ticket while it waits, `satq-wait-<pid>` in the lock folder: what it waits for and since when, kept locked |
| `tickets(prune=False)` | what the other waiting satq processes wait for, from their tickets, leaving out those of satq processes that have died; with `prune` (only under the admission lock) it removes them |
| `still_waiting(pid, now)` | whether the satq `pid` still waits and checks: its ticket is there, held, and touched lately |
| `came(w, now_up, now)` | when a waiting job came, on the uptime clock: its ticket's `since_up` (for a ticket without it, its UTC `since`, converted) |
| `checked_in(t, now)` | whether a satq that touched its ticket at `t` still checks: within `CHECKIN_S`, and not more than `CHECKIN_AHEAD_S` ahead |
| `goes_first(w, now_up, now)` | whether a waiting job goes first now (it has waited longer than its `SATQ_AGING_S` on the uptime clock, and its satq is still checking), with what it needs |
| `admit(a, info, state, deadline, since_up)` | waits, holding no slot, until a slot is free and memory allows the job, looking without the admission lock; then takes the slot and records the admission in the slot file, in one hold of the admission lock. Its inner functions: `look` (what the machine allows the job now, with or without the lock), `record_phase` (what the job lacks, in its run file for `satq status`), `attempt` (one try; when it checks under the lock and the job is not admitted, it records the phase before letting the lock go), `idle` (how long to wait before the next try, and whether it races for a free slot) and `interval` (the time to the next memory check). Returns `((k, open file), 'ok')`, or `(None, why)` at the deadline |
| `run_file()`, `set_phase(info, phase)`, `tidy_run_dir()` | the `run/satq-<pid>.json` file that tells `satq status` what this satq is waiting for (from its first check on); removes those of dead satq processes |
| `protected_command(cmd)` | whether satq refuses to run a command, because it could not stop it at the cap |
| `cmd_run(a)` | `satq run`: the whole sequence described above. Its inner functions `collect` (the job's tree in a snapshot), `sample`, `publish` and `finish` (the log row) share the job's state |
| `cmd_status(a)`, `cmd_log(a)` | `satq status` and `satq log` |
| `usage(msg)` | prints a usage or setup error to stderr and returns 2 |
| `default_slots()` | `SATQ_SLOTS`, else the number of performance cores, else half the logical CPUs |
| `main(argv=None)` | parses the command line and dispatches; returns the exit code |

## lanereg

The command `lanereg add | list | reap | end`.

| function | what it does |
|---|---|
| `cmd_add(a)` | `lanereg add`: checks the process (running, the same user's, not protected, neither an ancestor of lanereg nor the leader of its process group, and not an orphan unless `--detached`), then prints the id of its existing entry or registers it with `proctree.registry_add` |
| `statuses(a, include_ended)` | every registry entry (optionally of one lane) with its state, observed in one snapshot |
| `table(rows)`, `as_json(rows)` | the text table and the JSON list printed by `list` and `reap` |
| `cmd_list(a)` | `lanereg list`: running entries, or all with `--all` |
| `cmd_reap(a)` | `lanereg reap --stale [--kill]`: lists stale entries and, with `--kill`, stops them together and ends the entries shown to be gone; exits 1 if any processes are left |
| `cmd_end(a)` | `lanereg end`: marks entries as no longer tracked, by `--pid` or `--id` |
| `say(msg)`, `fail(msg, code=2)` | messages to stderr, prefixed `lanereg:` |
| `main(argv=None)` | parses the command line and dispatches; returns the exit code |

## proctree.py

Code shared by satq and lanereg: process snapshots and trees, stopping a tree without touching the wrong processes,
the TSV files and the lane registry. It reads its settings from the environment once, when it is imported.

**Settings and setup**

| name | what it is |
|---|---|
| `__version__` | the version both commands print with `--version` |
| `HOME`, `LOCKS`, `PS` | the state folder (`SATQ_HOME`), the lock folder (`SATQ_LOCKS`) and the `ps` program (`SATQ_PS`) |
| `LANES`, `SEEN`, `LANE_COLS` | `lanes.tsv`, the `lanes-seen/` folder, and the registry's columns |
| `LANE_RE` | what a lane name may look like |
| `setup_error(prog)` | why a command cannot run here (another system than macOS, an invalid `SATQ_PROTECT`), or `''` |
| `ensure_home()` | creates the state folder (mode 700) and the lock folder if they are missing |

**Time and text**

| function | what it does |
|---|---|
| `utc(t=None)` | a time as UTC with milliseconds, such as `2026-12-09T00:08:01.520Z` |
| `utc_epoch(s)` | the inverse of `utc` |
| `lstart_epoch(s)` | a start time as `ps` prints it (local time) in seconds since the epoch, or None |
| `dur(s)` | seconds as `H:MM:SS` |
| `clean(v)` | a value as text without tabs or line breaks, for a TSV cell |

**Processes**

| name | what it is |
|---|---|
| `Proc` | one process in a snapshot: `pid`, `ppid`, `pgid`, `uid`, `rss_kb`, `stat`, `lstart`, `command`, and `zombie` |
| `SnapshotError` | raised when `ps` fails, so nothing can be checked |
| `snapshot(pids=None, timeout=30)` | `{pid: Proc}` for every process (or only `pids`) from one `ps` call; an empty full listing counts as a failure |
| `same(procs, pid, lstart)` | whether `pid` is still the process that started at `lstart` and has not exited: a process's identity is its pid plus its start time |
| `children_map(procs)` | `{parent pid: [child pids]}` |
| `descendants(procs, roots, kids=None)` | every pid below `roots` in the parent tree (pids 0 and 1 are never roots); `kids` is a `children_map` to reuse |
| `ancestors(procs, pid)` | `pid`, its parent, and so on up to launchd |

**Protection**

| name | what it is |
|---|---|
| `PROTECTED_NAMES`, `AGENT_NAMES` | program names never signalled: launchd, remote access and the desktop; AI coding agents |
| `INTERPRETER_RE` | interpreters (`node`, `python3`, `sh`, ...) whose script is checked against `AGENT_NAMES` too |
| `PROTECTED_RE`, `PROTECTED_PREFIXES` | sshd's per-connection processes and apps in `/Applications` or `~/Applications` (Xcode's toolchains excepted); system folders |
| `USER_PROTECT_RE` | the compiled `SATQ_PROTECT`, or None |
| `is_protected_proc(p)` | whether a process is never signalled, whoever started it |
| `protected(procs, include_ancestors=True)` | the pids never signalled in a snapshot: 0, 1, this process and its ancestors, other users' processes, and every `is_protected_proc` |

**Stopping a tree**

| function | what it does |
|---|---|
| `signal_all(procs, targets, pgids, sig, prot)` | sends a signal to each process group in `pgids` (only if it has a live member and no protected one, and is not the caller's own) and to each `{pid: lstart}` target that is still that process; returns the pids signalled |
| `kill_tree(collect, grace, say=None, poll=0.5, pinned=(), hurry=None, hurry_grace=10.0)` | SIGTERM and SIGCONT, up to `grace` seconds, then SIGKILL, on a set of targets that only grows: `collect(procs)` names targets in each fresh snapshot, and every process ever named (and its descendants) stays a target while it is the same process. `pinned` groups are signalled without a snapshot only if `ps` fails; `hurry()` shortens the grace. Returns `(survivors, refused, verified)` |

**Files**

| function | what it does |
|---|---|
| `flock_wait(f, mode, timeout)` | `flock` with a time limit |
| `append_tsv(path, cols, row, timeout=10.0)` | appends one row under an exclusive lock, with a header line first if the file is new |
| `read_tsv(path, cols, timeout=10.0)` | the rows as dicts, read under a shared lock |
| `write_json_atomic(path, obj)` | writes JSON to a temporary file and renames it into place |

**The registry**

| function | what it does |
|---|---|
| `entry_id(pid, lstart)` | an entry's id: the pid and the start time in seconds, as in `19610.1796780292` |
| `seen_path`, `seen_load`, `seen_save`, `seen_drop` | the entry's file of recorded process identities, `lanes-seen/<id>.json` |
| `seen_update(eid, found, procs, snap_time, timeout=2.0)` | merges newly found processes into that file under a per-entry lock, dropping those that have exited |
| `registry_add(lane, pid, cap_s, ...)` | registers a running process, with its current tree as the first recorded set; returns the `lanes.tsv` row |
| `registry_end(eid, note='')` | appends the entry's end row and drops its recorded set |
| `registry_entries(include_ended=False)` | the registered entries in order, each with its `ended` row or None |
| `entry_tree(procs, e, seen)` | the live processes of an entry and the process groups that may be signalled (the definition is in the [reference](reference.md#lanereg)) |
| `observe(procs, e, snap_time)` | `entry_tree` with the entry's recorded set, recording what it finds |
| `entry_status(procs, e, now, hb_min, tree)` | an entry's state and stale reasons: over twice its cap, a quiet heartbeat file, or a process whose parent died |

## solve_until.py

A wall-clock limit for PySAT solves that cannot be interrupted; one file that works on its own. Its API is
documented in full in [solve_until.md](solve_until.md).

| name | what it is |
|---|---|
| `solve_until(S, deadline_s, chunk=100000, heartbeat_every=60, on_heartbeat=None, assumptions=(), stats=None)` | solves in conflict-budget chunks on the same solver object until it answers or the deadline passes; returns True (SAT), False (UNSAT) or None (time is up) |
| `SolveUntilUnsupported` | raised for solvers that cannot be solved in chunks (Lingeling, Kissat); a subclass of `NotImplementedError` |
| `stderr_heartbeat(info)` | the default heartbeat: one line to stderr |

Internal: `_conflicts(S)` reads the solver's conflict count; `_deleted(b)` tells a deleted PySAT backend;
`_touch_lane_heartbeat(force=False)` touches the file in `LANE_HEARTBEAT` (at most every 5 seconds unless forced);
the last chunk is never cut below `_MIN_CHUNK` (1,000) conflicts, and `_STALL_CHUNKS` (3) unanswered chunks without a
conflict raise `RuntimeError`.

## Using proctree from Python

`proctree.py` is not packaged; put satq's folder on `sys.path` to import it, as the tests do. Settings such as
`SATQ_HOME` and `SATQ_PROTECT` are read when it is imported. Run from anywhere, with satq installed as in the README:

```python
import os
import sys
sys.path.insert(0, os.path.expanduser('~/.local/share/satq'))
import proctree as pt

procs = pt.snapshot()                                  # one ps listing: {pid: Proc}
me = procs[os.getpid()]
print(me.pid, me.lstart, me.command)                   # this process: its pid, start time and command line
print(len(pt.ancestors(procs, me.pid)), 'processes from here up to launchd')
print(pt.is_protected_proc(me))                        # False: an ordinary Python process
print(len(pt.protected(procs)), 'protected processes on this machine right now')
```
