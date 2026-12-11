# satq and lanereg: reference

`satq -h` and `lanereg -h` print an overview, `satq run -h`, `lanereg reap -h` and so on list a command's options,
and `--version` prints the version. Both commands' own messages go to stderr, prefixed `satq:` or `lanereg:`.
For a gentler introduction see the [guide](guide.md); for runs with their output, the [worked examples](examples.md);
for the code, the [module reference](api.md).

- [satq run](#satq-run)
- [satq status](#satq-status)
- [satq log](#satq-log)
- [lanereg](#lanereg)
- [Configuration](#configuration)
- [Files](#files)
- [Protected processes](#protected-processes)
- [How it works](#how-it-works)

## satq run

```
satq run --lane NAME --mem-gb GB --cap SECONDS [options] -- COMMAND [ARGS...]
```

| option | default | meaning |
|---|---|---|
| `--lane NAME` | required | a label for this line of work: 1 to 80 characters from `A-Z a-z 0-9 . _ : @ / + -`, starting with a letter or digit |
| `--mem-gb GB` | required | memory the job may need at its peak |
| `--cap SECONDS` | required | hard wall-clock cap, counted from the moment the job starts |
| `--grace SECONDS` | 30 | time between SIGTERM and SIGKILL |
| `--slots N` | `SATQ_SLOTS`, else performance cores | slots shared by every satq using the same lock folder |
| `--reserve-gb GB` | `SATQ_RESERVE_GB`, else 4 | memory always left free |
| `--admit-timeout SECONDS` | wait as long as it takes | give up (exit 75) if the job has not started by then; 0 = one try |
| `--mem-recheck SECONDS` | 15 | how often a job waiting for memory checks it again (a job that goes first checks every 2 seconds; while more than `--mem-recheck` / 0.25 jobs wait, each checks less often) |
| `--nice N` | 15 | niceness of the job (0 to 20; a job never runs nicer than satq itself) |
| `--heartbeat FILE` | none | a file the job touches while it is alive, exported as `LANE_HEARTBEAT` and registered for `lanereg` |
| `--ok-rc CODES` | | comma-separated exit codes logged as `ok`; all other codes are logged as `fail` |

Put the command after `--`. satq refuses to run a [protected program](#protected-processes) (exit 2), since it
would not be allowed to stop it at the cap.

What it does:

1. **Waits for a slot and for memory, holding no slot.** Every 2 seconds it looks at slots 0 to N-1, each an
   `flock` on `$SATQ_LOCKS/satq-slot<k>`. If one is free and a memory check is due (every `--mem-recheck` seconds, or
   less often while many jobs wait), it checks whether free + inactive + speculative memory (`vm_stat`), minus what
   admitted satq jobs may still grow into (each one's `--mem-gb` minus the resident memory of its process group; in
   full before the job has started, or if `ps` fails), is at least `--mem-gb` plus `--reserve-gb`. It looks without
   the admission lock (`$SATQ_LOCKS/satq-admit.lock`), and takes it only to be admitted (at its first try, when it
   sees a free slot after waiting for one, or when its look found room): it checks again and, if there is room, takes
   the slot and records its admission in the slot file before it releases the lock; if not, it records what it lacks
   (shown by [satq status](#satq-status)) before it releases the lock. Jobs that are still waiting reserve nothing.
2. **Goes first once it has waited long.** A job that has waited longer than `SATQ_AGING_S` seconds (600) goes
   first: a job that came after it is admitted only if, once admitted, it leaves it a free slot (among its `--slots`)
   and its memory; given a choice of free slots, it takes one the old job cannot use. Only the oldest such job goes
   first, and only while its satq is still checking (every 2 seconds) and if it would fit once the running satq jobs
   have ended. Each waiting satq has a ticket, `satq-wait-<pid>` in the lock folder, which tells the others what it
   waits for and since when. How long a job has waited is measured on the uptime clock, so setting the date or an NTP
   correction does not change it.
3. **Runs the job** at nice `--nice`, in its own session and process group, and registers it in the lane registry
   (see [lanereg](#lanereg)). The job inherits the slot's lock, so the slot stays taken while the job's main process
   lives, even if satq itself is killed. Children the job starts hold it only if they inherit the file descriptor
   (Python's `subprocess` closes it by default; a shell's `&` keeps it). The job's environment gets `SATQ_LANE`,
   `SATQ_SLOT`, `SATQ_CAP`, and `LANE_HEARTBEAT` if `--heartbeat` is given. A job that exits at once is registered
   all the same, in case it left processes behind.
4. **Watches and stops it.** satq samples the job's tree (every second for the first 10 seconds, then every 5),
   recording every process it finds. At `--cap` seconds it sends SIGTERM and SIGCONT to the job's process group and
   to every process of the tree, including those that moved to a new session or group; after `--grace` seconds,
   SIGKILL to whatever is left. Processes a job leaves behind when it exits by itself are stopped the same way. If
   satq gets SIGTERM, SIGINT or SIGHUP before the job has ended, it stops the job the same way, with at most 10
   seconds of grace from then on.
5. **Logs a row** to `$SATQ_HOME/satq.tsv` (see [satq log](#satq-log)) and marks the job ended in the registry. If
   anything may have survived (a protected process, a failed `ps`, a job that could not be reaped), the registry
   entry stays open for `lanereg reap`.

Exit codes:

| code | meaning |
|---|---|
| the job's own | the job ran to its end |
| 124 | stopped at the cap |
| 75 | not admitted within `--admit-timeout` |
| 127 | the command could not be started |
| 128+N | satq got signal N while the job waited, ran or was being stopped (it stops the job first) |
| 70 | internal error (a job that had started was stopped first) |
| 2 | usage or setup error (bad options or settings, a protected program, not macOS) |

The log's status column tells these apart from a job that exits with 124 itself: `ok`, `fail`, `capped`,
`admit-timeout`, `aborted`, `spawn-error` or `error`. For SAT solvers, exit codes 10, 20 and 0 are outcomes, not
failures (the SAT Competition's convention), and are logged as `sat`, `unsat` and `unknown`; any other code is
`fail`. satq recognises `cadical`, `kissat`, `kissat_mab`, `lingeling`, `plingeling`, `treengeling`, `minisat`,
`glucose`, `glucose-syrup`, `cryptominisat`, `cryptominisat5`, `cadiback`, `picosat` and `maplesat`, also behind
the wrappers `nice`, `env`, `stdbuf`, `timeout`, `gtimeout`, `time`, `taskpolicy` and `caffeinate`. `--ok-rc`
overrides all of this. satq's own exit code is always the job's.

One satq job is one slot: a job that runs k solvers at once should be k satq jobs.

## satq status

```
satq status [--slots N] [--json]
```

Shows each slot (free, or busy with its lane, job, satq process, `--mem-gb`, current resident memory, time running and
command), the jobs still waiting (for a slot or for memory), and memory: what is available and how much of it is
promised to running jobs. Each job is counted once, in its slot or as waiting: a waiting job holds no slot, and `satq
status` reads the slots and the waiting jobs under the admission lock, so it never sees an admission half-way (it waits
at most 2 seconds for the lock, then reads without it). A job is listed as waiting once its first check, which it makes
under that lock (at once, unless the lock is busy), has ended without admitting it, with what it last found lacking: a
check under the lock records that before letting the lock go, and a look without the lock right after the look. So `satq
status` never shows a phase the job has not found, though for an instant after a look it may still show the one from
before. It lists the processes after it has read the slots, so a job admitted meanwhile is shown alive. A busy slot
whose satq has died shows `satq <pid> (dead: cap not enforced)`: its job runs on without a cap, and `lanereg reap
--stale` lists it. A slot held by a job of satq 1.0 that is still waiting for memory (1.0 waited in its slot) shows
`waiting for memory` instead of the time running.

`--json` prints an object with `utc`, `locks` (the lock folder), `busy` (number of busy slots), `available_gb`,
`promised_gb`, `slots` and `waiting`. Each slot has `slot` and `busy`; a busy one also has `satq_pid`, `satq_alive`,
`lane`, `mem_gb`, `cap_s`, `since`, `cmd` and, once admitted, `admitted_utc`, `avail_gb` and `promised_gb` (what
memory looked like at admission), and once started, `job_pid`, `job_lstart`, `job_alive` and `rss_gb`. Each waiting
job has `satq_pid`, `lane`, `mem_gb`, `cap_s`, `cmd`, `since` and `phase`, what it last found lacking: `waiting for a
slot` (also when the free slot is kept for a job that goes first) or `waiting for memory`. `busy` plus the number of
waiting jobs is the number of jobs, leaving out any that have not made their first check yet.

Exit code: 0, or 1 if `ps` fails.

## satq log

```
satq log [-n 20] [--lane NAME] [--json]
```

The last `-n` rows (0: all) of `$SATQ_HOME/satq.tsv`, one per job, optionally of one lane. The columns:

| column | meaning |
|---|---|
| `start_utc`, `end_utc` | when the job started (or, if it never started, when satq was called) and when satq finished |
| `lane` | the job's lane |
| `status` | see [satq run](#satq-run) |
| `rc` | the job's own exit code (128+N if it died of signal N; -1 if it could not be reaped); for a job that never started, satq's exit code (75, 127 or 128+N) |
| `wall_s` | seconds from the job's start to its end (0 if it never started) |
| `wait_s` | seconds from the call to the job's start, waiting for a slot and for memory |
| `cap_s`, `mem_gb` | the job's `--cap` and `--mem-gb` |
| `maxrss_mb` | the largest single process among the job and the children it waited for (from `wait4`) |
| `peak_tree_rss_mb` | the largest sum over all the job's processes at one sample (blank for jobs shorter than a second) |
| `cpu_s` | user + system CPU seconds of the same processes as `maxrss_mb` |
| `slot`, `pid` | the slot it used and the job's process id |
| `cwd`, `cmd` | the working folder and the command line |

`--json` prints the rows as a list of objects with these keys (all values are strings). Exit code: 0 (a missing log
is an empty one).

## lanereg

```
lanereg add --lane L --pid P --cap S [--heartbeat FILE] [--detached] [--note TEXT]
lanereg list [--all] [--lane L] [--heartbeat-min N] [--json]
lanereg reap --stale [--kill] [--lane L] [--heartbeat-min N] [--grace S] [--json]
lanereg end (--pid P | --id ID) [--note TEXT]
```

A registry of long-running jobs, each under a lane, so that stale ones can be found, and stopped, after the agent
that started them has gone. satq registers and ends its own jobs; `lanereg add` registers jobs started some other
way.

- **add** registers a running process with a cap in seconds (0 = none) and optionally a heartbeat file the job
  touches while it is alive (`solve_until` does, given `LANE_HEARTBEAT`). It prints the entry's id. Register a job
  right after starting it. It refuses: other users' processes; [protected processes](#protected-processes); its own
  ancestors and the leader of its own process group (their trees hold the caller's other work); and a process whose
  parent has already exited (ppid 1), unless `--detached` says it is meant to run on its own. A job started with `&`
  in an agent's shell loses its parent when that shell exits, so either start it with `satq run` or register it with
  `--detached` (the cap and the heartbeat still apply). Registering the same process again prints the same id.
- **list** shows the registered jobs that are still running (`--all`: also those that have exited or ended; an
  ended entry whose processes are still alive shows as `ended*`).
- **reap --stale** lists the running jobs that are stale, with the reasons: past twice their cap (counted from the
  process's start); a heartbeat file older than `--heartbeat-min` minutes (30; the age never counts from before
  registration, so an old or missing file starts fresh); or a process whose parent has died (ppid 1; for a
  `--detached` job, its own process may have ppid 1). It stops nothing.
- **reap --stale --kill** stops every job it lists, whole tree: SIGTERM, `--grace` seconds (30), SIGKILL. Check the
  list first, or narrow it with `--lane`. A job is marked ended only once none of its processes is left; otherwise it
  stays registered and `reap` exits 1. A tree that holds the reaper's own ancestors is never stopped.
- **end** marks a job as no longer tracked, by `--pid` or `--id`.

**A job's tree** is: the registered process, if it is still the same process (pid and start time); if it was a
process-group leader when registered (every satq job is), the members of its group, but only while that leader
still exists (running, or exited and not yet reaped); every process recorded for the job (by satq's samples and by
`add`, `list` and `reap`) that is still the same process; and the descendants of all of these. A group whose leader
is gone is never adopted by its number alone, since by then the number may belong to someone else. So the children
of a dead process are found only if they were recorded while it lived: for long jobs not started through satq, run
`lanereg list` now and then. A registered process that is not a group leader (`$!` in a non-interactive shell, for
example) is followed through its own children and the recorded processes, never by group.

`--json` (list and reap) prints a list of objects: the registry fields `utc` (registration time), `event` (`add`),
`id`, `lane`, `pid`, `pgid`, `leader`, `lstart` (start time as `ps` prints it), `cap_s`, `heartbeat`, `detached`,
`source` (`satq` or `manual`), `supervisor` (the registering process's parent, or satq's pid), `cmd`, `note` and
`ended` (the end row, or null); and the state fields `state` (`running`, `exited`, `ended`, `ended*`), `reasons` (why
it is stale), `procs` (number of live processes in its tree), `rss_mb`, `age_s`, `hb_age_s`, `ppid`, `orphans` and,
for ended entries, `end` (the note they ended with). With `--kill`, also `killed` (true or false), and `left` or
`refused` saying why a job was not shown to be stopped.

Exit codes: 0 done; 1 refused, nothing to end, `ps` failed, or (`reap --kill`) some processes are left; 2 usage.

## Configuration

All settings are environment variables; none is required.

| variable | default | meaning |
|---|---|---|
| `SATQ_HOME` | `$XDG_STATE_HOME/satq` (if that is an absolute path), else `~/.local/state/satq` | state folder, created with mode 700 |
| `SATQ_LOCKS` | `$SATQ_HOME/locks` | lock folder: every satq that uses it shares the same slots |
| `SATQ_SLOTS` | performance cores, else half the logical CPUs | default for `--slots` |
| `SATQ_RESERVE_GB` | 4 | default for `--reserve-gb` |
| `SATQ_AGING_S` | 600 | seconds a job may wait before it goes first: newer jobs then start only if they leave it a free slot and its memory (0: the oldest waiting job always goes first) |
| `SATQ_PROTECT` | none | a Python regular expression; processes whose command line it matches (`re.search`) are protected too |
| `SATQ_PS` | `/bin/ps` | the `ps` program (the tests use it to simulate a failing or hanging `ps`) |
| `SATQ_VM_STAT` | `/usr/bin/vm_stat` | for tests only: the `vm_stat` program (the tests point it at one that reports a fixed amount of free memory) |

Slots are per lock folder, so by default every agent running as the same macOS user shares them. On Apple silicon
the default slot count is the number of performance cores (`sysctl hw.perflevel0.physicalcpu`), so solver jobs never
have to run on efficiency cores; elsewhere it is half the logical CPUs. Set `SATQ_SLOTS` once, in the environment
every agent inherits, if you want another limit; a job that passes a larger `--slots` can use the extra slots.

Passed to every job: `SATQ_LANE`, `SATQ_SLOT`, `SATQ_CAP`, and `LANE_HEARTBEAT` (with `--heartbeat`).

## Files

In `$SATQ_HOME`:

| file | contents |
|---|---|
| `satq.tsv` | one row per job (see [satq log](#satq-log)), with a header line |
| `lanes.tsv` | the registry: append-only `add` and `end` rows |
| `lanes-seen/<id>.json` | the processes (pid and start time) recorded for each open entry |
| `run/satq-<pid>.json` | what each satq that is still waiting is waiting for (for `satq status`) |

In `$SATQ_LOCKS`: `satq-slot0`, `satq-slot1`, ... (each holds the details of the job in that slot),
`satq-admit.lock`, and a ticket `satq-wait-<pid>` for each satq that is waiting (what it waits for and since when;
its satq keeps it locked, and the ticket of a satq that has died is removed by the next one that looks).

The TSV files are written under an exclusive `flock` and read under a shared one. They grow without limit; trim
them when you like, but keep `lanes.tsv` while jobs are registered.

## Protected processes

Never signalled by satq or lanereg, whatever the registry says, and never run as a satq job:

- pid 0 and 1, the running satq or lanereg itself and all its ancestors (so never the agent or shell that started it);
- other users' processes;
- programs under `/System/`, `/usr/libexec/`, `/usr/sbin/`, `/sbin/` and `/Library/Apple/`;
- programs named `launchd`, `sshd`, `sshd-session`, `mosh-server`, `tailscaled`, `Tailscale`, `login`, `loginwindow`,
  `WindowServer`, `Finder` or `Dock`, and sshd's per-connection processes (`sshd: user@ttys001`);
- apps in `/Applications` or `~/Applications`, except Xcode's toolchains (a job may well run its compiler);
- AI coding agents: programs named `claude`, `codex`, `gemini`, `cursor-agent`, `aider` or `opencode`, and those
  names as the script an interpreter runs (`node /opt/homebrew/bin/gemini`, as a `#!` line starts it);
- anything `SATQ_PROTECT` matches, for example `SATQ_PROTECT='my-server|backup\.sh'`.

If a protected process turns up in a job's tree, it is left alone and reported (`not signalled (protected)`), and the
job's registry entry stays open. The one exception: if `ps` fails, satq signals its own job's process group without
a listing, and so without the protection check; that group holds only processes the job started.

## How it works

- **Slots** are files in the lock folder. The job is started with its slot's descriptor open (`pass_fds`), so the
  kernel releases the slot only when the last holder exits.
- **Admission** is one step under `satq-admit.lock`: satq reads the slot files, reads `vm_stat`, takes one `ps`
  listing (if a job has started), adds up what every admitted job may still grow into, applies the aging rule, and
  takes a free slot (an exclusive `flock`) and writes its admission into the slot file before it releases the lock.
  Two jobs therefore never count the same free memory, and a waiting job never holds a slot. A job waiting for
  memory goes through the same steps without the lock, taking nothing, and takes the lock only when that look finds
  room; a job waiting for a slot takes the lock as soon as it sees one free, so the first to get the lock takes the
  slot if it fits, and the others find it taken at a glance. Looks at slots use a shared `flock`, let go at once; a
  job waits at most 2 seconds for the lock at a time (one whose look found room keeps trying for it without looking
  again) and gives `vm_stat` and `ps` at most 10 seconds each. Its memory checks come every `--mem-recheck` seconds,
  or every 0.25 seconds times the number of jobs waiting if that is longer, plus up to a tenth at random. satq 1.0
  checks memory and records admissions under the same lock, in the same slot-file format, so 1.0 jobs still running
  during an upgrade are counted as before (a 1.0 job still waits for memory in its slot).
- **Aging.** Waiting satq processes find each other through their tickets (`satq-wait-<pid>`, made under the lock
  and kept locked while the satq waits, so a dead satq's ticket is recognised by its free lock). A job that has
  waited longer than `SATQ_AGING_S` goes first: newer jobs are admitted only if they leave it a free slot and its
  memory, taking a slot it cannot use when they have the choice. Only the oldest such job goes first, it checks
  every 2 seconds, it loses its turn if its satq has not checked for 60 seconds (stopped with Ctrl-Z, say) or its
  ticket is dated more than 5 seconds ahead (the clock was set back since), and it gets no turn if it would not fit
  even once the running satq jobs have ended. A job works out whether it goes first
  as the newer jobs do, at each memory check, as soon as it has waited `SATQ_AGING_S` and when an older job that went
  first has started or gone; a newer job that held back tries again as soon as another slot is free or that job has
  gone. Waiting time is measured on the uptime clock (`CLOCK_UPTIME_RAW`), which no change of the date moves. While
  the old job goes first and does not fit yet, the machine drains: see the [design note](design-1.1.md) for the
  trade-off.
- **Identity.** A process is its pid plus its start time (`ps` lstart, to the second). macOS hands out pids in
  sequence, so a pid comes back only after the whole pid space (about 100,000) has been used, which on a machine
  busy with short-lived processes can take as little as half an hour. Every signal is checked against a listing
  taken just before it, so a wrong process could only be hit if its pid were reused in that moment: best effort, not
  a kernel guarantee.
- **Waiting for the job** uses kqueue's process-exit event, so satq wakes at once when the job exits and otherwise
  only to sample. It reaps the job's leader only after it has finished stopping the tree, which keeps the job's
  process group id pinned (unusable by anyone else) meanwhile.
- **Stopping** works on a set that only grows: the job's group, every process seen in earlier samples that is still
  the same process, and all descendants of these, recomputed from a fresh listing every half second during the grace
  period, so children started during the grace period are caught too. Each `ps` call is limited to the time left in
  the current phase (at most 10 seconds), so a hanging `ps` cannot stretch the grace period much.
- **The escape case.** A process that leaves the job's process group *and* loses its parent between two samples is
  re-parented to launchd before satq has seen it, so nothing links it to the job any more. Doing only one of the two
  is not enough to escape.
- **The registry** is an append-only TSV file plus one small JSON file per open entry with the process identities
  seen so far (merged under a per-entry lock, so satq's samples and lanereg never drop each other's records), so
  `lanereg` can find a job's processes after satq has gone.

The code is four files: `satq` and `lanereg` (the commands), `proctree.py` (process listings, trees, the stopping
loop, the registry and the protected list) and `solve_until.py` (see [solve_until.md](solve_until.md)).
