# Using satq: a guide

This guide is for people setting satq up on a Mac where several agents (or people) run solver jobs. It assumes satq
and lanereg are installed as in the [README](../README.md#install) and on your `PATH`. For every option see the
[reference](reference.md); for runs with their real output see the [worked examples](examples.md).

- [The ideas](#the-ideas)
- [Setting up a shared Mac](#setting-up-a-shared-mac)
- [Choosing --mem-gb, --cap and --grace](#choosing---mem-gb---cap-and---grace)
- [Running jobs](#running-jobs)
- [Python searches with solve_until](#python-searches-with-solve_until)
- [Watching jobs](#watching-jobs)
- [Stopping jobs and cleaning up](#stopping-jobs-and-cleaning-up)
- [When something looks wrong](#when-something-looks-wrong)
- [Uninstalling](#uninstalling)

## The ideas

- **A job** is one command run by `satq run`, together with every process it starts: the job's *tree*.
- **A lane** is a label you choose for a line of work, such as `--lane php-sweep`. `satq status`, `satq log` and
  `lanereg` show it and can filter by it. 1 to 80 characters from `A-Z a-z 0-9 . _ : @ / + -`, starting with a
  letter or a digit.
- **A slot.** At most N satq jobs run at once on the machine, one per slot. A job waits for a free slot and for
  memory together, and holds no slot while it waits. Slots belong to a lock folder, so by default every agent and
  shell of one macOS user shares them.
- **The memory gate.** `--mem-gb` is what the job may need at its peak. The job starts once the memory that is
  available (free + inactive + speculative, from `vm_stat`), minus what the jobs already running may still grow
  into, covers its `--mem-gb` plus a reserve (`--reserve-gb`, 4 GB by default).
- **Going first.** Smaller jobs may start ahead of a big one that is waiting for memory, but once a job has waited
  10 minutes (`SATQ_AGING_S`), it goes first: jobs that came after it start only if they leave it a free slot and its
  memory, so the machine drains until it fits.
- **The cap.** `--cap` seconds after the job started, every process of its tree gets SIGTERM; `--grace` seconds
  later (30 by default), SIGKILL. satq then exits 124.
- **The registry.** satq registers every job under its lane, with the processes it has seen in its tree, so that
  `lanereg` can find the job again after satq, or the agent that started it, has gone.
- **A heartbeat file** (optional) is a file the job touches while it is alive. `lanereg reap --stale` treats one
  that has not been touched for 30 minutes as a sign of a hung job. `solve_until` touches it for you.
- **The state folder**, `~/.local/state/satq` by default, holds the log (`satq.tsv`), the registry (`lanes.tsv` and
  `lanes-seen/`), the jobs still waiting (`run/`) and the slot locks (`locks/`).

## Setting up a shared Mac

Install satq once for each macOS user that runs jobs. All of that user's agents and shells then share the same
slots, logs and registry.

**The number of slots.** By default it is the number of performance cores (so solver jobs never have to run on
efficiency cores), else half the logical CPUs. Check what your Mac has:

```bash
sysctl -n hw.perflevel0.physicalcpu hw.logicalcpu
```

To choose another number for everyone, set `SATQ_SLOTS` where every shell reads it, including the non-interactive
shells agents start. For zsh, macOS's default shell, that is `~/.zshenv`:

```bash
echo 'export SATQ_SLOTS=4' >> ~/.zshenv
```

A job that passes a larger `--slots` can still use the extra slots, so keep `--slots` out of the instructions you
give agents.

**How long a big job waits before it goes first.** 10 minutes by default. If your jobs mostly run for hours, a
longer wait keeps the machine busier; if big jobs matter more than throughput, a shorter one starts them sooner (0:
the job that has waited longest always goes first). Set it for everyone in the same file:

```bash
echo 'export SATQ_AGING_S=1800' >> ~/.zshenv
```

**Protecting your own services.** satq and lanereg never signal system, desktop and remote-access programs or AI
coding agents (the full list is in the [reference](reference.md#protected-processes)). If the Mac runs services of
your own that a job might start or that might be mistaken for part of one, protect them with a regular expression
over their command lines, in the same file:

```bash
echo "export SATQ_PROTECT='my-server|backup\.sh'" >> ~/.zshenv
```

**Telling your agents.** Put the block from the README's [Using it from agents](../README.md#using-it-from-agents)
section in your agents' instruction files (`AGENTS.md`, `CLAUDE.md`, `GEMINI.md`).

**A regular look for stale jobs.** `lanereg reap --stale` only lists, so it is safe to run unattended. For example,
this line in your crontab (`crontab -e`) writes the list to a file every half hour; read it now and then, and stop
what you agree with by hand. The file goes in the state folder, which satq and lanereg create the first time they
run, so on a new account run `lanereg list` once before adding the line:

```
*/30 * * * * $HOME/.local/bin/lanereg reap --stale >> $HOME/.local/state/satq/stale.txt 2>&1
```

## Choosing --mem-gb, --cap and --grace

- **`--mem-gb`**: the job's peak memory, estimated high. satq admits jobs by it but does not stop a job that grows
  past it (macOS has no cgroups). For a job you have run before, `satq log` shows what it took: `tree_mb`
  (`peak_tree_rss_mb` in the file and in `--json`) is the largest total over all its processes at one sample,
  `maxrss_mb` the largest single process.
- **`--cap`**: the longest you would ever let this job run, in seconds. Past twice its cap, a job counts as stale
  for `lanereg`.
- **`--grace`**: how long a job has, after SIGTERM, to write its statistics or finish writing a proof before
  SIGKILL. 30 seconds by default.
- **`--nice`**: jobs run at niceness 15 by default, so the agents' own work stays responsive.
- **`--admit-timeout`**: for a script that would rather give up than wait. satq then exits 75 if the job has not
  started in time; 0 means one try.
- **`--reserve-gb`**: memory that is always left free (4 GB by default, or `SATQ_RESERVE_GB`).

## Running jobs

Put the command after `--`. satq passes its exit code through and adds a row to the log:

```bash
satq run --lane env-demo --mem-gb 0.1 --cap 10 -- sh -c 'echo "lane $SATQ_LANE, slot $SATQ_SLOT, cap $SATQ_CAP"'
```

The job's environment gets `SATQ_LANE`, `SATQ_SLOT`, `SATQ_CAP` and, with `--heartbeat FILE`, `LANE_HEARTBEAT`.
Its output goes wherever satq's goes; satq's own messages go to stderr, prefixed `satq:`.

- **One satq job is one slot.** A job that runs k solvers at once should be k satq jobs.
- **Exit codes** are the job's own, except: 124 stopped at the cap, 75 not admitted in time, 127 could not start,
  128+N satq got signal N, 70 internal error, 2 usage or setup error. The log's `status` column tells these apart
  from a job that itself exits with, say, 124.
- **SAT solvers** exit 10 (SAT), 20 (UNSAT) or 0 (unknown) by the SAT Competition's convention. For the solvers
  satq knows (`cadical`, `kissat`, `minisat`, `glucose` and [others](reference.md#satq-run)) the log records these
  as `sat`, `unsat` and `unknown` instead of `fail`. For other programs, `--ok-rc 0,1` says which exit codes count
  as `ok`.
- **Sweeps.** Every waiting satq is a small Python process that looks for a slot every 2 seconds. For thousands of
  jobs, feed them through `xargs -P` (see the [README](../README.md#more-examples)) rather than starting them all
  at once.
- **Jobs that start other jobs.** Children of the job are part of its tree and are stopped at the cap. Work the job
  hands to a running service (`open -a`, `launchctl`, a request to a server) is not.

## Python searches with solve_until

A Python script that calls a SAT solver through PySAT can put a time limit on each call with
[`solve_until`](solve_until.md), which works even for solvers whose `interrupt()` does nothing. Under `satq run
--heartbeat FILE`, `solve_until` touches that file at every heartbeat, so `lanereg` can tell a live search from a
hung one:

```bash
satq run --lane search --mem-gb 1 --cap 300 --heartbeat "$PWD/search.hb" -- python3 search.py
```

with `search.py` as in the [README](../README.md#more-examples). Two limits then apply: the one inside the script
(`solve_until`'s deadline, checked between chunks of conflicts) and satq's cap on the whole process, which holds
even if the script hangs outside the solver.

## Watching jobs

```bash
satq status                         # slots, memory, running and waiting jobs
satq status --json                  # the same, for scripts
satq log -n 20                      # the last 20 jobs
satq log --lane search -n 0         # every job of one lane
lanereg list                        # registered jobs that are still running
lanereg list --all                  # also those that have exited or ended
```

A busy slot whose satq has died shows `(dead: cap not enforced)`: its job runs on without a cap, and `lanereg reap
--stale` lists it.

## Stopping jobs and cleaning up

- **Stopping one job early.** Press Ctrl-C in satq's terminal, or send it SIGTERM (`kill` with satq's pid, from
  `satq status`). satq stops the job's whole tree first (SIGTERM, at most 10 seconds of grace, SIGKILL), logs
  `aborted` and exits 128+N (130 for Ctrl-C, 143 for SIGTERM). A satq that is still waiting gives up the same way,
  with nothing to stop.
- **Stale jobs.** `lanereg reap --stale` lists the running jobs that are past twice their cap, whose heartbeat file
  has gone quiet, or whose processes have lost their parent; it stops nothing. `lanereg reap --stale --lane L
  --kill` stops those of lane L: SIGTERM, `--grace` seconds (30), SIGKILL, whole tree. A job stays registered until
  none of its processes is left.
- **Jobs started without satq** can be registered with `lanereg add` right after they start (see the README); then
  the same cleanup applies to them.
- **Ending an entry by hand.** `lanereg end --id ID` (or `--pid P`) stops tracking a job you will deal with
  yourself.
- **The log files** `satq.tsv` and `lanes.tsv` grow without limit. Trim them when you like, but keep `lanes.tsv`
  while jobs are registered.

## When something looks wrong

| you see | what it means and what to do |
|---|---|
| `satq: all N slots busy, waiting` for a long time | every slot holds a job. `satq status` shows which; if a slot's satq is `dead`, its job runs on without a cap until `lanereg reap --stale --kill` stops it |
| `satq: waiting for memory: need X GB + 4.0 GB reserve; available Y GB, of which Z GB is promised` | available memory minus what running jobs may still take is below `--mem-gb` plus the reserve. Wait, lower an overestimated `--mem-gb`, or pass `--admit-timeout` to give up. The job holds no slot meanwhile |
| `satq: waiting: satq N (lane L) has waited 0:12:00 and goes first` | an older job has waited longer than `SATQ_AGING_S`, so newer jobs start only if they leave it a free slot and its memory. Running jobs drain until it fits; `satq status` shows it among the waiting jobs |
| exit 75 and `a free slot and enough memory were found too late to start the job` | room turned up just as `--admit-timeout` ran out: the last check found it but ended after the timeout. Run the job again, or give it a longer `--admit-timeout` |
| `satq run: refusing to run X: it is an agent, system or service program` | satq would not be allowed to stop X at the cap, so it does not start it. Run the solver itself, not the agent or app around it |
| exit 2 and `satq runs on macOS only` | satq needs macOS (kqueue, `vm_stat`, the BSD `ps`) |
| exit 2 and `SATQ_SLOTS must be a whole number` (or `SATQ_RESERVE_GB`, `SATQ_PROTECT`) | fix the setting in your environment |
| `satq: warning: the job may not be fully stopped` | something survived the cap: a protected process, or `ps` failed. The job stays registered; check `lanereg list --all` and `lanereg reap --stale` |
| `lanereg: pid N has no parent any more (ppid 1)` on `lanereg add` | register jobs right after starting them, or pass `--detached` if the job is meant to run on its own |
| a job was capped sooner than you meant | `--cap` is in seconds (`--cap 3600` is an hour), counted from the moment the job starts, not from when satq was called |

## Uninstalling

Delete the two links (`~/.local/bin/satq` and `~/.local/bin/lanereg`), the clone (`~/.local/share/satq`) and the
state folder with the logs and the registry (`~/.local/state/satq`), and remove any `SATQ_*` lines you added to
`~/.zshenv` (and the `PATH` line, if nothing else in `~/.local/bin` needs it).
