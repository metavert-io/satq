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

A job now takes its slot and its memory in one step. While it waits it holds no slot: every 2 seconds it takes
`satq-admit.lock` and tries the slots; if one is free and a memory check is due (at most every `--mem-recheck`
seconds), it checks memory while it holds both. Admitted, it keeps the slot; otherwise it lets the slot go before it
releases the lock. A slot is therefore held only by an admitted job, apart from the instant of a check, which no one
else sees: they read the slots under the same lock.

## Admission is one step under satq-admit.lock

In one hold of the lock, a waiting satq:

1. takes a free slot (a non-blocking `flock`);
2. reads `vm_stat` and, if memory might allow the job and a job has started in another slot, takes one `ps`
   listing;
3. adds up what the admitted jobs may still grow into, from their slot files: each job's `--mem-gb`, in full until it
   has started, then minus the resident memory of its process group;
4. applies the aging rule below;
5. writes its admission (`admitted_utc` and its `mem_gb`) into the slot file, or lets the slot go.

Every admission runs these steps under the same lock, so two jobs never pass the memory check at once: the second
reads the first one's slot file in step 3 and counts its `--mem-gb` as promised. Two jobs that would each fit alone
cannot both be admitted on the same free memory. A job's promise lasts as long as its slot is held: until the job's
main process and its satq have both exited.

## Big jobs are not starved: aging

Without a slot to sit on, a big job could be overtaken for ever: each time a job ends, the memory it frees goes to
the first smaller job that checks, and the big job never sees enough free at once. So, once a job has waited longer
than `SATQ_AGING_S` seconds (default 600), it goes first. A job that came after it is then admitted only if it leaves
the old job a free slot (one of the old job's `--slots`) and its memory:

    available - promised - newer job's --mem-gb  >=  old job's --mem-gb + its --reserve-gb

Only the oldest such job is protected; once it has started, the next oldest takes its place. Waiting jobs find each
other through tickets: one small file per waiting satq in the lock folder, `satq-wait-<pid>`, made under the
admission lock and kept locked by its satq, so a ticket left by a satq that died is recognised and removed. The old
job checks at every poll (2 s) instead of every `--mem-recheck`, so it takes its room as soon as it is there. Two
exceptions keep one job from holding up the queue for nothing:

- its satq must still be checking: it touches its ticket at every poll, and a ticket untouched for 60 seconds (a satq
  stopped with Ctrl-Z, say) gives no precedence;
- it must fit once the running satq jobs have ended (available memory plus what they hold now covers its need); a
  job that would not fit even then gains nothing from holding others back.

The trade-off: while the old job goes first and does not fit yet, no newer job starts. The running jobs drain, and
slots and memory stand idle until it fits, for at most the time the running jobs still have to run. A smaller
`SATQ_AGING_S` starts big jobs sooner and drains the machine more often; a larger one keeps it busier and lets big
jobs wait longer. 0 makes the oldest waiting job always go first, newer jobs filling in only around it; a very large
value turns aging off. Ten minutes is short next to caps of an hour or more, and long enough that a burst of short
jobs passes a big job that could not have started yet anyway.

## What satq status shows

Each job is counted once: a busy slot holds an admitted job, and a job that waits holds no slot and is listed under
`waiting`, its `phase` saying what its last try lacked (`waiting for a slot`, also when the free slot is kept for a
job that goes first, or `waiting for memory`). `satq status` reads the slots and the waiting jobs under the admission
lock, so no job is half-way through its admission when it looks, and a waiting job whose satq holds a slot (a 1.0
job, below, or a 1.1 job that has just been admitted) is counted with its slot only.

## Running next to 1.0 during an upgrade

Replacing the files does not change satq processes that are already running: they carry on as 1.0. The two versions
share what matters:

- the same lock files (`satq-slot<k>`, `satq-admit.lock`) and the same slot-file JSON (`satq_pid`, `lane`, `mem_gb`,
  `cap_s`, `since`, `cmd`, `admitted_utc`, `avail_gb`, `promised_gb`, `job_pid`, `job_lstart`), so the slot limit
  holds across both, and each counts the other's admitted jobs as promised: neither overcommits the other's memory;
- 1.0 ignores the tickets (it lists only `satq-slot<digits>`).

While both run, a 1.0 job still holds its slot while it waits for memory (1.1 counts it as busy and as promising
nothing, as 1.0 does), and it knows nothing of aging, so it may start ahead of a 1.1 job that goes first. 1.0's own
`satq status` may count a 1.1 job twice for the instant of its admission check.

## What does not change

The options and their defaults, the exit codes (75 still means not admitted within `--admit-timeout`, for want of a
slot or of memory), the `satq.tsv` columns (`wait_s` is still all the time before the job started), the `--json`
fields and the protections. New settings: `SATQ_AGING_S`, and `SATQ_VM_STAT`, for tests only (the `vm_stat` program;
the tests point it at one that reports a fixed amount of free memory).
