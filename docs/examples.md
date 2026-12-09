# Worked examples

Each example shows commands and the output they gave on an Apple-silicon Mac with six performance cores; your
process ids, times and memory figures will differ. They assume satq and lanereg are installed as in the
[README](../README.md#install) and on your `PATH`, and run from an empty folder of your own:

```bash
mkdir -p ~/satq-examples && cd ~/satq-examples
```

Examples 1 to 3 and 6 need nothing else and take seconds. Example 4 needs CaDiCaL (`brew install cadical`), and
example 5 needs PySAT, with its virtual environment active (see the README's [Install](../README.md#install)).

The jobs go into your normal state folder, so they show up in your `satq log`, under lanes that start with `ex-`. To
keep them apart, first run `export SATQ_HOME=$(mktemp -d)` in the same shell: the examples then also get slots of
their own.

1. [A job whose child leaves its process group is still stopped at the cap](#1-a-job-whose-child-leaves-its-process-group-is-still-stopped-at-the-cap)
2. [Not enough memory: the job never starts](#2-not-enough-memory-the-job-never-starts)
3. [satq refuses what it could not stop](#3-satq-refuses-what-it-could-not-stop)
4. [A sweep with CaDiCaL, summed up from the log](#4-a-sweep-with-cadical-summed-up-from-the-log)
5. [A search you can stop with a file](#5-a-search-you-can-stop-with-a-file)
6. [The agent died: finding and stopping its job](#6-the-agent-died-finding-and-stopping-its-job)

## 1. A job whose child leaves its process group is still stopped at the cap

The job is a Python process that starts a child, and the child moves to a session of its own with `setsid()`, as
solver workers and daemons do. A signal to the job's process group would no longer reach the child; satq has seen
it in the job's tree, through its parent, and stops it too.

```console
$ satq run --lane ex-tree --mem-gb 0.1 --cap 3 --grace 5 -- python3 -c 'import subprocess, sys, time; subprocess.Popen([sys.executable, "-c", "import os, time; os.setsid(); time.sleep(600)"]); time.sleep(600)'; echo "exit $?"
satq: slot 0, lane ex-tree, job pid 19604, cap 3s: python3 -c 'import subprocess, sys, time; subprocess.Popen([sys.executable, "-c", "import os, time; os.setsid(); time.sleep(600)"]); time.sleep(600)'
satq: cap of 3s reached: stopping the job (SIGTERM, SIGKILL after 5s)
satq: SIGTERM to 2 process(es): 19604 19606
satq: capped: rc 143, 3.6s
exit 124
$ lanereg list --all --lane ex-tree
id                 lane                 pid state          age       cap    hb_age procs   rss_mb  stale reasons | cmd
19604.1796781190   ex-tree            19604 ended      0:00:04   0:00:03         -     0      0.0  python3 -c import subprocess, sys, time; subprocess.Popen([sys.executa
```

Two processes got SIGTERM: the job (19604) and its child in the other session (19606). The registry entry is
`ended` with no processes left; had anything survived, it would show `ended*` and stay open for `lanereg reap`.

## 2. Not enough memory: the job never starts

A job that asks for more memory than the Mac has waits for it; with `--admit-timeout` it gives up instead, exits 75
and never runs its command.

```console
$ satq run --lane ex-mem --mem-gb 100000 --cap 60 --admit-timeout 5 -- /bin/echo never; echo "exit $?"
satq: waiting for memory: need 100000.0 GB + 4.0 GB reserve; available 33.2 GB, of which 0.0 GB is promised to running jobs (rechecked every 15s)
satq: memory did not allow 100000.0 GB (+ 4.0 GB reserve) within --admit-timeout 5s
exit 75
$ satq log --lane ex-mem -n 1
start_utc                lane             status          rc    wall_s maxrss_mb   tree_mb  cmd
2026-12-09T01:53:18.862Z ex-mem           admit-timeout   75         0                      /bin/echo never
```

"Promised to running jobs" is what the satq jobs already running may still grow into: each one's `--mem-gb` minus
what it uses now. A job is admitted only if the available memory, minus that, covers its `--mem-gb` plus the
reserve.

## 3. satq refuses what it could not stop

satq never signals AI coding agents, system, desktop or remote-access programs, or anything your `SATQ_PROTECT`
pattern matches, so it will not start them as jobs either: it could not enforce the cap. Nothing runs and nothing is
logged.

```console
$ satq run --lane ex-refuse --mem-gb 0.1 --cap 60 -- claude --version; echo "exit $?"
satq run: refusing to run claude: it is an agent, system or service program (or matches SATQ_PROTECT), which satq would not be allowed to stop at the cap
exit 2
$ SATQ_PROTECT='backup\.sh' satq run --lane ex-refuse --mem-gb 0.1 --cap 60 -- sh backup.sh; echo "exit $?"
satq run: refusing to run sh: it is an agent, system or service program (or matches SATQ_PROTECT), which satq would not be allowed to stop at the cap
exit 2
```

The second command is refused because its command line, `/bin/sh backup.sh`, matches the pattern; the file
`backup.sh` does not even need to exist.

## 4. A sweep with CaDiCaL, summed up from the log

Four pigeonhole formulas from [examples/php_cnf.py](../examples/php_cnf.py), solved by CaDiCaL through satq, at most
as many at once as there are slots. `xargs -P 8` keeps eight satq processes going; the slots decide how many solvers
run.

```console
$ mkdir -p cnf && for n in 6 7 8 9; do python3 ~/.local/share/satq/examples/php_cnf.py $n > cnf/php$n.cnf; done
$ ls cnf/*.cnf | xargs -P 8 -I{} sh -c 'satq run --lane ex-sweep --mem-gb 1 --cap 600 -- cadical -q "$1" > "$1.out" 2>&1' _ {}
$ satq log --lane ex-sweep -n 0
start_utc                lane             status          rc    wall_s maxrss_mb   tree_mb  cmd
2026-12-09T01:53:35.227Z ex-sweep         unsat           20      0.09       4.6            cadical -q cnf/php7.cnf
2026-12-09T01:53:35.336Z ex-sweep         unsat           20      0.05       3.4            cadical -q cnf/php6.cnf
2026-12-09T01:53:35.392Z ex-sweep         unsat           20      0.22       7.1            cadical -q cnf/php8.cnf
2026-12-09T01:53:35.280Z ex-sweep         unsat           20      2.19      17.7      17.7  cadical -q cnf/php9.cnf
$ satq log --lane ex-sweep -n 0 --json | python3 -c 'import json, sys; rows = json.load(sys.stdin); print("%d jobs, %d unsat, %.1f CPU seconds" % (len(rows), sum(r["status"] == "unsat" for r in rows), sum(float(r["cpu_s"] or 0) for r in rows)))'
4 jobs, 4 unsat, 2.3 CPU seconds
$ cat cnf/php9.cnf.out
satq: slot 1, lane ex-sweep, job pid 20471, cap 600s: cadical -q cnf/php9.cnf
s UNSATISFIABLE
satq: unsat: rc 20, 2.2s
$ satq status --json | python3 -c 'import json, sys; s = json.load(sys.stdin); print("%d of %d slots busy, %s GB available" % (s["busy"], len(s["slots"]), s["available_gb"]))'
0 of 6 slots busy, 31.7 GB available
```

Rows are written when jobs end, so the longest job comes last. `tree_mb`, the peak over the job's whole tree, is
sampled once a second and stays empty for jobs shorter than that. Each job's exit code was 20, UNSAT, so `xargs`
itself exits 1 here: in a script with `set -e`, read the results from the log rather than from `xargs`.

## 5. A search you can stop with a file

A PySAT search with [solve_until](solve_until.md), which reports every 2 seconds through its heartbeat callback and
stops when a file named `stop` appears. Under `satq run --heartbeat`, `solve_until` also touches the heartbeat file,
which `lanereg` watches. Save the script from [solve_until.md](solve_until.md#heartbeats) as `stop_file.py`, then:

```console
$ cp ~/.local/share/satq/solve_until.py .
$ satq run --lane ex-stop --mem-gb 1 --cap 300 --heartbeat "$PWD/stop.hb" -- python3 stop_file.py & sleep 7; lanereg list --lane ex-stop; touch stop; wait
satq: slot 0, lane ex-stop, job pid 21332, cap 300s: python3 stop_file.py
2 s: 4 chunks, 400003 conflicts
5 s: 8 chunks, 800008 conflicts
id                 lane                 pid state          age       cap    hb_age procs   rss_mb  stale reasons | cmd
21332.1796781228   ex-stop            21332 running    0:00:07   0:05:00   0:00:02     1     66.5  python3 stop_file.py
7 s: 11 chunks, 1100008 conflicts
result: None after 7.1 s, 11 chunks
satq: ok: rc 0, 7.2s
$ satq log --lane ex-stop -n 1
start_utc                lane             status          rc    wall_s maxrss_mb   tree_mb  cmd
2026-12-09T01:53:48.214Z ex-stop          ok               0      7.20      69.6      63.1  python3 stop_file.py
```

The search would have run for 120 seconds; the callback returned `False` at the first heartbeat after `stop`
appeared, and `solve_until` returned `None`. `hb_age` is the age of the heartbeat file: a search that hangs stops
touching it, and after 30 minutes (`--heartbeat-min`) `lanereg reap --stale` lists the job.

## 6. The agent died: finding and stopping its job

When the process that runs satq is killed with SIGKILL, as can happen when an agent's session is torn down, satq has
no chance to stop its job. The job runs on, without its cap, and keeps its slot. Here satq is killed by hand:

```console
$ satq run --lane ex-orphan --mem-gb 0.1 --cap 600 -- /bin/sleep 600 & sleep 2; kill -9 $!
satq: slot 0, lane ex-orphan, job pid 21477, cap 600s: /bin/sleep 600
$ satq status
satq 2026-12-09T01:54:00.850Z: 1 of 6 slots busy (/Users/you/.local/state/satq/locks/satq-slot*)
memory: 30.8 GB available (free+inactive+speculative), 0.1 GB of it promised to running jobs
  slot 0  busy  lane ex-orphan  job 21477  satq 21472 (dead: cap not enforced)  mem 0.1 GB  rss 0.0 GB  running 0:00:01  /bin/sleep 600
  slot 1  free
  slot 2  free
  slot 3  free
  slot 4  free
  slot 5  free
$ lanereg reap --stale
id                 lane                 pid state          age       cap    hb_age procs   rss_mb  stale reasons | cmd
21477.1796781238   ex-orphan          21477 running    0:00:03   0:10:00         -     1      1.2  parent died (ppid 1: 21477)
$ lanereg reap --stale --lane ex-orphan --kill --grace 5; echo "exit $?"
lanereg: SIGTERM to 1 process(es): 21477
id                 lane                 pid state          age       cap    hb_age procs   rss_mb  stale reasons | cmd
21477.1796781238   ex-orphan          21477 running    0:00:03   0:10:00         -     1      1.2  parent died (ppid 1: 21477)
stopped 1 stale job(s)
exit 0
$ satq status
satq 2026-12-09T01:54:01.700Z: 0 of 6 slots busy (/Users/you/.local/state/satq/locks/satq-slot*)
memory: 30.7 GB available (free+inactive+speculative), 0.0 GB of it promised to running jobs
  slot 0  free
  slot 1  free
  slot 2  free
  slot 3  free
  slot 4  free
  slot 5  free
```

`lanereg reap --stale` found the job because its parent had died (`ppid 1`); it would also have found it once it
ran past twice its cap. satq never wrote a log row for this job, since it died first: the registry is the record.
Your shell may also print a line about the killed background job.
