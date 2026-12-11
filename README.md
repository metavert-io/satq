# satq

[![DOI](https://zenodo.org/badge/DOI/10.5281/zenodo.25028345.svg)](https://doi.org/10.5281/zenodo.25028345)
[![test](https://github.com/metavert-io/satq/actions/workflows/test.yml/badge.svg)](https://github.com/metavert-io/satq/actions/workflows/test.yml)
[![License: MIT](https://img.shields.io/badge/license-MIT-blue.svg)](LICENSE)

satq is a machine-wide queue for solver jobs on a Mac shared by several AI coding agents (or people): at most N jobs
run at once, each starts only when there is memory for it, and a hard time limit stops the job's whole process tree,
including processes that moved to a new session. It needs no daemon and no configuration: every satq a user starts,
from any agent or shell, coordinates with the others through lock files. It comes with `lanereg`, a registry that
finds and stops jobs whose agent has gone away, and `solve_until`, a wall-clock limit for PySAT solvers that cannot
be interrupted.

```bash
# CaDiCaL on case.cnf in one of the machine's slots, once there is memory for its 4 GB, its whole tree stopped
# after an hour (needs CaDiCaL and a formula: see "Running a solver" below)
satq run --lane php-sweep --mem-gb 4 --cap 3600 -- cadical -q case.cnf > case.out 2>&1
```

Python 3.9 or later, standard library only, macOS only.

## Contents

- [Why satq](#why-satq)
- [What it guarantees](#what-it-guarantees)
- [Limits](#limits)
- [Install](#install)
- [Quick start (two minutes)](#quick-start-two-minutes)
- [Running a solver](#running-a-solver)
- [More examples](#more-examples)
- [Using it from agents](#using-it-from-agents)
- [How it works](#how-it-works)
- [Reference](#reference)
- [solve_until](#solve_until)
- [Repository map](#repository-map)
- [Documentation](#documentation)
- [Tests](#tests)
- [Prior art and credit](#prior-art-and-credit)
- [How to cite](#how-to-cite)
- [Licence](#licence)
- [Contributing](#contributing)

## Why satq

Give a few agents a hard combinatorial search each and they will start SAT solver runs in the background, on the
same machine, without knowing about each other. Things then go wrong quietly:

- **Too many jobs at once.** Every agent sees idle cores and starts its own sweep. Twenty single-threaded solvers
  on ten cores all run at half speed, and the agents' own builds and tests crawl.
- **Memory.** A solver that will grow to 20 GB starts while two others already hold 40. The Mac swaps and
  compresses until it stops responding, and a remote Mac can become unreachable.
- **Time limits that do not hold.** `timeout(1)` signals the command's process group, and a solver that starts
  workers in a new session or process group leaves it. In Python, `threading.Timer(T, solver.interrupt)` never
  fires for PySAT's CaDiCaL classes: their `interrupt()` raises `NotImplementedError` in the timer thread, and the
  solve runs on with no limit.
- **Orphans.** An agent's session ends or restarts, its background jobs run on for hours, and nobody remembers
  they exist or who started them.

`satq run` sits in front of each job. It waits for a free slot and for memory, runs the job, stops it and
everything it started at the cap, and logs one line about it.

## What it guarantees

- **A slot limit across the machine.** At most N satq jobs run at once (default: the number of performance cores,
  see [Configuration](docs/reference.md#configuration)). A slot is an exclusive `flock` on a file in the lock
  folder, and the job inherits the open lock, so the slot stays taken as long as the job's main process lives, even
  if satq itself is killed.
- **A memory gate.** A job starts only when free + inactive + speculative memory (from `vm_stat`), minus what the
  jobs already running may still grow into (their `--mem-gb` minus their current resident memory), is at least its
  `--mem-gb` plus a reserve (4 GB). A job waits for a slot and for memory together and holds no slot while it waits,
  so a big job waiting for memory never keeps a smaller one from a free slot. Taking the slot, checking memory and
  admitting happen under one lock, so two jobs never count the same free memory.
- **Big jobs are not starved.** A job that has waited longer than 10 minutes (`SATQ_AGING_S`) goes first: jobs that
  came after it start only if they leave it a free slot and its memory.
- **A hard wall-clock cap on the whole tree.** At `--cap` seconds satq sends SIGTERM (and SIGCONT, so a stopped
  process acts on it) to the job's process group and to every descendant it has found, including processes that
  moved to a new session or group; after `--grace` seconds (30), SIGKILL to whatever is left. Processes a job
  leaves behind when it exits by itself are stopped the same way.
- **Never the wrong process.** satq and lanereg never signal pid 0 or 1; themselves or their ancestors (so never
  the agent or the shell that started them); other users' processes; system programs (under `/System`,
  `/usr/libexec`, `/usr/sbin`, `/sbin`, `/Library/Apple`); remote access and the desktop (launchd, sshd,
  mosh-server, tailscaled, loginwindow, WindowServer, Finder, Dock); apps in `/Applications` or `~/Applications`
  (Xcode's toolchains excepted, since a job may run its compiler); AI coding agents (`claude`, `codex`, `gemini`,
  `cursor-agent`, `aider`, `opencode`, whether run directly or as the script an interpreter runs); and anything your
  `SATQ_PROTECT` pattern matches. The full list is in the [reference](docs/reference.md#protected-processes). satq
  refuses to run such a program as a job, since it could not stop it at the cap. Every signal is checked against a
  process listing taken just before it (pid and start time).
- **A record of every job.** One tab-separated row per job: start and end, lane, status, exit code, wall and
  waiting time, peak memory, CPU seconds, slot and command.
- **Cleanup after an agent has gone.** satq registers each job, with the processes it has seen in the job's tree.
  `lanereg reap --stale` lists the jobs that are past twice their cap, whose heartbeat file has gone quiet, or
  whose processes have lost their parent, and `--kill` stops them, whole tree, under the same protections.

## Limits

- **macOS only.** satq relies on kqueue, `vm_stat` and the BSD `ps`, and its protected list is written for macOS.
  On other systems both tools exit with an error. Tested on macOS 27 on Apple silicon.
- **One way to escape: leave the job's process group and lose your parent between two samples.** satq finds a
  job's processes through its process group, through the parent links of every process it has seen, and by
  sampling the tree (every second for the first 10 seconds, then every 5 seconds). A process that calls `setsid`
  (or `setpgid`) and whose parent exits before the next sample, as a classic double-forking daemon does, is
  re-parented to launchd before satq has seen it, and nothing links it to the job any more. satq cannot find it,
  so it cannot stop it. A process that does only one of the two is found.
- **Work handed to other processes is not the job's.** Anything the job asks launchd or another running service
  to start (`open -a`, `launchctl`, requests to a server) is not a descendant of the job.
- **Memory is gated, not enforced.** satq admits jobs by memory but does not stop a job that grows past its
  `--mem-gb`; macOS has nothing like Linux's cgroups to cap a job's memory. Estimate high.
- **A job that goes first can leave slots idle.** Once a job has waited 10 minutes, newer jobs start only if they
  leave it room; if it does not fit yet, nothing newer starts until enough of the running jobs have ended, which can
  take as long as their caps. `SATQ_AGING_S` sets the 10 minutes (see the [design note](docs/design-1.1.md)).
- **Slots are cooperative, and per user.** Only jobs started through satq take slots, and by default each macOS
  user has slots of their own (the lock folder is in the user's home folder). Other programs, and other users' jobs,
  still use CPU and memory: the memory gate sees what they use, the slot count does not.
- **If satq itself is SIGKILLed**, the job runs on without its cap and keeps its slot until it ends. `lanereg reap
  --stale` lists it (its parent has died) and `--kill` stops it. Stopped any other way (SIGTERM, SIGINT, SIGHUP),
  satq stops the job first, with at most 10 seconds of grace.
- **Pid reuse is guarded against, not ruled out.** A process is identified by its pid and its start time (to the
  second), checked against a fresh listing before every signal. macOS hands out pids in sequence, so a pid comes
  back only after the whole pid space (about 100,000) has been used, which on a busy machine can take as little as
  half an hour; a reuse in the moment between the listing and the signal is not impossible. The exception is the
  job's own process group: satq leaves the job's leader unreaped until it has finished stopping the tree, so that
  group id cannot be reused meanwhile.
- **If `ps` fails**, satq still enforces the cap: it signals the job's process group (pinned, as above) without a
  listing, and so without the protection check; that group holds only processes the job started.
- **A child keeps the slot only if it inherits the lock.** Python's `subprocess` closes inherited file
  descriptors by default, so if satq is killed and the job's main process exits, its children (still running,
  without a cap) no longer hold the slot.
- **`solve_until` reads the clock between chunks**, so a call can run up to one chunk past its deadline (usually
  much less: the last chunk is cut to fit), and work outside conflicts, such as preprocessing at the start of a
  call, has no limit. For a hard limit, run the script under `satq run --cap`.

## Install

You need macOS and Python 3.9 or later; macOS's own `/usr/bin/python3` works (it comes with the Command Line
Tools, as does `git`). There is nothing to build and nothing else to install.

```bash
git clone https://github.com/metavert-io/satq.git ~/.local/share/satq
mkdir -p ~/.local/bin
ln -s ~/.local/share/satq/satq ~/.local/share/satq/lanereg ~/.local/bin/
export PATH="$HOME/.local/bin:$PATH"     # if ~/.local/bin is not on your PATH yet (add this line to ~/.zshenv too)
satq --version                           # satq 1.1.0
```

Every zsh reads `~/.zshenv`, including the non-interactive shells that agents and `ssh host command` start, which
skip `~/.zshrc`. The scripts find `proctree.py` next to their real location, so the symbolic links work from
anywhere. To update: `git -C ~/.local/share/satq pull`. To remove: delete the two links, the clone and
`~/.local/state/satq` (the logs and the registry); the guide's [Uninstalling](docs/guide.md#uninstalling) section
lists everything.

Optional, for some of the examples below:

- **A SAT solver**, such as [CaDiCaL](https://github.com/arminbiere/cadical): `brew install cadical` with
  [Homebrew](https://brew.sh). Any solver that reads DIMACS files works the same way.
- **[PySAT](https://pysathq.github.io/)**, for `solve_until`. Install it in a virtual environment (Homebrew's
  Python refuses a plain `pip install`); once the environment is active, `python3` is its Python:

  ```bash
  python3 -m venv ~/.venvs/pysat && . ~/.venvs/pysat/bin/activate
  pip install python-sat
  ```

## Quick start (two minutes)

Every `satq run` names a lane (a label of your choosing for a line of work, which `satq status`, `satq log` and
`lanereg` show and filter by), the most memory the job will need in GB (`--mem-gb`) and its hard time limit in
seconds (`--cap`), then the command after `--`. These examples only run `/bin/sleep`.

A hard cap: the job is stopped after 5 seconds, and satq exits 124.

```console
$ satq run --lane demo --mem-gb 0.1 --cap 5 -- /bin/sleep 60; echo "exit $?"
satq: slot 0, lane demo, job pid 33714, cap 5s: /bin/sleep 60
satq: cap of 5s reached: stopping the job (SIGTERM, SIGKILL after 30s)
satq: SIGTERM to 1 process(es): 33714
satq: capped: rc 143, 5.6s
exit 124
```

A slot limit: five 4-second jobs, at most two at a time. Paste both lines at once (your shell may also print job
numbers).

```console
$ for i in 1 2 3 4 5; do satq run --lane demo --slots 2 --mem-gb 0.1 --cap 60 -- /bin/sleep 4 2>/dev/null & done
$ sleep 2; satq status --slots 2; wait
satq 2026-12-09T19:20:14.281Z: 2 of 2 slots busy (/Users/you/.local/state/satq/locks/satq-slot*)
memory: 23.0 GB available (free+inactive+speculative), 0.2 GB of it promised to running jobs
  slot 0  busy  lane demo  job 33891  satq 33882  mem 0.1 GB  rss 0.0 GB  running 0:00:01  /bin/sleep 4
  slot 1  busy  lane demo  job 33899  satq 33883  mem 0.1 GB  rss 0.0 GB  running 0:00:01  /bin/sleep 4
  waiting  satq 33881  lane demo  waiting for a slot  mem 0.1 GB  since 2026-12-09T19:20:12.233Z  /bin/sleep 4
  waiting  satq 33884  lane demo  waiting for a slot  mem 0.1 GB  since 2026-12-09T19:20:12.233Z  /bin/sleep 4
  waiting  satq 33885  lane demo  waiting for a slot  mem 0.1 GB  since 2026-12-09T19:20:12.233Z  /bin/sleep 4
```

On a busy Mac a job may still be starting when `satq status` looks: its slot then shows `job -`. A job is listed once
it has checked for a slot and memory, a moment after it starts, and counted once, in a slot or as waiting: a waiting
job holds no slot.

What happened:

```console
$ satq log -n 6
start_utc                lane             status          rc    wall_s maxrss_mb   tree_mb  cmd
2026-12-09T19:20:06.441Z demo             capped         143      5.61       1.2       1.2  /bin/sleep 60
2026-12-09T19:20:12.342Z demo             ok               0      4.06       1.2       1.2  /bin/sleep 4
2026-12-09T19:20:12.505Z demo             ok               0      4.05       1.2       1.2  /bin/sleep 4
2026-12-09T19:20:18.305Z demo             ok               0      4.05       1.2       1.2  /bin/sleep 4
2026-12-09T19:20:18.425Z demo             ok               0      4.32       1.2       1.2  /bin/sleep 4
2026-12-09T19:20:24.324Z demo             ok               0      4.25       1.2       1.2  /bin/sleep 4
```

The `rc` column is the job's own exit code (143: it died of SIGTERM); the status column says why.
[examples/quickstart.sh](examples/quickstart.sh) runs the same steps, with shorter jobs, in a throwaway state folder,
so your own log stays untouched.

## Running a solver

satq runs any command. Here it runs CaDiCaL (install it as in [Install](#install)) on a test formula written by
[examples/php_cnf.py](examples/php_cnf.py): the pigeonhole formula PHP(10,9), which is unsatisfiable and takes
CaDiCaL a few seconds.

```console
$ python3 ~/.local/share/satq/examples/php_cnf.py 9 > php9.cnf
$ satq run --lane php --mem-gb 1 --cap 600 -- cadical -q php9.cnf > php9.out 2>&1; echo "exit $?"
exit 20
$ cat php9.out
satq: slot 0, lane php, job pid 22444, cap 600s: cadical -q php9.cnf
s UNSATISFIABLE
satq: unsat: rc 20, 2.1s
$ satq log --lane php -n 1
start_utc                lane             status          rc    wall_s maxrss_mb   tree_mb  cmd
2026-12-09T01:54:54.768Z php              unsat           20      2.11      14.9      13.9  cadical -q php9.cnf
```

satq's exit code is the solver's own: 20 is UNSAT in the SAT Competition's convention (10 is SAT, 0 unknown), and
for SAT solvers the log says so in its status column (`sat`, `unsat`, `unknown`). satq's own messages go to stderr,
prefixed `satq:`, so here they land in `php9.out` next to the solver's output.

## More examples

From the repository folder (`cd ~/.local/share/satq` if you installed it as above), three runnable scripts:
`sh examples/quickstart.sh` (the quick start, in a throwaway state folder), `sh examples/stale_jobs.sh` (lanereg
finding and stopping a stale job) and `python3 examples/php_until.py` (solve_until on a hard formula; needs PySAT).
[docs/examples.md](docs/examples.md) walks through more, with their output.

**A sweep.** Every waiting `satq` is a small Python process that looks for a slot every 2 seconds; for thousands of
jobs, feed them through `xargs -P` rather than starting them all at once. With CaDiCaL installed:

```bash
mkdir -p cnf && for n in 6 7 8 9; do python3 ~/.local/share/satq/examples/php_cnf.py $n > cnf/php$n.cnf; done
ls cnf/*.cnf | xargs -P 8 -I{} sh -c 'satq run --lane sweep --mem-gb 1 --cap 600 -- cadical -q "$1" > "$1.out" 2>&1' _ {}
satq log --lane sweep -n 0            # every row of the lane; --json for scripts
```

**A Python search with PySAT**, a time limit inside the script, and a heartbeat file that `lanereg` can watch. Save
this as `search.py`:

```python
# search.py: needs PySAT, and solve_until.py next to it (or satq's folder on sys.path)
from pysat.examples.genhard import PHP
from pysat.solvers import Solver
from solve_until import solve_until

with Solver(name='cadical195', bootstrap_with=PHP(nof_holes=12).clauses) as S:   # PHP(13,12): hard
    r = solve_until(S, 30)      # True = SAT, False = UNSAT, None = the time is up; touches the heartbeat file
print({True: 'SAT', False: 'UNSAT', None: 'time is up'}[r])
```

and run it, with PySAT's environment active:

```bash
cp ~/.local/share/satq/solve_until.py .
satq run --lane search --mem-gb 1 --cap 300 --heartbeat "$PWD/search.hb" -- python3 search.py
```

**A job started some other way**, registered so that it can be found later. `LANE_HEARTBEAT` tells `solve_until`
which file to touch (`satq run --heartbeat` sets it for you), and `--detached` says that the job is meant to outlive
the shell that started it:

```bash
LANE_HEARTBEAT="$PWD/search.hb" python3 search.py > search.out 2>&1 &
lanereg add --lane search --pid $! --cap 300 --heartbeat "$PWD/search.hb" --detached
lanereg list                                  # running registered jobs (--all: ended ones too; --json)
```

**After an agent has died or been restarted:**

```bash
lanereg reap --stale                          # lists stale jobs and why; stops nothing
lanereg reap --stale --lane search --kill     # stops them: SIGTERM, 30 s, SIGKILL, whole tree
```

`lanereg reap --stale` only lists, so it is safe to run from cron or a LaunchAgent every half hour and to read
its output; keep `--kill` a deliberate step.

## Using it from agents

An agent should start the `satq run` command itself in the background (for example as a background shell task)
and wait for it: satq waits for a slot and memory on its own, and the job's output goes wherever satq's goes. A
block like this in `AGENTS.md`, `CLAUDE.md` or `GEMINI.md` is enough:

```markdown
## Solver jobs on this machine
- Run every solver job (SAT, SMT, MIP, long searches) through satq, never directly:
  `satq run --lane <short label> --mem-gb <peak GB> --cap <seconds> -- <command>`
  Start that command in the background and wait for it; satq queues for a slot and for memory by itself.
- Exit codes: the job's own; 124 = stopped at the cap; 75 = not admitted in time (only with --admit-timeout).
- What is running: `satq status`. Results: `satq log --lane <label> -n 20`.
- Stale jobs: `lanereg reap --stale` lists them; add `--kill` (with `--lane`) only for your own lanes.
```

## How it works

- **Slots are lock files.** A slot is an exclusive `flock` on `satq-slot<k>` in the lock folder. The job is started
  with that file still open, so the kernel frees the slot only when the job's main process exits.
- **A waiting job holds no slot.** Every 2 seconds it looks for a free slot and, when a memory check is due, reads
  `vm_stat`, lists the processes once (if a job has started) and subtracts what the admitted jobs may still grow
  into, all without the admission lock. It takes that lock only to be admitted: it checks once more, takes the slot
  and records its admission before it lets go, so two jobs never count the same free memory, and a crowd of waiting
  jobs does not queue for the lock.
- **Waiting jobs know about each other** through a small ticket file each, so the one that has waited longest can go
  first.
- **The tree is followed by sampling.** The job runs in its own session and process group. satq waits for it with
  kqueue and samples the process table with `ps`, remembering every process of the job's tree by pid and start
  time, so a process that leaves the group is still found through its parent links.
- **Stopping works on a set that only grows**: the job's group, every remembered process and all their
  descendants, listed again every half second during the grace period, then SIGKILL. Every signal is checked
  against a fresh listing and the protected list first.
- **The registry** (an append-only TSV file, plus one small JSON file per open job with the processes seen so far)
  lets `lanereg` find a job's processes after satq has gone.

More in [docs/reference.md](docs/reference.md#how-it-works) and, function by function, in [docs/api.md](docs/api.md).

## Reference

```
satq run --lane NAME --mem-gb GB --cap SECONDS [options] -- COMMAND [ARGS...]
satq status [--slots N] [--json]                slots, memory, running and waiting jobs
satq log [-n 20] [--lane NAME] [--json]         one row per job
lanereg add --lane L --pid P --cap S [--heartbeat FILE] [--detached] [--note TEXT]
lanereg list [--all] [--lane L] [--heartbeat-min N] [--json]
lanereg reap --stale [--kill] [--lane L] [--heartbeat-min N] [--grace S] [--json]
lanereg end (--pid P | --id ID) [--note TEXT]
```

Main `satq run` options: `--grace` (30 s between SIGTERM and SIGKILL), `--slots`, `--reserve-gb` (4),
`--admit-timeout` (give up with exit 75 if not started by then), `--nice` (15), `--heartbeat FILE` and `--ok-rc`.
Exit codes: the job's own; **124** stopped at the cap; **75** not admitted in time; **127** could not start;
**128+N** satq got signal N (it stops the job first); **70** internal error; **2** usage or setup error. For SAT
solvers (`cadical`, `kissat`, `minisat`, `glucose` and others) the log records exit codes 10, 20 and 0 as `sat`,
`unsat` and `unknown`.

| variable | default | meaning |
|---|---|---|
| `SATQ_HOME` | `$XDG_STATE_HOME/satq`, else `~/.local/state/satq` | logs and registry (created with mode 700) |
| `SATQ_LOCKS` | `$SATQ_HOME/locks` | slot locks: every satq that uses this folder shares the same slots |
| `SATQ_SLOTS` | performance cores, else half the logical CPUs | default `--slots` |
| `SATQ_RESERVE_GB` | 4 | default `--reserve-gb` |
| `SATQ_AGING_S` | 600 | seconds a job may wait before it goes first (newer jobs then leave it a slot and its memory) |
| `SATQ_PROTECT` | none | a regular expression: matching command lines are protected too |

Everything else (every option, the log columns, the JSON fields, how a job's tree is defined, the files, the full
protected list and how it all works) is in [docs/reference.md](docs/reference.md).

## solve_until

`solve_until(S, deadline_s)` gives a PySAT solve a wall-clock limit even when the solver cannot be interrupted. It
calls `S.conf_budget(chunk)` and `S.solve_limited()` in a loop on the same solver object, so learned clauses carry
over, and checks the clock between chunks (100,000 conflicts by default, the last one cut to fit). It returns
`True` (SAT), `False` (UNSAT) or `None` (time is up), prints a heartbeat line every minute, and touches the file in
`LANE_HEARTBEAT` so that `lanereg` can tell a live solve from a hung one. It refuses Lingeling and Kissat (no
budgets, or not incremental) before solving anything, instead of hanging or crashing.

A complete script: save it in the repository folder, or next to a copy of `solve_until.py` (Python looks for
`solve_until` in the script's own folder, not the current one), and run it with PySAT installed:

```python
from pysat.examples.genhard import PHP
from pysat.solvers import Solver
from solve_until import solve_until

S = Solver(name='cadical195', bootstrap_with=PHP(nof_holes=12).clauses)   # PHP(13,12): far too hard for 5 s
r = solve_until(S, 5)        # instead of threading.Timer(5, S.interrupt), which never fires on CaDiCaL
print(r)                     # None: the time is up (True would be SAT, False UNSAT)
S.delete()
```

On the pigeonhole formula PHP(12,11), with PySAT 1.9.dev25, CaDiCaL 1.9.5 stopped 0.06 s after a 3 s deadline.
With a 1 s deadline and 2,000-conflict chunks, 14 of the 17 tested solvers stopped by 1.16 s, Gluecard 4 and
Glucose 4 after 1.47 s and 1.74 s (one of their chunks took over a second), and MapleChrono refuted the formula in
0.81 s. See [docs/solve_until.md](docs/solve_until.md) for the API, the heartbeat callback, the tested solvers and
the measurements.

## Repository map

| path | what it is |
|---|---|
| [`satq`](satq) | the command: `satq run`, `satq status`, `satq log` (a Python script) |
| [`lanereg`](lanereg) | the registry command: `lanereg add`, `list`, `reap`, `end` |
| [`proctree.py`](proctree.py) | code both commands share: process listings and trees, stopping a tree, the protected list, the TSV files and the registry |
| [`solve_until.py`](solve_until.py) | a wall-clock limit for PySAT solves; one file, usable on its own |
| [`examples/`](examples) | runnable examples: `quickstart.sh`, `stale_jobs.sh`, `php_until.py` (PySAT) and `php_cnf.py` (a test formula) |
| [`tests/`](tests) | `test_satq_lanereg.py` (toy jobs, no solver needed) and `test_solve_until.py` (a stand-in solver; PySAT's solvers when installed) |
| [`docs/`](docs) | the guide, worked examples, the command reference, the code reference, solve_until's documentation and the 1.1 design note |
| [`.github/workflows/test.yml`](.github/workflows/test.yml) | CI: the tests and examples on macOS with three versions of Python |
| [`scripts/check-public.sh`](scripts/check-public.sh) | the maintainers' check before publishing (personal data and secrets in files and history); not needed to use satq |
| [`CHANGELOG.md`](CHANGELOG.md), [`CONTRIBUTING.md`](CONTRIBUTING.md) | what changed in each version; how to contribute |
| [`CITATION.cff`](CITATION.cff), [`.zenodo.json`](.zenodo.json) | citation metadata (GitHub's "Cite this repository", Zenodo) |
| [`LICENSE`](LICENSE), [`NOTICE`](NOTICE) | the MIT License, which covers everything in the repository; the copyright and licence summary |

## Documentation

- [docs/guide.md](docs/guide.md): a usage guide: the ideas, setting up a shared Mac, choosing `--mem-gb` and
  `--cap`, sweeps and Python searches, watching jobs, cleaning up, and what to do when something looks wrong.
- [docs/examples.md](docs/examples.md): worked examples with their real output.
- [docs/reference.md](docs/reference.md): every option, exit code, log column, JSON field, setting, file and
  protected process, and how it works.
- [docs/api.md](docs/api.md): the code, module by module, and how the pieces fit together.
- [docs/solve_until.md](docs/solve_until.md): the solve_until API, heartbeats, accuracy and tested solvers.
- [docs/design-1.1.md](docs/design-1.1.md): why a waiting job holds no slot, how admission stays one step, and how
  a big job that has waited long goes first.

## Tests

```bash
python3 -I tests/test_satq_lanereg.py -v     # about 3 minutes; toy jobs only, no solver needed
python3 -I tests/test_solve_until.py -v      # a stand-in solver; with PySAT installed, 17 real solvers as well
```

The satq and lanereg tests use sleeps, short busy loops (two cores for a few seconds) and small Python process
trees that ignore SIGTERM, leave their process group or lose their parent; a harmless process marked through
`SATQ_PROTECT` stands in for a protected one. Each test has its own temporary state and lock folders, so the tests
never touch your slots or logs. They pass on macOS 27 with Python 3.9 (macOS's own) and 3.15, and with PySAT
1.9.dev25 and 1.9.dev26.

## Prior art and credit

- **GNU Parallel** (Ole Tange) limits how many jobs run at once (`-j`), can hold jobs back until enough memory is
  free (`--memfree`), stops jobs after a timeout (`--timeout`), and its `sem` command is a counting semaphore shared
  by separate invocations, the closest relative of satq's slots.
- **task-spooler** (`ts`/`tsp`) and **Pueue** keep a per-user queue in a background server and run a set number of
  queued jobs at once. satq has no server: it runs the job as its own child, so an agent keeps its usual "start in
  the background and wait" pattern and gets the job's output and exit code directly.
- **nq** queues jobs through lock files in a directory, running them one after another.
- **Slurm**, **HTCondor** and other batch schedulers, and `systemd-run` on Linux, rely on cgroups for hard memory
  limits and for stopping a job's whole tree. macOS has no cgroups, which is why satq follows trees by process
  group, parent links and sampling.
- **runsolver** (O. Roussel, JSAT 7(4), 2011), used by solver competitions, and **runlim** (A. Biere and
  T. Jussila) limit a solver's time and memory and stop every process it has started, on Linux. runlim samples the
  processes through `/proc` every 100 ms, much as satq samples a job's tree on macOS through `ps`.
- **`timeout(1)`** signals the command's process group, which a process in a new session or group has left;
  **`ulimit -t`** limits CPU time per process, not wall time.
- **PySAT** (A. Ignatiev, A. Morgado and J. Marques-Silva, "PySAT: A Python Toolkit for Prototyping with SAT
  Oracles", SAT 2018) provides the interface `solve_until` builds on; credit for the solvers themselves goes to the
  authors of CaDiCaL, Glucose, Lingeling, Maplesat, MergeSat, MiniSat and the others PySAT wraps.
- The SAT solver exit codes (10 SAT, 20 UNSAT) follow the SAT Competition's convention.
- The test formula in `examples/php_cnf.py` is the pigeonhole principle; that every resolution refutation of it has
  exponential size is due to A. Haken ("The intractability of resolution", Theoretical Computer Science 39, 1985).

satq was written by Jon Radoff with AI coding agents, for a machine where several of them run solver jobs side by
side.

## How to cite

If satq helps your work, please cite it. [CITATION.cff](CITATION.cff) has the details, and GitHub's "Cite this
repository" button formats them. In BibTeX:

```bibtex
@software{radoff_satq_2026,
  author  = {Radoff, Jon},
  title   = {satq: a machine-wide job queue for solver runs on macOS},
  year    = {2026},
  month   = dec,
  version = {1.1.0},
  doi     = {10.5281/zenodo.25028345},
  url     = {https://github.com/metavert-io/satq}
}
```

## Licence

Everything in this repository is licensed under the [MIT License](LICENSE), © 2026 Metavert LLC: the commands and
Python modules, the tests, the examples, the scripts, the CI configuration and the documentation (this README,
[CHANGELOG.md](CHANGELOG.md), [CONTRIBUTING.md](CONTRIBUTING.md) and everything in [docs/](docs/)) alike.

There are no exceptions: the repository contains no third-party code or text, so no file in it is under another
licence. PySAT and the SAT solvers named here (CaDiCaL and the others) are separate projects under their own
licences; you install them yourself, and none of their code is included ([NOTICE](NOTICE)).

## Contributing

Issues and pull requests are welcome. [CONTRIBUTING.md](CONTRIBUTING.md) says how to run the tests and the checks,
and what the code keeps to (standard library only, Python 3.9, macOS); [CHANGELOG.md](CHANGELOG.md) lists what
changed in each version. Contributions are accepted under the MIT License, like everything else here.
