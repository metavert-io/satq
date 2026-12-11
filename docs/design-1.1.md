# satq 1.1: waiting jobs hold no slot

A short design note on how `satq run` admits jobs from 1.1 on. The behaviour itself is in the
[reference](reference.md#satq-run).

## The problem

satq 1.0 admitted a job in two steps: it took a slot (an `flock` on `satq-slot<k>`), then waited for memory. A job
waiting for memory therefore sat on a slot. A big job could idle a slot for a long time while smaller jobs that would
have fitted were told that all slots were busy, and with few slots two or three big waiters stalled the machine. The
same overlap made a test flaky: a job holding a slot in the `waiting for memory` phase was counted by `satq status`
both as a busy slot and as a waiting job.

## A waiting job holds no slot

A job now takes its slot and its memory in one step. While it waits it holds no slot, nor the admission lock: every
2 seconds it looks at the slots among its `--slots`, and when a memory check is due (every `--mem-recheck` seconds;
see [Looking without the lock](#looking-without-the-lock)) it reads memory and the other waiting jobs too. It takes
`satq-admit.lock` only to be admitted, and checks again under it; that check admits it, and it keeps the slot. A
slot is therefore held only by an admitted job.

## Admission is one step under satq-admit.lock

A waiting satq takes the lock at its first try, when it sees a free slot after waiting for one, and when a look
without the lock has found room. In one hold of the lock, it:

1. reads the slot files: which of its slots are free, and the admissions recorded in the others;
2. reads `vm_stat` and, if memory might allow the job and a job has started in another slot, takes one `ps`
   listing;
3. adds up what the admitted jobs may still grow into, from their slot files: each job's `--mem-gb`, in full until it
   has started, then minus the resident memory of its process group;
4. applies the aging rule below, which also decides which free slot it may take;
5. takes that slot (an exclusive `flock`) and writes its admission (`admitted_utc` and its `mem_gb`) into the slot
   file, or, if the check no longer finds room, takes nothing and records what it lacks in its run file (the phase
   `satq status` shows; see [What satq status shows](#what-satq-status-shows)).

Every admission runs these steps under the same lock, so two jobs never pass the memory check at once: the second
reads the first one's slot file in step 3 and counts its `--mem-gb` as promised. Two jobs that would each fit alone
cannot both be admitted on the same free memory. A job's promise lasts as long as its slot is held: until the job's
main process and its satq have both exited. The look without the lock goes through the same steps but takes
nothing; it may be out of date by the time the job has the lock, and the check under the lock decides.

## Looking without the lock

A crowd of waiting jobs does not crowd the admission lock:

- a job looks at a slot with a shared `flock`, let go at once: looks never get in each other's way, and a job taking
  that slot under the admission lock waits the instant out. A job that finds none of its slots free waits for its
  next poll, without the lock;
- a job waiting for memory checks it (`vm_stat`, `ps`) without the lock, and takes the lock only when that check
  finds room;
- a job waiting for a slot takes the lock as soon as it sees one free, and checks there: the first job to get the
  lock takes the slot if it fits, and the others find it taken at a glance. A freed slot costs one memory check, not
  one for each waiting job, when that first job fits; each job that gets the lock but lacks memory adds one, and from
  then on waits for memory as above;
- each job also takes the lock at its first try, which makes its ticket (below) if it has to wait;
- it waits at most 2 seconds for the lock, then tries again straight away, as long as one of its slots is free,
  without checking memory again first; it gives `vm_stat` and `ps` at most 10 seconds each. It keeps touching its
  ticket meanwhile, so it never loses its turn for being stuck behind the lock;
- memory checks are spread out: a job checks every `--mem-recheck` seconds, or every 0.25 seconds times the number of
  jobs waiting if that is longer, plus up to a tenth more at random. However many jobs wait, they check about four
  times a second at most, and jobs started together drift apart. Two moments bring more checks at once: when a slot
  frees (above), and when a job that went first has started or gone, since each job that held back for it then
  checks straight away. The job that goes first still checks every 2 seconds.

So the lock is held only for admissions, tickets and quick writes: running jobs publish their process id in their
slot files (a write under the lock) without waiting long, and `satq status` gets the lock in a moment.

## Big jobs are not starved: aging

Without a slot to sit on, a big job could be overtaken for ever: each time a job ends, the memory it frees goes to
the first smaller job that checks, and the big job never sees enough free at once. So, once a job has waited longer
than `SATQ_AGING_S` seconds (default 600), it goes first. A job that came after it is then admitted only if it leaves
the old job a free slot (one of the old job's `--slots`) and its memory:

    available - promised - newer job's --mem-gb  >=  old job's --mem-gb + its --reserve-gb

Only the oldest such job is protected; once it has started, the next oldest takes its place. A newer job that has a
choice of free slots takes one the old job cannot use (beyond its `--slots`), or one of two or more free slots it
can use, so it holds back only when it would take the old job's last free slot. Waiting jobs find each other through
tickets: one small file per waiting satq in the lock folder, `satq-wait-<pid>`, made under the admission lock and
kept locked by its satq, so a ticket left by a satq that died is recognised and removed. The old job checks at every
poll (2 s) instead of every `--mem-recheck`, so it takes its room as soon as it is there. Two exceptions keep one job
from holding up the queue for nothing:

- its satq must still be checking: it touches its ticket at every poll, and a ticket untouched for 60 seconds (a satq
  stopped with Ctrl-Z, say) gives no precedence, nor does one dated more than 5 seconds ahead (touched before the
  clock was set back, and not since);
- it must fit once the running satq jobs have ended (available memory plus what they hold now covers its need); a
  job that would not fit even then gains nothing from holding others back.

A waiting job works out whether it goes first just as the jobs that came after it do, passing over older jobs that
would not fit even once the running jobs have ended. It works this out at each of its memory checks, and also at
once when it reaches `SATQ_AGING_S` and when an older job that went first has started or gone. A newer job that held
back tries again as soon as another slot is free or the job it held back for has started or gone, rather than at its
next memory check.

How long a job has waited, and which of two jobs came first, are measured on the uptime clock (`CLOCK_UPTIME_RAW`),
which reads the same in every process and is never stepped: each ticket records `since_up`, when its job came on
that clock, as well as `since` in UTC. Setting the date, or an NTP correction, changes neither who goes first nor
when. satq reads the clock with `time.clock_gettime`, not `time.monotonic()`: on Python 3.9, `time.monotonic()`
counts from the start of each process, so two satq processes could not compare its readings. Like satq's other
timers, the uptime clock stops while the Mac sleeps.

The trade-off: while the old job goes first and does not fit yet, no newer job starts. The running jobs drain, and
slots and memory stand idle until it fits, for at most the time the running jobs still have to run. A smaller
`SATQ_AGING_S` starts big jobs sooner and drains the machine more often; a larger one keeps it busier and lets big
jobs wait longer. 0 makes the oldest waiting job always go first, newer jobs filling in only around it; a very large
value turns aging off. Ten minutes is short next to caps of an hour or more, and long enough that a burst of short
jobs passes a big job that could not have started yet anyway.

## What satq status shows

Each job is counted once: a busy slot holds an admitted job, and a job that waits holds no slot and is listed under
`waiting`, its `phase` saying what it last found lacking (`waiting for a slot`, also when the free slot is kept for a
job that goes first, or `waiting for memory`). A waiting job whose satq holds a slot (a 1.0 job, below, or a 1.1 job
that has just been admitted) is counted with its slot only.

`satq status` reads the slots and the waiting jobs under the admission lock. What it sees there:

- each admission whole or not at all: a job takes its slot and records its admission in one hold of the lock;
- each waiting job's phase as of its latest check under the lock: a job records what such a check found lacking
  before it lets the lock go;
- no job before its first check. A job has no phase until then, and makes that check under the lock, so status lists
  it only once the check has ended without admitting it: not while the job is starting, nor while it waits for the
  lock to make that check (an instant, unless the lock is busy);
- what a look (a check made without the lock) found only once the job has recorded it, right after the look: for
  that instant status still shows the phase from before.

So `satq status` never shows a phase the job has not found. An admission holds the lock only for a moment, so
`satq status` waits at most 2 seconds for it, then reads without it, and may then see an admission half-way; the
phases it shows are still ones the jobs have found. It lists the processes, and reads memory, after it has read the
slots, so a job admitted while it waited for the lock is shown alive.

## Running next to 1.0 during an upgrade

Replacing the files does not change satq processes that are already running: they carry on as 1.0. The two versions
share what matters:

- the same lock files (`satq-slot<k>`, `satq-admit.lock`) and the same slot-file JSON (`satq_pid`, `lane`, `mem_gb`,
  `cap_s`, `since`, `cmd`, `admitted_utc`, `avail_gb`, `promised_gb`, `job_pid`, `job_lstart`), so the slot limit
  holds across both, and each counts the other's admitted jobs as promised: neither overcommits the other's memory;
- 1.0 ignores the tickets (it lists only `satq-slot<digits>`).

While both run, a 1.0 job still holds its slot while it waits for memory (1.1 counts it as busy and as promising
nothing, as 1.0 does), and it knows nothing of aging, so it may start ahead of a 1.1 job that goes first. 1.0 takes
slots without the admission lock: a 1.0 job that tries a slot in the instant a 1.1 job looks at it finds it busy and
tries the next one, or again 2 seconds later, and a slot that a 1.0 job takes between a 1.1 job's look and its check
is simply busy for the check. 1.0's own `satq status` may, for an instant, show a slot as busy that a 1.1 job is
looking at or taking.

## What does not change

The options and their defaults, the exit codes (75 still means not admitted within `--admit-timeout`, for want of a
slot or of memory, or because they were found too late), the `satq.tsv` columns (`wait_s` is still all the time
before the job started), the `--json` fields and the protections. `--mem-recheck` is still the time between a waiting
job's memory checks; it is lengthened only while many jobs wait (see above). New settings: `SATQ_AGING_S`, and
`SATQ_VM_STAT`, for tests only (the `vm_stat` program; the tests point it at one that reports a fixed amount of free
memory).
