"""Tests for satq and lanereg, with toy jobs only (sleep, yes, small Python process trees): no solver is needed.

Every test uses its own SATQ_HOME and SATQ_LOCKS under OUT, so your real slots, satq.tsv and lanes.tsv are never
touched, and one test's reap can never see another test's jobs. Runs that are not about memory pass --reserve-gb 0,
so they do not depend on how much memory the machine has free; runs that are about memory point SATQ_VM_STAT (for
tests only) at a fake vm_stat that reports a fixed amount. A harmless process whose command line holds MARKER (made
protected through SATQ_PROTECT) stands in for an agent or a system process. The tools run with the same Python as
this file:

    python3 -I tests/test_satq_lanereg.py -v
    /usr/bin/python3 -I tests/test_satq_lanereg.py -v        # macOS's own Python 3.9
OUT: $SATQ_TEST_OUT, else a new temporary folder. macOS only.
"""
import fcntl
import json
import os
import shlex
import signal
import subprocess
import sys
import tempfile
import time
import unittest

HERE = os.path.dirname(os.path.realpath(__file__))
T = os.path.dirname(HERE)
SATQ, LANEREG = os.path.join(T, 'satq'), os.path.join(T, 'lanereg')
PY = sys.executable
OUT = os.environ.get('SATQ_TEST_OUT') or tempfile.mkdtemp(prefix='satq-test-')
MARKER = 'satq-test-protected-4f1c'
# set before proctree is imported (it reads them once), and inherited by every tool the tests start
os.environ['SATQ_PROTECT'] = MARKER
os.environ['SATQ_HOME'] = os.path.join(OUT, 'unused-home')       # this process never writes there; never your own
for _k in ('SATQ_LOCKS', 'SATQ_PS', 'SATQ_SLOTS', 'SATQ_RESERVE_GB', 'SATQ_AGING_S', 'SATQ_VM_STAT', 'LANE_HEARTBEAT'):
    os.environ.pop(_k, None)
sys.path.insert(0, T)
import proctree as pt  # noqa: E402   (only its pure helpers and explicit paths are used here)

RUN = ['run', '--reserve-gb', 0, '--admit-timeout', 120]
SATQ_COLS = ['start_utc', 'end_utc', 'lane', 'status', 'rc', 'wall_s', 'wait_s', 'cap_s', 'mem_gb', 'maxrss_mb',
             'peak_tree_rss_mb', 'cpu_s', 'slot', 'pid', 'cwd', 'cmd']

TREE = r'''
import os, signal, subprocess, sys, time
# usage: tree.py PIDFILE EXIT_AFTER_S   (EXIT_AFTER_S = 0: never exit by itself)
signal.signal(signal.SIGTERM, signal.SIG_IGN)
gc = "import os, signal, time; signal.signal(signal.SIGTERM, signal.SIG_IGN); %s time.sleep(1000)"
g1 = subprocess.Popen([sys.executable, '-c', gc % ''])                 # stays in the job's process group
g2 = subprocess.Popen([sys.executable, '-c', gc % 'os.setsid();'])     # leaves it (own session)
with open(sys.argv[1] + '.tmp', 'w') as f:
    f.write('%d %d %d' % (os.getpid(), g1.pid, g2.pid))
os.rename(sys.argv[1] + '.tmp', sys.argv[1])
t = float(sys.argv[2])
time.sleep(t if t > 0 else 1000)
'''

# the main process starts E (own session, ignores SIGTERM) and exits after 2.6 s; E starts G 3.5 s after it began,
# i.e. after the main process is gone and E has lost its parent: G is found only as a child of a remembered process
ESCAPE = r'''
import os, subprocess, sys, time
e_code = ("import os, signal, subprocess, sys, time\n"
          "os.setsid(); signal.signal(signal.SIGTERM, signal.SIG_IGN); time.sleep(3.5)\n"
          "g = subprocess.Popen([sys.executable, '-c', 'import signal, time; "
          "signal.signal(signal.SIGTERM, signal.SIG_IGN); time.sleep(1000)'])\n"
          "open(sys.argv[1] + '.tmp', 'w').write(str(g.pid)); os.rename(sys.argv[1] + '.tmp', sys.argv[1])\n"
          "time.sleep(1000)\n")
e = subprocess.Popen([sys.executable, '-c', e_code, sys.argv[1] + '.g'])
open(sys.argv[1] + '.e', 'w').write(str(e.pid))
time.sleep(2.6)
'''

STAMP = r'''
import fcntl, sys, time
def mark(what):
    with open(sys.argv[1], 'a') as f:
        fcntl.flock(f, fcntl.LOCK_EX); f.write('%.3f %s\n' % (time.time(), what))
mark('start'); time.sleep(float(sys.argv[2])); mark('end')
'''

# usage: tagged.py LOG TAG SECONDS: appends "<time> TAG start" and, SECONDS later, "<time> TAG end" to LOG
TAGGED = r'''
import fcntl, sys, time
def mark(what):
    with open(sys.argv[1], 'a') as f:
        fcntl.flock(f, fcntl.LOCK_EX); f.write('%.3f %s %s\n' % (time.time(), sys.argv[2], what))
mark('start'); time.sleep(float(sys.argv[3])); mark('end')
'''

# stands in for a satq 1.0 waiting for memory: it holds a slot, with no admission recorded in the slot file, and its
# run file says that it is waiting. usage: OLD_WAITER SLOT_FILE RUN_FILE_PATTERN READY_FILE
OLD_WAITER = r'''
import fcntl, json, os, sys, time
slot, run, ready = sys.argv[1:4]
f = open(slot, 'a+')
fcntl.flock(f, fcntl.LOCK_EX | fcntl.LOCK_NB)
info = {'satq_pid': os.getpid(), 'lane': 't-old', 'mem_gb': 50, 'cap_s': 60, 'since': '2026-12-01T00:00:00.000Z',
        'cmd': 'old'}
f.seek(0); f.truncate(); f.write(json.dumps(info)); f.flush()
os.makedirs(os.path.dirname(run), exist_ok=True)
with open(run % os.getpid(), 'w') as g:
    json.dump(dict(info, slot=0, phase='waiting for memory'), g)
open(ready, 'w').close()
time.sleep(120)
'''

# stands in for a waiting satq: it holds a ticket, satq-wait-<pid> in the lock folder, saying what it waits for. SPEC
# (JSON) gives mem_gb, reserve_gb, slots and aging_s, and two times: waited, the seconds it has waited (on the uptime
# clock, which never steps), and step, how far the wall clock has stepped since it came (its UTC since is off by that
# much). It touches its ticket every second; FROZEN: it sets the ticket's time an hour ahead once and never touches it
# again (a satq stopped just after the clock stepped back). usage: TICKET LOCKS SPEC READY [FROZEN]
TICKET = r'''
import fcntl, json, os, sys, time
locks, spec, ready = sys.argv[1:4]
frozen = len(sys.argv) > 4
w = json.loads(spec)
waited, step = w.pop('waited'), w.pop('step', 0)
w.update(satq_pid=os.getpid(), lane='t-ticket', since_up=time.clock_gettime(time.CLOCK_UPTIME_RAW) - waited,
         since=time.strftime('%Y-%m-%dT%H:%M:%S.000Z', time.gmtime(time.time() - waited - step)))
f = open(os.path.join(locks, 'satq-wait-%d' % os.getpid()), 'a+')
fcntl.flock(f, fcntl.LOCK_EX)
f.seek(0); f.truncate(); f.write(json.dumps(w)); f.flush()
if frozen:
    os.utime(f.fileno(), (time.time() + 3600,) * 2)
open(ready, 'w').close()
for _ in range(120):
    if not frozen:
        os.utime(f.fileno())
    time.sleep(1)
'''

# stands in for a satq admitted while satq status waits for the admission lock: it takes a slot and records an
# admitted job that has started, itself (the leader of its own process group). usage: ADMITTED SLOT_FILE READY_FILE
ADMITTED = r'''
import fcntl, json, os, subprocess, sys, time
slot, ready = sys.argv[1:3]
lstart = subprocess.run(['/bin/ps', '-o', 'lstart=', '-p', str(os.getpid())], stdout=subprocess.PIPE,
                        universal_newlines=True, env=dict(os.environ, LC_ALL='C', LANG='C')).stdout
f = open(slot, 'a+')
fcntl.flock(f, fcntl.LOCK_EX | fcntl.LOCK_NB)
t = time.strftime('%Y-%m-%dT%H:%M:%S.000Z', time.gmtime())
info = {'satq_pid': os.getpid(), 'lane': 't-new', 'mem_gb': 1, 'cap_s': 60, 'since': t, 'cmd': 'new', 'admitted_utc': t,
        'avail_gb': 10, 'promised_gb': 0, 'job_pid': os.getpid(), 'job_lstart': ' '.join(lstart.split())}
f.seek(0); f.truncate(); f.write(json.dumps(info)); f.flush()
open(ready, 'w').close()
time.sleep(120)
'''

# a vm_stat (for SATQ_VM_STAT) that reports a fixed amount of free memory and logs each call: its time, and "held" if
# satq-admit.lock was held (by satq: an exclusive lock) at that moment, else "free"
SPY_VM_STAT = r'''#!%(py)s -I
import errno, fcntl, time
held = 'free'
with open(%(lock)r, 'a+') as f:
    try:
        fcntl.flock(f, fcntl.LOCK_SH | fcntl.LOCK_NB)
    except OSError as e:
        if e.errno not in (errno.EAGAIN, errno.EWOULDBLOCK):
            raise
        held = 'held'
with open(%(log)r, 'a') as g:
    fcntl.flock(g, fcntl.LOCK_EX)
    g.write('%%.3f %%s\n' %% (time.time(), held))
print('Mach Virtual Memory Statistics: (page size of 16384 bytes)')
print('Pages free: %(pages)d.')
print('Pages inactive: 0.')
print('Pages speculative: 0.')
'''

DUMMY_PROTECTED = [PY, '-c', 'import time; time.sleep(120)', MARKER]    # a harmless "protected" process


def home(name):
    d = os.path.join(OUT, name)
    os.makedirs(os.path.join(d, 'locks'), exist_ok=True)
    env = dict(os.environ, SATQ_HOME=d, SATQ_LOCKS=os.path.join(d, 'locks'))
    return d, env


def poll(fn, timeout, every=0.2):
    """Call fn() until it returns something true, for at most `timeout` seconds; returns its last value."""
    end = time.time() + timeout
    while True:
        v = fn()
        if v or time.time() >= end:
            return v
        time.sleep(every)


def tool(env, path, *args, timeout=180, wrap=()):
    return subprocess.run(list(wrap) + [PY, '-I', path] + [str(x) for x in args], env=env, stdout=subprocess.PIPE,
                          stderr=subprocess.PIPE, universal_newlines=True, timeout=timeout)


def start(env, path, *args):
    return subprocess.Popen([PY, '-I', path] + [str(x) for x in args], env=env, stdout=subprocess.PIPE,
                            stderr=subprocess.PIPE, universal_newlines=True)


def alive(pid):
    out = subprocess.run(['/bin/ps', '-o', 'stat=', '-p', str(pid)], stdout=subprocess.PIPE,
                         universal_newlines=True).stdout.strip()
    return bool(out) and 'Z' not in out


def wait_file(path, timeout=20):
    end = time.time() + timeout
    while time.time() < end:
        if os.path.exists(path):
            return read(path)
        time.sleep(0.1)
    raise AssertionError('no %s after %ss' % (path, timeout))


def wait_dead(pids, timeout=10):
    end = time.time() + timeout
    while time.time() < end and any(alive(p) for p in pids):
        time.sleep(0.2)
    return [p for p in pids if alive(p)]


def tsv(d):
    return pt.read_tsv(os.path.join(d, 'satq.tsv'), SATQ_COLS)


def lanes(env, *args):
    r = tool(env, LANEREG, *args)
    assert r.returncode in (0, 1), r.stderr
    return r


def write(d, name, text):
    p = os.path.join(d, name)
    with open(p, 'w') as f:
        f.write(text)
    return p


def read(path):
    with open(path) as f:
        return f.read()


def finish(job, timeout=120):
    """Wait for a started tool; returns (rc, stderr) and closes its pipes."""
    out, err = job.communicate(timeout=timeout)
    return job.returncode, err


def one_line(s):
    return s.strip().replace('\n', ' | ')


def fake_vm_stat(d, gb):
    """A vm_stat (for SATQ_VM_STAT) that always reports `gb` GB free and nothing inactive or speculative."""
    p = write(d, 'vm_stat.sh', '#!/bin/sh\necho "Mach Virtual Memory Statistics: (page size of 16384 bytes)"\n'
                               'echo "Pages free: %d."\necho "Pages inactive: 0."\necho "Pages speculative: 0."\n'
              % int(gb * 2 ** 30 / 16384))
    os.chmod(p, 0o755)
    return p


def spans(log):
    """{tag: [start, end]} (times) from a log written by TAGGED."""
    out = {}
    if os.path.exists(log):
        for line in read(log).splitlines():
            t, tag, what = line.split()
            out.setdefault(tag, [None, None])[0 if what == 'start' else 1] = float(t)
    return out


def counted(st):
    """The satq pids a `satq status --json` counts: busy slots' holders, then waiting jobs."""
    return [s['satq_pid'] for s in st['slots'] if s['busy']] + [w['satq_pid'] for w in st['waiting']]


def file_vm_stat(d, memf, log=None):
    """A vm_stat that reports as many GB free as the file memf says (a whole number), read at every call; with log, it
    first adds a line to that file at each call: the pid of the satq that ran it."""
    p = write(d, 'vm_stat.sh', '#!/bin/sh\n' + ('echo $PPID >> %s\n' % shlex.quote(log) if log else '') +
              'gb=$(cat %s)\necho "Mach Virtual Memory Statistics: (page size of 16384 bytes)"\n'
              'echo "Pages free: $((gb * 65536))."\necho "Pages inactive: 0."\necho "Pages speculative: 0."\n'
              % shlex.quote(memf))
    os.chmod(p, 0o755)
    return p


def spy_vm_stat(d, gb, lock, log):
    """A vm_stat that reports `gb` GB free and logs, at each call, whether satq-admit.lock (`lock`) was held."""
    p = write(d, 'vm_stat.py', SPY_VM_STAT % {'py': PY, 'lock': lock, 'log': log, 'pages': int(gb * 2 ** 30 / 16384)})
    os.chmod(p, 0o755)
    return p


def phase(d, pid):
    """The phase a satq's run file shows (None if it has none)."""
    try:
        return json.loads(read(os.path.join(d, 'run', 'satq-%d.json' % pid))).get('phase')
    except (OSError, ValueError):
        return None


def ticket_of(d, pid):
    """The path of a waiting satq's ticket, once it has one."""
    p = os.path.join(d, 'locks', 'satq-wait-%d' % pid)
    wait_file(p)
    return p


def lock_free(lk):
    """Whether the lock of the open file lk is free; if it is, this process holds it now, until it lets go."""
    try:
        fcntl.flock(lk, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except BlockingIOError:
        return False
    return True


class TestSatq(unittest.TestCase):
    def test_slot_limit_3_slots_5_jobs(self):
        d, env = home('slots')
        stamp, log = write(d, 'stamp.py', STAMP), os.path.join(d, 'stamps.log')
        jobs = [start(env, SATQ, *RUN, '--lane', 't-slots', '--slots', 3, '--mem-gb', 0, '--cap', 60, '--grace', 2,
                      '--', PY, '-I', stamp, log, 4) for _ in range(5)]

        looks = []

        def status():
            looks.append(json.loads(tool(env, SATQ, 'status', '--slots', 3, '--json').stdout))
            return looks[-1]
        st = poll(lambda: (lambda s: s if (s['busy'], len(s['waiting'])) == (3, 2) else None)(status()), 3.5) \
            or status()
        done = [finish(j) for j in jobs]
        rcs, errs = [x[0] for x in done], [x[1] for x in done]
        self.assertEqual(rcs, [0] * 5, errs)
        print('    status while full: %d busy of %d slots, %d waiting; %d looks' % (
            st['busy'], len(st['slots']), len(st['waiting']), len(looks)), file=sys.stderr)
        self.assertEqual(st['busy'], 3)
        self.assertEqual(len(st['waiting']), 2)
        self.assertTrue(all(w['phase'] == 'waiting for a slot' for w in st['waiting']))
        self.assertEqual(len(set(counted(st))), 5)                  # the five jobs, each once
        self.assertEqual([w for w in st['waiting'] if 'slot' in w], [])     # a waiting job holds no slot
        for s in looks:                                             # in every look, busy or waiting, never both
            self.assertEqual(len(counted(s)), len(set(counted(s))), s)
        ev = sorted((float(t), 1 if w == 'start' else -1) for t, w in (l.split() for l in read(log).splitlines()))
        run, peak = 0, 0
        for _, x in sorted(ev, key=lambda e: (e[0], e[1])):   # an end at the same instant counts first
            run += x
            peak = max(peak, run)
        print('    peak concurrency %d (5 jobs, 3 slots); %d starts' % (peak, sum(x == 1 for _, x in ev)), file=sys.stderr)
        self.assertEqual(peak, 3)
        rows = tsv(d)
        self.assertEqual(len(rows), 5)
        self.assertEqual({r['status'] for r in rows}, {'ok'})
        self.assertTrue({r['slot'] for r in rows} <= {'0', '1', '2'})
        self.assertEqual(sum(float(r['wait_s']) > 1.0 for r in rows), 2)     # two jobs queued for a slot

    def test_cap_kills_tree_including_escaped_grandchild(self):
        d, env = home('cap-tree')
        tree, pidf = write(d, 'tree.py', TREE), os.path.join(d, 'tree.pids')
        t = time.time()
        r = tool(env, SATQ, *RUN, '--lane', 't-cap', '--mem-gb', 0, '--cap', 3, '--grace', 2, '--', PY, '-I', tree,
                 pidf, 0)
        el = time.time() - t
        pids = [int(x) for x in read(pidf).split()]
        print('    capped run: rc %d after %.1fs; tree %s; %s' % (r.returncode, el, pids, one_line(r.stderr)[-300:]),
              file=sys.stderr)
        self.assertEqual(r.returncode, 124)
        self.assertLess(el, 3 + 2 + 8)
        self.assertEqual(wait_dead(pids, 5), [])
        self.assertIn('SIGKILL', r.stderr)            # every process ignored SIGTERM
        row = tsv(d)[-1]
        self.assertEqual((row['status'], row['lane']), ('capped', 't-cap'))

    def test_job_exit_leaves_strays_which_are_stopped(self):
        d, env = home('strays')
        tree, pidf = write(d, 'tree.py', TREE), os.path.join(d, 'tree.pids')
        r = tool(env, SATQ, *RUN, '--lane', 't-strays', '--mem-gb', 0, '--cap', 60, '--grace', 2, '--', PY, '-I',
                 tree, pidf, 7)
        pids = [int(x) for x in read(pidf).split()]
        print('    job exited after 7 s: rc %d; tree %s; %s' % (r.returncode, pids, one_line(r.stderr)[-200:]),
              file=sys.stderr)
        self.assertEqual(r.returncode, 0)
        self.assertIn('left 2 process(es) running', r.stderr)
        self.assertEqual(wait_dead(pids, 5), [])
        self.assertEqual(tsv(d)[-1]['status'], 'ok')

    def test_child_of_an_escaped_orphan_is_stopped(self):
        d, env = home('escape')
        esc, base = write(d, 'escape.py', ESCAPE), os.path.join(d, 'esc')
        r = tool(env, SATQ, *RUN, '--lane', 't-escape', '--mem-gb', 0, '--cap', 60, '--grace', 4, '--', PY, '-I',
                 esc, base)
        e, g = int(read(base + '.e')), int(wait_file(base + '.g', 5))
        print('    escaped E %d and its later child G %d: rc %d; %s' % (e, g, r.returncode, one_line(r.stderr)[-250:]),
              file=sys.stderr)
        self.assertEqual(r.returncode, 0)
        self.assertEqual(wait_dead([e, g], 5), [])

    def test_two_core_busy_loop_capped_and_niced(self):
        d, env = home('busy')
        pidf = os.path.join(d, 'yes.pids')
        job = start(env, SATQ, *RUN, '--lane', 't-busy', '--mem-gb', 0, '--cap', 3, '--grace', 2, '--nice', 15,
                    '--', '/bin/sh', '-c', 'yes >/dev/null & echo $! >>%s; yes >/dev/null & echo $! >>%s; wait'
                    % (pidf, pidf))
        poll(lambda: os.path.exists(pidf) and len(read(pidf).split()) == 2, 2.5, 0.1)
        pids = [int(x) for x in read(pidf).split()]
        ps = subprocess.run(['/bin/ps', '-o', 'pid=,ni=,%cpu=', '-p', ','.join(map(str, pids))],
                            stdout=subprocess.PIPE, universal_newlines=True).stdout
        rc, _ = finish(job, 60)
        print('    busy loop: %s; rc %d' % (' / '.join(l.strip() for l in ps.splitlines()), rc), file=sys.stderr)
        self.assertEqual(len(pids), 2)
        self.assertEqual([int(l.split()[1]) for l in ps.splitlines()], [15, 15])
        self.assertEqual(rc, 124)
        self.assertEqual(wait_dead(pids, 5), [])
        row = tsv(d)[-1]
        self.assertEqual(row['status'], 'capped')
        self.assertGreaterEqual(float(row['wall_s']), 3.0)

    def test_memory_gate_waits_then_gives_up(self):
        d, env = home('mem')
        marker = os.path.join(d, 'ran')
        job = start(env, SATQ, 'run', '--lane', 't-mem', '--mem-gb', 100000, '--cap', 5, '--admit-timeout', 5,
                    '--mem-recheck', 1, '--', '/usr/bin/touch', marker)

        def status():
            return json.loads(tool(env, SATQ, 'status', '--json').stdout)
        st = poll(lambda: (lambda s: s if s['waiting'] else None)(status()), 3.5) or status()
        rc, err = finish(job, 60)
        print('    impossible memory: rc %d; waiting phases seen: %s; %s' % (
            rc, [w['phase'] for w in st['waiting']], one_line(err)), file=sys.stderr)
        self.assertEqual(rc, 75)
        self.assertEqual([w['phase'] for w in st['waiting']], ['waiting for memory'])
        self.assertIn('waiting for memory', err)
        self.assertFalse(os.path.exists(marker))
        row = tsv(d)[-1]
        self.assertEqual((row['status'], row['rc'], row['wall_s']), ('admit-timeout', '75', '0'))
        self.assertGreaterEqual(float(row['wait_s']), 4.5)

    def test_memory_promised_to_running_jobs_counts(self):
        d, env = home('promise')
        avail = json.loads(tool(env, SATQ, 'status', '--json').stdout)['available_gb']
        if avail is None or avail < 12:
            self.skipTest('only %s GB available now' % avail)
        j1 = start(env, SATQ, 'run', '--admit-timeout', 30, '--lane', 't-promise', '--mem-gb', 6, '--cap', 30,
                   '--grace', 1, '--', '/bin/sleep', 12)

        def status():
            return json.loads(tool(env, SATQ, 'status', '--json').stdout)
        st = poll(lambda: (lambda s: s if s['promised_gb'] >= 5.5 else None)(status()), 5) or status()
        want = max(0.5, st['available_gb'] - 4 - 1.5)    # fits by 1.5 GB if nothing were promised; not with 6 GB
        r2 = tool(env, SATQ, 'run', '--lane', 't-promise', '--mem-gb', '%.1f' % want, '--cap', 5,
                  '--admit-timeout', 3, '--mem-recheck', 1, '--', '/usr/bin/true')
        rc1, err1 = finish(j1, 60)
        print('    promised %.1f GB while job 1 runs; job 2 asking %.1f GB of %.1f GB: rc %d' % (
            st['promised_gb'], want, st['available_gb'], r2.returncode), file=sys.stderr)
        self.assertEqual(rc1, 0, err1)
        self.assertGreaterEqual(st['promised_gb'], 5.5)
        self.assertEqual(r2.returncode, 75)

    def test_big_memory_waiter_does_not_block_a_small_job(self):
        # 10 GB free (a fake vm_stat) and 2 slots. A (6 GB) runs; B (9 GB) has to wait for memory; C (1 GB) fits next to
        # A. B waits holding no slot, so C takes the second slot at once (in 1.0, B sat on it until A had ended)
        d, env = home('hol')
        env['SATQ_VM_STAT'] = fake_vm_stat(d, 10)
        tagged, log = write(d, 'tagged.py', TAGGED), os.path.join(d, 'spans.log')
        base = ['run', '--reserve-gb', 0, '--admit-timeout', 60, '--slots', 2, '--mem-recheck', 0.3, '--cap', 60,
                '--lane', 't-hol']
        a = start(env, SATQ, *base, '--mem-gb', 6, '--', PY, '-I', tagged, log, 'A', 6)
        poll(lambda: 'A' in spans(log), 10, 0.1)
        b = start(env, SATQ, *base, '--mem-gb', 9, '--', PY, '-I', tagged, log, 'B', 0.5)

        def status():
            return json.loads(tool(env, SATQ, 'status', '--slots', 2, '--json').stdout)
        st = poll(lambda: (lambda s: s if [(w['satq_pid'], w['phase']) for w in s['waiting']]
                           == [(b.pid, 'waiting for memory')] else None)(status()), 5) or status()
        c = start(env, SATQ, *base, '--mem-gb', 1, '--', PY, '-I', tagged, log, 'C', 0.5)
        done = {n: finish(j, 60) for n, j in (('A', a), ('B', b), ('C', c))}
        sp = spans(log)
        print('    A 6 GB runs, B 9 GB waits, C 1 GB: C started %.1fs before A ended, B %.1fs after' % (
            sp['A'][1] - sp['C'][0], sp['B'][0] - sp['A'][1]), file=sys.stderr)
        self.assertEqual({n: rc for n, (rc, _) in done.items()}, {'A': 0, 'B': 0, 'C': 0}, done)
        self.assertEqual((st['busy'], len(st['waiting'])), (1, 1))         # B waits, holding no slot
        self.assertNotIn(b.pid, [s.get('satq_pid') for s in st['slots']])
        self.assertIn('waiting for memory', done['B'][1])
        self.assertLess(sp['C'][0], sp['A'][1])          # C ran while A still ran: it did not queue behind B
        self.assertGreater(sp['B'][0], sp['A'][1])       # B started once A's memory was free

    def test_no_overcommit_when_jobs_are_admitted_at_once(self):
        # 10 GB free (fake), 8 slots and 8 jobs of 2 to 5 GB (25 GB in all), started together: each would fit alone,
        # but the jobs that run at the same time never add up to more than 10 GB
        d, env = home('overcommit')
        env['SATQ_VM_STAT'] = fake_vm_stat(d, 10)
        tagged, log = write(d, 'tagged.py', TAGGED), os.path.join(d, 'spans.log')
        mems = [3, 3, 3, 3, 2, 2, 4, 5]
        jobs = [start(env, SATQ, 'run', '--reserve-gb', 0, '--admit-timeout', 90, '--slots', 8, '--mem-recheck', 0.3,
                      '--lane', 't-over', '--mem-gb', m, '--cap', 60, '--', PY, '-I', tagged, log, 'j%d:%d' % (i, m),
                      1.5) for i, m in enumerate(mems)]
        done = [finish(j, 120) for j in jobs]
        self.assertEqual([rc for rc, _ in done], [0] * len(mems), [err for _, err in done])
        ev = sorted([(se[0], 1, t) for t, se in spans(log).items()] + [(se[1], -1, t) for t, se in spans(log).items()])
        gb = most = n = peak_n = 0
        for _, x, tag in ev:                # an end at the same instant counts first
            gb += x * int(tag.split(':')[1])
            n += x
            most, peak_n = max(most, gb), max(peak_n, n)
        print('    8 jobs, 25 GB in all, 10 GB free: at most %d GB (%d jobs) at once' % (most, peak_n),
              file=sys.stderr)
        self.assertEqual(len(ev), 2 * len(mems))
        self.assertLessEqual(most, 10)
        self.assertGreaterEqual(peak_n, 2)  # and not one at a time: the gate is no stricter than it has to be

    def test_a_job_that_has_waited_long_goes_first(self):
        # 10 GB free (fake), SATQ_AGING_S=4. Small jobs (4 GB, 3 s) keep coming, one or two running at any time, so a
        # big job (9 GB) never sees 9 GB free by itself. Before it has waited 4 s, newer small jobs start ahead of it;
        # after that none does until it has started, and it starts once the small jobs running then have ended
        d, env = home('aging')
        env.update(SATQ_VM_STAT=fake_vm_stat(d, 10), SATQ_AGING_S='4')
        tagged, log = write(d, 'tagged.py', TAGGED), os.path.join(d, 'spans.log')
        base = ['run', '--reserve-gb', 0, '--admit-timeout', 90, '--slots', 6, '--mem-recheck', 0.3, '--cap', 60,
                '--lane', 't-aging']

        def job(tag, gb, secs):
            return start(env, SATQ, *base, '--mem-gb', gb, '--', PY, '-I', tagged, log, tag, secs)
        jobs = {'s0': job('s0', 4, 3)}
        time.sleep(1.5)
        jobs['s1'] = job('s1', 4, 3)
        time.sleep(0.3)
        jobs['big'] = job('big', 9, 1)
        time.sleep(1.2)
        n, end = 2, time.time() + 30
        while 'big' not in spans(log) and time.time() < end:      # newer small jobs, every 1.5 s, until big starts
            jobs['s%d' % n] = job('s%d' % n, 4, 3)
            n += 1
            time.sleep(1.5)
        done = {t: finish(p, 120) for t, p in jobs.items()}
        self.assertEqual([t for t, (rc, _) in done.items() if rc != 0], [], done)
        rows = {shlex.split(r['cmd'])[-2]: r for r in tsv(d)}

        def since(t):                       # when its satq was started
            return pt.utc_epoch(rows[t]['start_utc']) - float(rows[t]['wait_s'])

        def began(t):
            return pt.utc_epoch(rows[t]['start_utc'])
        newer = [t for t in rows if t != 'big' and since(t) > since('big')]
        ahead = sorted((t for t in newer if began(t) < began('big')), key=began)
        aged = since('big') + 4
        print('    big job waited %.1fs (aging 4 s) while %d newer small jobs came; %s started ahead of it, the last '
              '%.1fs after it had come' % (began('big') - since('big'), len(newer), ahead,
                                           began(ahead[-1]) - since('big') if ahead else 0), file=sys.stderr)
        self.assertTrue(ahead)                                          # newer jobs may go ahead at first ...
        self.assertEqual([t for t in ahead if began(t) > aged + 0.5], [])   # ... but not once it has waited 4 s
        self.assertLess(began('big') - since('big'), 4 + 3 + 3)        # then it starts as the running jobs end
        self.assertTrue([t for t in newer if began(t) > began('big')])  # though newer jobs were still coming
        self.assertTrue(any('goes first' in err for _, err in done.values()))

    def test_going_first_only_helps_a_job_that_can_fit(self):
        # SATQ_AGING_S=0 (a job goes first at once) and 10 GB free (fake). A job that needs more than the machine could
        # ever give it holds no one back; one that fits once the running jobs have ended does: a newer job starts only
        # if it leaves it its memory
        d, env = home('valves')
        env.update(SATQ_VM_STAT=fake_vm_stat(d, 10), SATQ_AGING_S='0')
        tagged, log = write(d, 'tagged.py', TAGGED), os.path.join(d, 'spans.log')
        base = ['run', '--reserve-gb', 0, '--slots', 4, '--mem-recheck', 0.3, '--cap', 60, '--admit-timeout']
        never = start(env, SATQ, *base, 4, '--lane', 't-never', '--mem-gb', 50, '--', '/usr/bin/true')
        base.append(30)
        time.sleep(1)
        t = time.time()
        small = tool(env, SATQ, *base, '--lane', 't-small', '--mem-gb', 1, '--', PY, '-I', tagged, log, 'small', 0.2)
        took = time.time() - t
        rc_never, _ = finish(never, 30)
        run = start(env, SATQ, *base, '--lane', 't-run', '--mem-gb', 4, '--', PY, '-I', tagged, log, 'run', 4)
        poll(lambda: 'run' in spans(log), 10, 0.1)
        big = start(env, SATQ, *base, '--lane', 't-big', '--mem-gb', 9, '--', PY, '-I', tagged, log, 'big', 2)
        poll(lambda: [w['phase'] for w in json.loads(tool(env, SATQ, 'status', '--json').stdout)['waiting']]
             == ['waiting for memory'], 10)         # it has tried once, so it has a ticket: the next job is newer
        newer = start(env, SATQ, *base, '--lane', 't-newer', '--mem-gb', 1, '--', PY, '-I', tagged, log, 'newer', 0.2)
        done = [finish(j, 60) for j in (run, big, newer)]
        sp = spans(log)
        print('    a 50 GB job waiting: a 1 GB job ran in %.1fs; a 9 GB job waiting for a 4 GB one: a newer 1 GB job '
              'started %.1fs after the 4 GB one ended' % (took, sp['newer'][0] - sp['run'][1]), file=sys.stderr)
        self.assertEqual((small.returncode, rc_never), (0, 75), small.stderr)
        self.assertLess(took, 3)                        # not held back by a job that could never start
        self.assertEqual([rc for rc, _ in done], [0, 0, 0], [err for _, err in done])
        self.assertGreater(sp['newer'][0], sp['run'][1])        # held back while the 9 GB job could not fit ...
        self.assertIn('goes first', done[2][1])
        self.assertLess(sp['newer'][0], sp['big'][1])           # ... then it ran next to it: 1 + 9 GB fit in 10

    def test_status_counts_each_job_once(self):
        # every satq is counted once by satq status, as a busy slot or as a waiting job: a stand-in for a satq 1.0
        # holding slot 0 while it waits for memory (busy only), two jobs running in slots 1 and 2, a big job (with
        # --slots 4) waiting for memory while slot 3 is free, and two small jobs (--slots 3) waiting for a slot
        d, env = home('count')
        env['SATQ_VM_STAT'] = fake_vm_stat(d, 10)
        ready = os.path.join(d, 'old.ready')
        old = subprocess.Popen([PY, '-I', '-c', OLD_WAITER, os.path.join(d, 'locks', 'satq-slot0'),
                                os.path.join(d, 'run', 'satq-%d.json'), ready])
        self.addCleanup(lambda: (old.kill(), old.wait()))
        wait_file(ready)
        base = ['run', '--reserve-gb', 0, '--admit-timeout', 60, '--mem-recheck', 0.3, '--cap', 60, '--lane', 't-count']
        jobs = [start(env, SATQ, *base, '--slots', 3, '--mem-gb', 4, '--', '/bin/sleep', 10) for _ in range(2)]
        looks = []

        def status():
            looks.append(json.loads(tool(env, SATQ, 'status', '--slots', 4, '--json').stdout))
            return looks[-1]
        poll(lambda: status()['busy'] == 3, 10)
        big = start(env, SATQ, *base, '--slots', 4, '--mem-gb', 9, '--', '/bin/sleep', 0.5)
        jobs += [big] + [start(env, SATQ, *base, '--slots', 3, '--mem-gb', 1, '--', '/bin/sleep', 0.5)
                         for _ in range(2)]
        want = [(big.pid, 'waiting for memory')] + [(j.pid, 'waiting for a slot') for j in jobs[3:]]
        st = poll(lambda: (lambda s: s if sorted((w['satq_pid'], w['phase']) for w in s['waiting']) == sorted(want)
                           else None)(status()), 8) or status()
        for _ in range(5):
            status()
        text = tool(env, SATQ, 'status', '--slots', 4).stdout
        old.kill()
        old.wait()
        done = [finish(j, 90) for j in jobs]
        print('    1.0 stand-in in slot 0, 2 running, 3 waiting: busy %d, waiting %s, promised %s GB; %d looks' % (
            st['busy'], [w['phase'] for w in st['waiting']], st['promised_gb'], len(looks)), file=sys.stderr)
        self.assertEqual([rc for rc, _ in done], [0] * 5, [err for _, err in done])
        self.assertEqual(st['busy'], 3)
        self.assertEqual(sorted((w['satq_pid'], w['phase']) for w in st['waiting']), sorted(want))
        self.assertEqual(st['promised_gb'], 8.0)        # the 1.0 job has not been admitted: it promises nothing
        self.assertIn(old.pid, counted(st))
        for s in looks:                                 # in every look, each satq at most once
            self.assertEqual(len(counted(s)), len(set(counted(s))), s)
            self.assertNotIn(old.pid, [w['satq_pid'] for w in s['waiting']])
        self.assertRegex(text, r'slot 0  busy  lane t-old .* waiting for memory')

    def ticket(self, d, frozen=False, **spec):
        """A stand-in for a waiting satq (TICKET), stopped at the end of the test."""
        ready = os.path.join(d, 'ticket.ready')
        p = subprocess.Popen([PY, '-I', '-c', TICKET, os.path.join(d, 'locks'), json.dumps(spec), ready]
                             + (['frozen'] if frozen else []))
        self.addCleanup(lambda: (p.kill(), p.wait()))
        wait_file(ready)
        return p

    def test_a_newer_job_takes_a_slot_the_first_job_cannot_use(self):
        # 3 slots, 10 GB free (fake). W (a stand-in, 9 GB, --slots 1) goes first and has slot 0 free. A newer job N
        # (1 GB, --slots 3) leaves W its memory and takes slot 1 or 2: it neither takes slot 0 nor holds back for W
        # (it would give up at --admit-timeout 5)
        d, env = home('slot-choice')
        env['SATQ_VM_STAT'] = fake_vm_stat(d, 10)
        self.ticket(d, mem_gb=9, reserve_gb=0, slots=1, aging_s=0, waited=30)
        r = tool(env, SATQ, 'run', '--reserve-gb', 0, '--admit-timeout', 5, '--slots', 3, '--lane', 't-choice',
                 '--mem-gb', 1, '--cap', 10, '--', '/usr/bin/true')
        print('    W (--slots 1) goes first with slot 0 free; N (--slots 3): rc %d, slot %s' % (
            r.returncode, tsv(d)[-1]['slot']), file=sys.stderr)
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn(tsv(d)[-1]['slot'], ('1', '2'))

    def test_a_job_that_left_its_slot_to_the_first_job_takes_one_freed_later(self):
        # 2 slots, 10 GB free (fake). R (0 GB) runs 4 s in one slot; W (a stand-in, 9 GB, --slots 2) goes first. A
        # newer job N (1 GB, --mem-recheck 40) would take W's only free slot, so it waits; once R has ended there is a
        # slot for each, and N starts within a poll, not at its next --mem-recheck (it would give up first, at
        # --admit-timeout 12)
        d, env = home('slot-freed')
        env['SATQ_VM_STAT'] = fake_vm_stat(d, 10)
        tagged, log = write(d, 'tagged.py', TAGGED), os.path.join(d, 'spans.log')
        base = ['run', '--reserve-gb', 0, '--slots', 2, '--cap', 30, '--lane', 't-freed']
        r = start(env, SATQ, *base, '--mem-gb', 0, '--', PY, '-I', tagged, log, 'R', 4)
        poll(lambda: 'R' in spans(log), 10, 0.1)
        self.ticket(d, mem_gb=9, reserve_gb=0, slots=2, aging_s=0, waited=30)
        n = start(env, SATQ, *base, '--mem-gb', 1, '--mem-recheck', 40, '--admit-timeout', 12, '--', PY, '-I', tagged,
                  log, 'N', 0.2)
        (rc_n, err_n), (rc_r, _) = finish(n, 60), finish(r, 60)
        sp = spans(log)
        print('    N left W its only free slot; R ended, N started %s s later' % (
            '%.1f' % (sp['N'][0] - sp['R'][1]) if 'N' in sp else '-'), file=sys.stderr)
        self.assertEqual((rc_n, rc_r), (0, 0), err_n)
        self.assertIn('goes first', err_n)
        self.assertLess(sp['N'][0] - sp['R'][1], 3.5)

    def test_the_job_others_hold_back_for_checks_at_every_poll(self):
        # SATQ_AGING_S=0, 10 GB free (fake). R (4 GB) runs 3 s. A (50 GB) can never fit; B (9 GB, --mem-recheck 40)
        # would fit once R has ended. Newer jobs pass A over and hold back for B, so B goes first: it checks every 2 s
        # and starts within a poll of R's end, not at its next --mem-recheck (it would give up first, at
        # --admit-timeout 15)
        d, env = home('first-filter')
        env.update(SATQ_VM_STAT=fake_vm_stat(d, 10), SATQ_AGING_S='0')
        tagged, log = write(d, 'tagged.py', TAGGED), os.path.join(d, 'spans.log')
        base = ['run', '--reserve-gb', 0, '--slots', 3, '--cap', 30, '--lane', 't-filter']
        r = start(env, SATQ, *base, '--mem-gb', 4, '--', PY, '-I', tagged, log, 'R', 3)
        poll(lambda: 'R' in spans(log), 10, 0.1)
        a = start(env, SATQ, *base, '--mem-gb', 50, '--admit-timeout', 10, '--', '/usr/bin/true')
        ticket_of(d, a.pid)
        b = start(env, SATQ, *base, '--mem-gb', 9, '--mem-recheck', 40, '--admit-timeout', 15, '--', PY, '-I', tagged,
                  log, 'B', 0.2)
        done = {t: finish(p, 60) for t, p in (('R', r), ('A', a), ('B', b))}
        sp = spans(log)
        print('    A (50 GB) never fits; B (9 GB) started %s s after R ended' % (
            '%.1f' % (sp['B'][0] - sp['R'][1]) if 'B' in sp else '-'), file=sys.stderr)
        self.assertEqual({t: rc for t, (rc, _) in done.items()}, {'R': 0, 'A': 75, 'B': 0}, done['B'][1])
        self.assertLess(sp['B'][0] - sp['R'][1], 3.5)

    def test_a_job_that_ages_mid_recheck_checks_at_once(self):
        # one slot, SATQ_AGING_S=3, memory from a file (fake vm_stat). A (10 GB, --mem-recheck 12, --admit-timeout 8)
        # finds 5 GB at its first check; from t=1 there are 50 GB. A has waited 3 s at t=3 and goes first, and a newer
        # job B (from t=4.5) would hold back for it: A checks as soon as it goes first, rather than sleep out its
        # --mem-recheck (it would give up at t=8, the slot idle all the while)
        d, env = home('aging-mid')
        memf = write(d, 'mem_gb', '5')
        env.update(SATQ_VM_STAT=file_vm_stat(d, memf), SATQ_AGING_S='3')
        tagged, log = write(d, 'tagged.py', TAGGED), os.path.join(d, 'spans.log')
        base = ['run', '--reserve-gb', 0, '--slots', 1, '--cap', 30, '--lane', 't-aging-mid']
        t0 = time.time()
        a = start(env, SATQ, *base, '--mem-gb', 10, '--mem-recheck', 12, '--admit-timeout', 8, '--', PY, '-I', tagged,
                  log, 'A', 1)
        poll(lambda: phase(d, a.pid) == 'waiting for memory', 5, 0.05)
        time.sleep(max(0.0, t0 + 1 - time.time()))
        write(d, 'mem_gb', '50')
        time.sleep(max(0.0, t0 + 4.5 - time.time()))
        b = start(env, SATQ, *base, '--mem-gb', 1, '--mem-recheck', 0.3, '--admit-timeout', 30, '--', PY, '-I', tagged,
                  log, 'B', 0.2)
        (rc_a, err_a), (rc_b, err_b) = finish(a, 60), finish(b, 60)
        sp = spans(log)
        print('    A aged at t=3 (memory free from t=1, its next --mem-recheck at t=12): rc %d, started at t=%s' % (
            rc_a, '%.1f' % (sp['A'][0] - t0) if 'A' in sp else '-'), file=sys.stderr)
        self.assertEqual((rc_a, rc_b), (0, 0), (err_a, err_b))
        self.assertLess(sp['A'][0] - t0, 7)
        self.assertLess(sp['A'][0], sp['B'][0])

    def test_the_next_oldest_job_goes_first_once_the_first_has_started(self):
        # SATQ_AGING_S=0, 10 GB free (fake). R (4 GB) runs 3 s; A (9 GB) and then B (8 GB, --mem-recheck 40) wait, and A
        # goes first. A starts when R ends; then B goes first: it checks every 2 s and starts within a poll of A's end,
        # not at its next --mem-recheck (it would give up first, at --admit-timeout 20)
        d, env = home('next-first')
        env.update(SATQ_VM_STAT=fake_vm_stat(d, 10), SATQ_AGING_S='0')
        tagged, log = write(d, 'tagged.py', TAGGED), os.path.join(d, 'spans.log')
        base = ['run', '--reserve-gb', 0, '--slots', 3, '--cap', 30, '--lane', 't-next']
        r = start(env, SATQ, *base, '--mem-gb', 4, '--', PY, '-I', tagged, log, 'R', 3)
        poll(lambda: 'R' in spans(log), 10, 0.1)
        a = start(env, SATQ, *base, '--mem-gb', 9, '--admit-timeout', 30, '--', PY, '-I', tagged, log, 'A', 3)
        ticket_of(d, a.pid)
        b = start(env, SATQ, *base, '--mem-gb', 8, '--mem-recheck', 40, '--admit-timeout', 20, '--', PY, '-I', tagged,
                  log, 'B', 0.2)
        done = {t: finish(p, 60) for t, p in (('R', r), ('A', a), ('B', b))}
        sp = spans(log)
        print('    A started %s s after R ended, B %s s after A ended' % (
            '%.1f' % (sp['A'][0] - sp['R'][1]) if 'A' in sp else '-',
            '%.1f' % (sp['B'][0] - sp['A'][1]) if 'B' in sp and 'A' in sp else '-'), file=sys.stderr)
        self.assertEqual({t: rc for t, (rc, _) in done.items()}, {'R': 0, 'A': 0, 'B': 0}, done['B'][1])
        self.assertLess(sp['A'][0] - sp['R'][1], 3.5)
        self.assertLess(sp['B'][0] - sp['A'][1], 3.5)

    def test_waiting_jobs_do_not_crowd_the_admission_lock(self):
        # Waiting jobs take the admission lock only to be admitted, and once to make their ticket. 1: a job waiting for
        # a slot keeps checking in (touching its ticket) while another process holds the lock for 7 s, so it keeps its
        # turn: it never waits long for the lock (this part alone would not show that it looks without the lock). 2:
        # ten jobs waiting for memory next to a free slot check memory (vm_stat) without the lock, and less often than
        # --mem-recheck 0.2 asks: with 11 jobs waiting, each about every 11 x 0.25 s
        d, env = home('crowd')
        lock, calls = os.path.join(d, 'locks', 'satq-admit.lock'), os.path.join(d, 'vm_stat.log')
        env['SATQ_VM_STAT'] = spy_vm_stat(d, 10, lock, calls)
        base = ['run', '--reserve-gb', 0, '--cap', 60, '--lane', 't-crowd', '--admit-timeout', 60]
        r = start(env, SATQ, *base, '--slots', 1, '--mem-gb', 4, '--', '/bin/sleep', 60)        # holds slot 0
        poll(lambda: json.loads(tool(env, SATQ, 'status', '--slots', 2, '--json').stdout)['slots'][0].get('job_pid'),
             10)
        s = start(env, SATQ, *base, '--slots', 1, '--mem-gb', 0, '--', '/usr/bin/true')
        tk = ticket_of(d, s.pid)
        ws = []
        try:
            with open(lock, 'a+') as lk:
                fcntl.flock(lk, fcntl.LOCK_EX)
                m0 = os.stat(tk).st_mtime
                time.sleep(7)
                m1 = os.stat(tk).st_mtime
            ws = [start(env, SATQ, *base, '--slots', 2, '--mem-gb', 8, '--mem-recheck', 0.2, '--', '/usr/bin/true')
                  for _ in range(10)]
            for w in ws:
                ticket_of(d, w.pid)
            time.sleep(1)
            t0 = time.time()
            time.sleep(5)
            t1 = time.time()
            seen = [h for t, h in (line.split() for line in read(calls).splitlines()) if t0 <= float(t) < t1]
        finally:
            for p in [s, r] + ws:
                p.send_signal(signal.SIGTERM)
            for p in [s, r] + ws:
                finish(p, 60)
        print('    slot waiter touched its ticket %.1f s on during a 7 s hold of the lock; 10 memory waiters: %d '
              'checks in 5 s, %d of them under the lock' % (m1 - m0, len(seen), seen.count('held')), file=sys.stderr)
        self.assertGreaterEqual(m1 - m0, 4)
        self.assertTrue(seen)
        self.assertEqual(seen.count('held'), 0)
        self.assertLessEqual(len(seen), 24)

    def test_a_freed_slot_brings_one_memory_check_not_a_crowd(self):
        # twelve 1-second jobs started together share 2 slots. Each time a slot frees, the jobs waiting for one race for
        # it under the admission lock, and only the first to get the lock checks memory (vm_stat); the others find the
        # slot taken at a glance. About one memory check per job, not one per waiting job each time a slot frees
        d, env = home('race')
        lock, calls = os.path.join(d, 'locks', 'satq-admit.lock'), os.path.join(d, 'vm_stat.log')
        env['SATQ_VM_STAT'] = spy_vm_stat(d, 10, lock, calls)
        jobs = [start(env, SATQ, 'run', '--reserve-gb', 0, '--admit-timeout', 90, '--slots', 2, '--lane', 't-race',
                      '--mem-gb', 0.1, '--cap', 30, '--', '/bin/sleep', 1) for _ in range(12)]
        done = [finish(j, 120) for j in jobs]
        n = len(read(calls).splitlines())
        print('    12 jobs started together on 2 slots: %d memory checks' % n, file=sys.stderr)
        self.assertEqual([rc for rc, _ in done], [0] * 12, [err for _, err in done])
        self.assertLessEqual(n, 16)

    def test_a_job_that_found_room_waits_out_a_busy_lock_without_checking_again(self):
        # three jobs waiting for memory (--mem-recheck 1; vm_stat reports 1 GB, then 50 GB) find room while another
        # process holds the admission lock for 8 s. Each checks memory once, then keeps trying for the lock (2 s at a
        # time) without checking memory before each try, which would make 4 checks each; once the lock is free, all
        # three start
        d, env = home('busy-lock')
        memf, calls = write(d, 'mem_gb', '1'), os.path.join(d, 'vm_stat.log')
        env['SATQ_VM_STAT'] = file_vm_stat(d, memf, calls)
        lock = os.path.join(d, 'locks', 'satq-admit.lock')
        ws = [start(env, SATQ, 'run', '--reserve-gb', 0, '--admit-timeout', 60, '--slots', 3, '--lane', 't-busy',
                    '--mem-gb', 2, '--mem-recheck', 1, '--cap', 30, '--', '/usr/bin/true') for _ in range(3)]
        try:
            for w in ws:
                ticket_of(d, w.pid)
            time.sleep(1)
            with open(lock, 'a+') as lk:
                fcntl.flock(lk, fcntl.LOCK_EX)
                write(d, 'mem_gb', '50')
                n0 = len(read(calls).splitlines())
                time.sleep(8)
                seen = read(calls).splitlines()[n0:]
        finally:
            write(d, 'mem_gb', '50')            # whatever happened, they start once the lock is free
            done = [finish(w, 60) for w in ws]
        per = [seen.count(str(w.pid)) for w in ws]
        print('    3 jobs found room while the admission lock was held for 8 s: memory checks per job %s' % per,
              file=sys.stderr)
        self.assertEqual([rc for rc, _ in done], [0] * 3, [err for _, err in done])
        self.assertTrue(seen)
        self.assertLessEqual(max(per), 2)

    def test_a_check_that_ends_past_the_timeout_says_so(self):
        # a check that finds a slot and memory but ends after --admit-timeout does not admit the job (exit 75), and satq
        # says so, not what an earlier check lacked: vm_stat reports 1 GB, then (after the first check) takes 3 s to
        # report 50 GB, past --admit-timeout 2
        d, env = home('late')
        flag = os.path.join(d, 'plenty')
        vm = write(d, 'vm_stat.sh', '#!/bin/sh\nif [ -e %s ]; then sleep 3; gb=50; else gb=1; fi\n'
                                    'echo "Mach Virtual Memory Statistics: (page size of 16384 bytes)"\n'
                                    'echo "Pages free: $((gb * 65536))."\necho "Pages inactive: 0."\n'
                                    'echo "Pages speculative: 0."\n' % shlex.quote(flag))
        os.chmod(vm, 0o755)
        env['SATQ_VM_STAT'] = vm
        job = start(env, SATQ, 'run', '--reserve-gb', 0, '--admit-timeout', 2, '--mem-recheck', 0.3, '--lane', 't-late',
                    '--mem-gb', 4, '--cap', 30, '--', '/usr/bin/true')
        poll(lambda: phase(d, job.pid) == 'waiting for memory', 5, 0.05)
        open(flag, 'w').close()
        rc, err = finish(job, 60)
        print('    a check ended past --admit-timeout: rc %d; %s' % (rc, one_line(err)), file=sys.stderr)
        self.assertEqual(rc, 75)
        self.assertIn('found too late', err)
        self.assertNotIn('memory did not allow', err)
        self.assertEqual(tsv(d)[-1]['status'], 'admit-timeout')

    def test_status_answers_while_the_admission_lock_is_busy(self):
        # satq status waits only briefly for the admission lock (an admission holds it for a moment), then reads
        # without it: a caller polling satq status with a short timeout gets its answer
        d, env = home('status-lock')
        with open(os.path.join(d, 'locks', 'satq-admit.lock'), 'a+') as lk:
            fcntl.flock(lk, fcntl.LOCK_EX)
            t = time.time()
            r = tool(env, SATQ, 'status', '--slots', 2, '--json', timeout=60)
            took = time.time() - t
        print('    satq status with the admission lock held elsewhere: answered in %.1fs' % took, file=sys.stderr)
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual([s['busy'] for s in json.loads(r.stdout)['slots']], [False, False])
        self.assertLess(took, 5)

    def test_status_lists_processes_after_reading_the_slots(self):
        # a job admitted while satq status waits for the admission lock is shown alive, with its memory: status lists
        # the processes after it has read the slots, not before (it would then call the new job and its satq dead)
        for trial in range(3):
            d, env = home('status-order-%d' % trial)
            ready = os.path.join(d, 'new.ready')
            with open(os.path.join(d, 'locks', 'satq-admit.lock'), 'a+') as lk:
                fcntl.flock(lk, fcntl.LOCK_EX)
                st = start(env, SATQ, 'status', '--slots', 1, '--json')
                time.sleep(0.8)         # status has started and waits for the lock
                new = subprocess.Popen([PY, '-I', '-c', ADMITTED, os.path.join(d, 'locks', 'satq-slot0'), ready],
                                       start_new_session=True)
                self.addCleanup(lambda p=new: (p.kill(), p.wait()))
                wait_file(ready, 5)
            s0 = json.loads(st.communicate(timeout=60)[0])['slots'][0]
            if s0['busy']:              # else status read the slots before the stand-in had taken one: try again
                break
        print('    admitted while status waited: %s' % {k: s0.get(k) for k in ('busy', 'satq_alive', 'job_alive',
                                                                             'rss_gb')}, file=sys.stderr)
        self.assertTrue(s0['busy'])
        self.assertEqual((s0['satq_pid'], s0['satq_alive'], s0['job_alive']), (new.pid, True, True))
        self.assertGreater(s0['rss_gb'], 0)

    def test_status_lists_a_waiting_job_from_its_first_check_with_what_it_lacks(self):
        # a waiting job records what it lacks (its phase) before it lets the admission lock go, and satq status reads
        # the waiting jobs under that lock, so status never shows a phase the job has not found. A job that lacks only
        # memory (vm_stat, slowed to 1 s, reports 1 GB) is stopped (SIGSTOP) while status looks, twice: while it waits
        # for the lock to make its first check (status does not list it: it has found nothing yet), and the instant it
        # lets go of the lock after that check (status lists it as waiting for memory, not for a slot)
        d, env = home('phase')
        slow = write(d, 'vm_stat-slow.sh', '#!/bin/sh\nsleep 1\n'
                                           'echo "Mach Virtual Memory Statistics: (page size of 16384 bytes)"\n'
                                           'echo "Pages free: 65536."\necho "Pages inactive: 0."\n'
                                           'echo "Pages speculative: 0."\n')
        os.chmod(slow, 0o755)
        senv = dict(env, SATQ_VM_STAT=fake_vm_stat(d, 1))      # satq status reads memory too: without the delay
        os.makedirs(os.path.join(d, 'run'), exist_ok=True)
        # the run file of a satq that has died (no process has pid 999999): the job removes it just before its first
        # try, so once it has gone the job is about to take the admission lock
        stale = write(os.path.join(d, 'run'), 'satq-999999.json', '{}')
        looks = []

        def look(pid):              # (the job is stopped meanwhile)
            st = json.loads(tool(senv, SATQ, 'status', '--json').stdout)
            looks.append([w['phase'] for w in st['waiting'] if w['satq_pid'] == pid])
        with open(os.path.join(d, 'locks', 'satq-admit.lock'), 'a+') as lk:
            fcntl.flock(lk, fcntl.LOCK_EX)
            job = start(dict(env, SATQ_VM_STAT=slow), SATQ, 'run', '--reserve-gb', 0, '--admit-timeout', 60, '--lane',
                        't-phase', '--mem-gb', 50, '--cap', 5, '--', '/usr/bin/true')
            self.addCleanup(lambda: (job.kill(), job.wait()))
            poll(lambda: not os.path.exists(stale), 10, 0.01)
            time.sleep(0.3)                                     # it waits for the lock now, to make its first check
            os.kill(job.pid, signal.SIGSTOP)
            fcntl.flock(lk, fcntl.LOCK_UN)
            try:
                look(job.pid)
            finally:
                os.kill(job.pid, signal.SIGCONT)
            end = time.time() + 20
            while time.time() < end and lock_free(lk):          # until the job holds the lock: its first check
                fcntl.flock(lk, fcntl.LOCK_UN)
                time.sleep(0.001)
            held = time.time() < end
            while held and time.time() < end and not lock_free(lk):    # until it lets go of it
                pass
            let_go = held and time.time() < end
            if let_go:
                os.kill(job.pid, signal.SIGSTOP)                # at once (this process holds the lock now)
            fcntl.flock(lk, fcntl.LOCK_UN)
            if let_go:
                try:
                    look(job.pid)
                finally:
                    os.kill(job.pid, signal.SIGCONT)
        job.send_signal(signal.SIGTERM)
        rc, err = finish(job, 60)
        print('    a job lacking only memory, as satq status lists it: while it waited to make its first check %s; '
              'the instant it let go of the lock after that check %s' % tuple(looks + [None] * (2 - len(looks))),
              file=sys.stderr)
        self.assertFalse(os.path.exists(stale))
        self.assertTrue(let_go, 'the job never held the admission lock, or never let go of it')
        self.assertEqual(looks, [[], ['waiting for memory']])
        self.assertEqual((rc, [r['status'] for r in tsv(d)]), (128 + signal.SIGTERM, ['aborted']), err)

    def test_aging_survives_wall_clock_steps(self):
        # how long a job has waited, and which of two jobs came first, are measured on the uptime clock, which never
        # steps, not on UTC times. W (a stand-in, 9 GB, --slots 1, SATQ_AGING_S 600) and a newer job N (1 GB) that would
        # take W's only slot: N holds back exactly when W has really waited 600 s and still checks in
        cases = [('the clock stepped an hour ahead since W came; W has waited 1 s', dict(waited=1, step=3600),
                  False, 0),
                 ('the clock stepped an hour back since W came; W has waited 700 s', dict(waited=700, step=-3600),
                  False, 75),
                 ('W was stopped just after the clock stepped back an hour', dict(waited=700), True, 0)]
        for i, (what, spec, frozen, want) in enumerate(cases):
            d, env = home('clock-step-%d' % i)
            env['SATQ_VM_STAT'] = fake_vm_stat(d, 10)
            self.ticket(d, frozen=frozen, mem_gb=9, reserve_gb=0, slots=1, aging_s=600, **spec)
            r = tool(env, SATQ, 'run', '--reserve-gb', 0, '--admit-timeout', 3, '--slots', 1, '--lane', 't-step',
                     '--mem-gb', 1, '--cap', 10, '--', '/usr/bin/true')
            print('    %s: N rc %d' % (what, r.returncode), file=sys.stderr)
            self.assertEqual(r.returncode, want, (what, r.stderr))
            if want:
                self.assertIn('goes first', r.stderr)

    def test_sigterm_to_satq_stops_the_job(self):
        d, env = home('abort')
        tree, pidf = write(d, 'tree.py', TREE), os.path.join(d, 'tree.pids')
        job = start(env, SATQ, *RUN, '--lane', 't-abort', '--mem-gb', 0, '--cap', 120, '--grace', 2, '--', PY, '-I',
                    tree, pidf, 0)
        pids = [int(x) for x in wait_file(pidf).split()]
        time.sleep(0.5)
        t = time.time()
        job.send_signal(signal.SIGTERM)
        rc, _ = finish(job, 60)
        print('    SIGTERM to satq: rc %d after %.1fs' % (rc, time.time() - t), file=sys.stderr)
        self.assertEqual(rc, 128 + signal.SIGTERM)
        self.assertEqual(wait_dead(pids, 5), [])
        self.assertEqual(tsv(d)[-1]['status'], 'aborted')

    def test_signal_during_cap_cleanup_shortens_grace(self):
        d, env = home('hurry')
        tree, pidf = write(d, 'tree.py', TREE), os.path.join(d, 'tree.pids')
        job = start(env, SATQ, *RUN, '--lane', 't-hurry', '--mem-gb', 0, '--cap', 2, '--grace', 60, '--', PY, '-I',
                    tree, pidf, 0)
        pids = [int(x) for x in wait_file(pidf).split()]
        time.sleep(3.5)                      # the cap has passed: satq is in its 60 s grace period
        t = time.time()
        job.send_signal(signal.SIGTERM)
        rc, err = finish(job, 90)
        el = time.time() - t
        print('    SIGTERM during a 60 s grace: rc %d after %.1fs' % (rc, el), file=sys.stderr)
        self.assertEqual(rc, 128 + signal.SIGTERM)
        self.assertLess(el, 10 + 5 + 5)
        self.assertEqual(wait_dead(pids, 5), [])
        self.assertEqual(tsv(d)[-1]['status'], 'aborted')

    def test_cap_still_enforced_when_ps_fails(self):
        d, env = home('nops')
        env['SATQ_PS'] = '/usr/bin/false'
        pidf = os.path.join(d, 'job.pid')
        t = time.time()
        r = tool(env, SATQ, *RUN, '--lane', 't-nops', '--mem-gb', 0, '--cap', 2, '--grace', 1, '--', '/bin/sh', '-c',
                 'echo $$ > %s; trap "" TERM; /bin/sleep 300' % pidf)
        el = time.time() - t
        job = int(read(pidf))
        print('    ps failing: rc %d after %.1fs; %s' % (r.returncode, el, one_line(r.stderr)[-250:]), file=sys.stderr)
        self.assertEqual(r.returncode, 124)
        self.assertEqual(wait_dead([job], 5), [])
        self.assertLess(el, 2 + 1 + 5 + 8)
        self.assertIn('cannot list processes', r.stderr)
        self.assertEqual(tsv(d)[-1]['status'], 'capped')

    def test_protected_member_of_the_job_group_is_never_signalled(self):
        d, env = home('protgroup')
        pidf = os.path.join(d, 'dummy.pid')
        launch = write(d, 'launch.sh', "'%s' -c 'import time; time.sleep(120)' %s </dev/null >/dev/null 2>&1 &"
                                       "\necho $! > %s\ntrap '' TERM\n/bin/sleep 300\n" % (PY, MARKER, pidf))
        r = tool(env, SATQ, *RUN, '--lane', 't-protgroup', '--mem-gb', 0, '--cap', 2, '--grace', 1, '--', '/bin/sh',
                 launch)
        dummy = int(read(pidf))
        self.addCleanup(lambda: alive(dummy) and os.kill(dummy, signal.SIGKILL))
        lst = json.loads(lanes(env, 'list', '--json').stdout)
        print('    protected process in the job group: rc %d, alive %s; still registered: %s; %s' % (
            r.returncode, alive(dummy), [(e['source'], e['procs']) for e in lst], one_line(r.stderr)[-160:]),
            file=sys.stderr)
        self.assertEqual(r.returncode, 124)
        self.assertTrue(alive(dummy))               # never signalled, not even by the SIGKILL of the group
        self.assertIn('not signalled (protected): %d' % dummy, r.stderr)
        self.assertEqual([(e['source'], e['procs']) for e in lst], [('satq', 1)])

    def test_job_that_exits_at_once_but_leaves_a_process_stays_registered(self):
        d, env = home('early')
        slowps = write(d, 'slowps.sh', '#!/bin/sh\n/bin/sleep 0.3\nexec /bin/ps "$@"\n')   # the job is surely gone
        os.chmod(slowps, 0o755)                                                       # before satq's first look
        env['SATQ_PS'] = slowps
        pidf = os.path.join(d, 'dummy.pid')
        launch = write(d, 'launch.sh', "'%s' -c 'import time; time.sleep(120)' %s </dev/null >/dev/null 2>&1 &"
                                       "\necho $! > %s\n" % (PY, MARKER, pidf))
        r = tool(env, SATQ, *RUN, '--lane', 't-early', '--mem-gb', 0, '--cap', 30, '--grace', 1, '--', '/bin/sh',
                 launch)
        dummy = int(read(pidf))
        self.addCleanup(lambda: alive(dummy) and os.kill(dummy, signal.SIGKILL))
        lst = json.loads(lanes(env, 'list', '--json').stdout)
        print('    job exited at once, left a protected process: rc %d; registered: %s' % (
            r.returncode, [(e['source'], e['procs']) for e in lst]), file=sys.stderr)
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertTrue(alive(dummy))
        self.assertEqual([(e['source'], e['procs']) for e in lst], [('satq', 1)])

    def test_hanging_ps_does_not_stretch_the_cap(self):
        d, env = home('slowps')
        slowps = write(d, 'slowps.sh', '#!/bin/sh\nexec /bin/sleep 30\n')
        os.chmod(slowps, 0o755)
        env['SATQ_PS'] = slowps
        pidf = os.path.join(d, 'job.pid')
        r = tool(env, SATQ, *RUN, '--lane', 't-slowps', '--mem-gb', 0, '--cap', 3, '--grace', 1, '--', '/bin/sh',
                 '-c', 'echo $$ > %s; trap "" TERM; /bin/sleep 300' % pidf)
        job = int(read(pidf))
        row = tsv(d)[-1]
        print('    ps hangs 30 s per call: rc %d, job wall %ss (cap 3, grace 1)' % (r.returncode, row['wall_s']),
              file=sys.stderr)
        self.assertEqual(r.returncode, 124)
        self.assertEqual(wait_dead([job], 5), [])
        self.assertLess(float(row['wall_s']), 3 + 1 + 5 + 6)

    def test_spawn_error_usage_and_refusals(self):
        d, env = home('errors')
        # a command that cannot be started is a spawn error at any niceness: --nice 0, the default (15) and one above
        # satq's own (this process's, unless that is 20), which satq gives the job's process just before exec
        cur = os.getpriority(os.PRIO_PROCESS, 0)
        nices = [['--nice', 0], [], ['--nice', min(20, max(0, cur) + 1)]]
        progs = [os.path.join(d, 'no-such-program'), write(d, 'not-executable', '#!/bin/sh\nexit 0\n')]
        print('    spawn errors with satq at niceness %d: --nice 0, 15 and %d' % (cur, nices[-1][1]), file=sys.stderr)
        for nice in nices:
            for prog in progs:
                r = tool(env, SATQ, *RUN, '--lane', 't-err', '--mem-gb', 0, '--cap', 5, *nice, '--', prog)
                self.assertEqual((r.returncode, tsv(d)[-1]['status']), (127, 'spawn-error'), (nice, prog, r.stderr))
                self.assertIn('satq: could not start %s' % prog, r.stderr)
        bad = [['--lane', 'bad lane'], ['--cap', 0], ['--cap', 'nan'], ['--cap', 'inf'], ['--grace', 'inf'],
               ['--mem-gb', 'nan'], ['--admit-timeout', 'inf']]
        for extra in bad:
            r = tool(env, SATQ, 'run', '--lane', 'x', '--mem-gb', 0, '--cap', 5, *extra, '--', '/usr/bin/true')
            self.assertEqual(r.returncode, 2, (extra, r.stderr))
        self.assertEqual(tool(env, SATQ, 'run', '--lane', 'x', '--mem-gb', 0, '--cap', 5).returncode, 2)
        # refused, so nothing runs: a SATQ_PROTECT match, an app, system programs, agents (also run by an interpreter)
        refused = [['/bin/echo', MARKER], ['/Applications/Example.app/Contents/MacOS/Example', '--help'],
                   ['/usr/sbin/sysctl', '-a'], ['/usr/libexec/example'], ['claude', '-p', 'hi'],
                   ['/opt/example/bin/codex', 'exec', 'hi'], ['node', '/opt/example/bin/gemini'],
                   [PY, '/tmp/example/bin/aider']]
        for cmd in refused:
            r = tool(env, SATQ, *RUN, '--lane', 'x', '--mem-gb', 0, '--cap', 5, '--', *cmd)
            self.assertEqual(r.returncode, 2, (cmd, r.stderr))
            self.assertIn('refusing', r.stderr)
        self.assertEqual(len(tsv(d)), len(nices) * len(progs))      # only the spawn errors above were logged

    def test_job_runs_where_its_niceness_cannot_be_set(self):
        # as with nice(1): where setpriority is denied, as in a sandbox without system-sched (agents may run commands
        # in one), satq warns and the job runs at satq's own niceness; a command that cannot start is still a spawn
        # error. The sandbox also denies the setuid /bin/ps, so satq warns that it cannot list processes as well
        sandbox = ['/usr/bin/sandbox-exec', '-p', '(version 1)(allow default)(deny system-sched)']
        cur = os.getpriority(os.PRIO_PROCESS, 0)
        try:
            probe = subprocess.run(sandbox + [PY, '-I', '-c', 'import os; os.setpriority(os.PRIO_PROCESS, 0, 20)'],
                                   stdout=subprocess.PIPE, stderr=subprocess.PIPE, universal_newlines=True).stderr
        except OSError as e:
            probe = str(e)
        if cur >= 20 or 'PermissionError' not in probe:
            self.skipTest('needs a niceness below 20 and a sandbox that denies setpriority (niceness %d; %s)'
                          % (cur, one_line(probe)[-150:]))
        d, env = home('sandbox')
        prog = os.path.join(d, 'no-such-program')
        r = tool(env, SATQ, *RUN, '--lane', 't-sandbox', '--mem-gb', 0, '--cap', 30, '--grace', 0, '--nice', 20, '--',
                 PY, '-I', '-c', 'import os; print(os.getpriority(os.PRIO_PROCESS, 0))', wrap=sandbox)
        print('    setpriority denied, satq at niceness %d, --nice 20: rc %d, the job ran at niceness %s' % (
            cur, r.returncode, r.stdout.strip() or '-'), file=sys.stderr)
        self.assertEqual((r.returncode, tsv(d)[-1]['status'], r.stdout.strip()), (0, 'ok', str(cur)), r.stderr)
        self.assertIn("satq: warning: could not set the job's niceness to 20", r.stderr)
        r = tool(env, SATQ, *RUN, '--lane', 't-sandbox', '--mem-gb', 0, '--cap', 30, '--nice', 20, '--', prog,
                 wrap=sandbox)
        self.assertEqual((r.returncode, tsv(d)[-1]['status']), (127, 'spawn-error'), r.stderr)
        self.assertIn('satq: could not start %s' % prog, r.stderr)

    def test_admit_timeout_zero_takes_a_free_slot(self):
        d, env = home('zero')
        r = tool(env, SATQ, 'run', '--reserve-gb', 0, '--admit-timeout', 0, '--lane', 't-zero', '--mem-gb', 0,
                 '--cap', 5, '--', '/usr/bin/true')
        self.assertEqual(r.returncode, 0, r.stderr)

    def test_tsv_rows_and_log(self):
        d, env = home('tsv')
        for code in (0, 3):
            tool(env, SATQ, *RUN, '--lane', 't-tsv', '--mem-gb', 0.5, '--cap', 10, '--', '/bin/sh', '-c',
                 'exit %d' % code)
        lines = read(os.path.join(d, 'satq.tsv')).splitlines()
        self.assertEqual(lines[0].split('\t'), SATQ_COLS)
        rows = tsv(d)
        self.assertEqual([(r['status'], r['rc']) for r in rows], [('ok', '0'), ('fail', '3')])
        for r in rows:
            self.assertEqual(len(r), len(SATQ_COLS))
            self.assertRegex(r['start_utc'], r'^\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d\.\d{3}Z$')
            self.assertGreaterEqual(pt.utc_epoch(r['end_utc']), pt.utc_epoch(r['start_utc']))
            float(r['wall_s']), float(r['maxrss_mb']), float(r['cpu_s'])
            self.assertEqual(r['cmd'][:9], '/bin/sh -')
        log = tool(env, SATQ, 'log', '-n', 1)
        self.assertIn('fail', log.stdout)
        self.assertEqual(len(json.loads(tool(env, SATQ, 'log', '--json', '--lane', 't-tsv').stdout)), 2)


    def test_sat_solver_codes_and_ok_rc(self):
        d, env = home('satcodes')
        solver = os.path.join(d, 'cadical')
        with open(solver, 'w') as f:
            f.write('#!/bin/sh\nexit "$1"\n')
        os.chmod(solver, 0o755)
        for code in (10, 20, 0, 1):
            r = tool(env, SATQ, *RUN, '--lane', 't-sat', '--mem-gb', 0.5, '--cap', 10, '--', 'nice', '-n', '5',
                     solver, str(code))
            self.assertEqual(r.returncode, code, r.stderr)          # satq's exit code stays the job's
        tool(env, SATQ, *RUN, '--lane', 't-sat', '--mem-gb', 0.5, '--cap', 10, '--ok-rc', '0,3', '--',
             '/bin/sh', '-c', 'exit 3')
        tool(env, SATQ, *RUN, '--lane', 't-sat', '--mem-gb', 0.5, '--cap', 10, '--', '/bin/sh', '-c', 'exit 20')
        got = [(r['status'], r['rc']) for r in tsv(d)]
        self.assertEqual(got, [('sat', '10'), ('unsat', '20'), ('unknown', '0'), ('fail', '1'), ('ok', '3'),
                               ('fail', '20')])

class TestLanes(unittest.TestCase):
    def test_satq_registers_its_jobs(self):
        d, env = home('satq-reg')
        job = start(env, SATQ, *RUN, '--lane', 't-reg', '--mem-gb', 0, '--cap', 30, '--heartbeat',
                    os.path.join(d, 'hb'), '--', '/bin/sh', '-c', 'echo "$LANE_HEARTBEAT $SATQ_LANE" > %s; sleep 4'
                    % os.path.join(d, 'env.txt'))
        live = poll(lambda: json.loads(lanes(env, 'list', '--json', '--lane', 't-reg').stdout), 3)
        self.assertEqual(finish(job, 60)[0], 0)
        after = json.loads(lanes(env, 'list', '--json').stdout)
        ended = json.loads(lanes(env, 'list', '--all', '--json').stdout)
        self.assertEqual(len(live), 1)
        e = live[0]
        self.assertEqual((e['source'], e['leader'], e['state'], e['cap_s']), ('satq', True, 'running', 30.0))
        self.assertEqual(e['heartbeat'], os.path.join(d, 'hb'))
        self.assertEqual(read(os.path.join(d, 'env.txt')).split(), [os.path.join(d, 'hb'), 't-reg'])
        self.assertEqual(after, [])
        self.assertEqual([x['state'] for x in ended], ['ended'])
        self.assertIn('satq ok rc=0', ended[0]['end'])
        self.assertFalse(os.path.exists(os.path.join(d, 'lanes-seen', e['id'] + '.json')))   # dropped at the end

    def test_satq_killed_job_keeps_slot_until_reaped(self):
        d, env = home('orphan-satq')
        job = start(env, SATQ, *RUN, '--lane', 't-orphan', '--slots', 1, '--mem-gb', 0, '--cap', 600, '--grace', 2,
                    '--', '/bin/sleep', 300)
        e = poll(lambda: json.loads(lanes(env, 'list', '--json').stdout), 10)[0]
        self.addCleanup(lambda: alive(e['pid']) and os.kill(e['pid'], signal.SIGKILL))
        job.kill()                      # SIGKILL: satq cannot clean up
        job.wait()                      # (not communicate(): the orphaned job still holds satq's pipes)
        job.stdout.close()
        job.stderr.close()
        time.sleep(0.5)
        self.assertTrue(alive(e['pid']))
        st = json.loads(tool(env, SATQ, 'status', '--slots', 1, '--json').stdout)
        r = tool(env, SATQ, 'run', '--reserve-gb', 0, '--lane', 't-other', '--slots', 1, '--mem-gb', 0, '--cap', 5,
                 '--admit-timeout', 3, '--', '/usr/bin/true')
        stale = json.loads(lanes(env, 'reap', '--stale', '--json').stdout)
        k = lanes(env, 'reap', '--stale', '--kill', '--grace', 2)
        dead = wait_dead([e['pid']], 5)
        r2 = tool(env, SATQ, 'run', '--reserve-gb', 0, '--lane', 't-other', '--slots', 1, '--mem-gb', 0, '--cap', 5,
                  '--admit-timeout', 5, '--', '/usr/bin/true')
        print('    satq SIGKILLed: slot busy=%s satq_alive=%s; second job rc %d; stale reasons %s; reap rc %d: %s; '
              'after reap rc %d' % (st['slots'][0]['busy'], st['slots'][0]['satq_alive'], r.returncode,
                                    stale[0]['reasons'] if stale else None, k.returncode, k.stdout.strip()[-40:],
                                    r2.returncode), file=sys.stderr)
        self.assertTrue(st['slots'][0]['busy'])
        self.assertFalse(st['slots'][0]['satq_alive'])
        self.assertEqual(r.returncode, 75)         # the orphaned job still holds the only slot
        self.assertEqual(len(stale), 1)
        self.assertIn('parent died', stale[0]['reasons'][0])
        self.assertEqual(k.returncode, 0)
        self.assertEqual(dead, [])
        self.assertEqual(r2.returncode, 0)         # slot free again
        self.assertEqual(json.loads(lanes(env, 'list', '--json').stdout), [])

    def test_over_twice_cap_non_leader_tree(self):
        d, env = home('cap2x')
        p = subprocess.Popen(['/bin/sh', '-c', '/bin/sleep 300 & /bin/sleep 300 & wait'])   # in this test's group
        kids = poll(lambda: (lambda k: k if len(k) == 2 else None)(
            [q.pid for q in pt.snapshot().values() if q.ppid == p.pid]), 3, 0.1) or []
        a = lanes(env, 'add', '--lane', 't-cap2x', '--pid', p.pid, '--cap', 2)
        self.assertIn('not a process-group leader', a.stderr)
        first = json.loads(lanes(env, 'reap', '--stale', '--json').stdout)
        time.sleep(5)   # past 2 x 2 s with a second to spare: ps gives whole-second start times; ages are rounded
        stale = json.loads(lanes(env, 'reap', '--stale', '--json').stdout)
        k = lanes(env, 'reap', '--stale', '--kill', '--grace', 2)
        p.wait(timeout=10)
        print('    non-leader sh + %d sleeps, cap 2 s: stale after 5 s: %s; reap: %s' % (
            len(kids), stale[0]['reasons'] if stale else None, k.stdout.strip().splitlines()[-1]), file=sys.stderr)
        self.assertEqual(first, [])
        self.assertEqual(len(kids), 2)
        self.assertIn('over 2x cap', stale[0]['reasons'][0])
        self.assertEqual(stale[0]['procs'], 3)
        self.assertEqual(wait_dead([p.pid] + kids, 5), [])
        self.assertTrue(alive(os.getpid()))        # our own process group was not signalled
        self.assertEqual(json.loads(lanes(env, 'list', '--json').stdout), [])

    def test_escaped_child_still_killed_after_its_parent_dies(self):
        d, env = home('escapee')
        pidf = os.path.join(d, 'c.pid')
        code = ('import os, subprocess, sys, time\n'
                'c = subprocess.Popen([sys.executable, "-c", "import os, signal, time; os.setsid(); '
                'signal.signal(signal.SIGTERM, signal.SIG_IGN); time.sleep(300)"])\n'
                'open(sys.argv[1], "w").write(str(c.pid))\n'
                'time.sleep(300)\n')
        root = subprocess.Popen([PY, '-c', code, pidf])       # dies on SIGTERM; its child ignores it
        child = int(wait_file(pidf))
        time.sleep(0.3)
        lanes(env, 'add', '--lane', 't-escapee', '--pid', root.pid, '--cap', 1)
        time.sleep(2.5)
        k = lanes(env, 'reap', '--stale', '--kill', '--grace', 2)
        root.wait(timeout=10)
        print('    root killed by SIGTERM, escaped child ignores it: %s' % one_line(k.stderr)[-200:], file=sys.stderr)
        self.assertEqual(k.returncode, 0, k.stderr)
        self.assertEqual(wait_dead([child], 5), [])
        self.assertIn('SIGKILL', k.stderr)

    def test_heartbeat(self):
        d, env = home('hb')
        hb = os.path.join(d, 'hb')
        open(hb, 'w').close()
        old = time.time() - 7200
        os.utime(hb, (old, old))         # an old file left from an earlier run
        p = subprocess.Popen(['/bin/sleep', '300'], start_new_session=True)
        self.addCleanup(lambda: (p.kill(), p.wait()))
        lanes(env, 'add', '--lane', 't-hb', '--pid', p.pid, '--cap', 1000, '--heartbeat', hb)
        fresh = json.loads(lanes(env, 'reap', '--stale', '--json').stdout)
        time.sleep(2.5)
        stale = json.loads(lanes(env, 'reap', '--stale', '--heartbeat-min', 0.03, '--json').stdout)
        os.utime(hb, None)
        touched = json.loads(lanes(env, 'reap', '--stale', '--heartbeat-min', 0.03, '--json').stdout)
        time.sleep(2.5)
        k = lanes(env, 'reap', '--stale', '--heartbeat-min', 0.03, '--kill', '--grace', 2)
        p.wait(timeout=10)
        print('    heartbeat: old file at registration -> %s; 2.5 s without a touch -> %s' % (
            fresh, stale[0]['reasons'] if stale else None), file=sys.stderr)
        self.assertEqual(fresh, [])                  # counts from registration, not from the old mtime
        self.assertIn('heartbeat 0:00:0', stale[0]['reasons'][0])
        self.assertEqual(touched, [])
        self.assertEqual(k.returncode, 0)
        self.assertFalse(alive(p.pid))

    def test_parent_died(self):
        d, env = home('parent')
        par = subprocess.Popen([PY, '-c', 'import subprocess, sys, time; c = subprocess.Popen(["/bin/sleep", "300"]); '
                                'print(c.pid, flush=True); time.sleep(300)'], stdout=subprocess.PIPE,
                               universal_newlines=True)
        child = int(par.stdout.readline())
        par.stdout.close()
        self.addCleanup(lambda: alive(child) and os.kill(child, signal.SIGKILL))
        lanes(env, 'add', '--lane', 't-parent', '--pid', child, '--cap', 1000)
        before = json.loads(lanes(env, 'reap', '--stale', '--json').stdout)
        par.kill()
        par.wait()
        time.sleep(0.5)
        stale = json.loads(lanes(env, 'reap', '--stale', '--json').stdout)
        k = lanes(env, 'reap', '--stale', '--kill', '--grace', 2)
        print('    parent killed: %s' % (stale[0]['reasons'] if stale else None), file=sys.stderr)
        self.assertEqual(before, [])
        self.assertIn('parent died (ppid 1: %d)' % child, stale[0]['reasons'])
        self.assertEqual(k.returncode, 0)
        self.assertEqual(wait_dead([child], 5), [])

    def test_dead_leader_group_members_are_found(self):
        d, env = home('leader')
        go = os.path.join(d, 'go')
        lead = subprocess.Popen([PY, '-c', 'import os, subprocess, sys, time\n'
                                 'cs = [subprocess.Popen(["/bin/sleep", "300"]) for _ in range(2)]\n'
                                 'print(" ".join(str(c.pid) for c in cs), flush=True)\n'
                                 'while not os.path.exists(sys.argv[1]): time.sleep(0.1)\n', go],
                                stdout=subprocess.PIPE, universal_newlines=True, start_new_session=True)
        kids = [int(x) for x in lead.stdout.readline().split()]
        lead.stdout.close()
        self.addCleanup(lambda: [os.kill(k, signal.SIGKILL) for k in kids if alive(k)])
        lanes(env, 'add', '--lane', 't-leader', '--pid', lead.pid, '--cap', 1000)
        open(go, 'w').close()
        lead.wait(timeout=10)
        time.sleep(0.5)
        lst = json.loads(lanes(env, 'list', '--json').stdout)
        stale = json.loads(lanes(env, 'reap', '--stale', '--json').stdout)
        k = lanes(env, 'reap', '--stale', '--kill', '--grace', 2)
        print('    leader exited, its group lives on: list %s; reasons %s' % (
            [(x['state'], x['procs']) for x in lst], stale[0]['reasons'] if stale else None), file=sys.stderr)
        self.assertEqual([(x['state'], x['procs']) for x in lst], [('running', 2)])
        self.assertIn('parent died', stale[0]['reasons'][0])
        self.assertEqual(k.returncode, 0)
        self.assertEqual(wait_dead(kids, 5), [])

    def test_reused_group_number_is_not_adopted(self):
        # a new session leader starts two sleeps in its group and exits: a group that lives on without its leader
        d, env = home('reuse')
        x = subprocess.Popen([PY, '-c', 'import subprocess; cs = [subprocess.Popen(["/bin/sleep", "300"]) '
                              'for _ in range(2)]; print(" ".join(str(c.pid) for c in cs), flush=True)'],
                             stdout=subprocess.PIPE, universal_newlines=True, start_new_session=True)
        kids = [int(v) for v in x.stdout.readline().split()]
        x.stdout.close()
        x.wait()
        self.addCleanup(lambda: [os.kill(k, signal.SIGKILL) for k in kids if alive(k)])
        # an old entry for an earlier process that had the same pid (other start time), registered as a group leader
        pt.append_tsv(os.path.join(d, 'lanes.tsv'), pt.LANE_COLS, {
            'utc': '2026-11-01T00:00:00.000Z', 'event': 'add', 'id': '%d.1' % x.pid, 'lane': 't-old', 'pid': x.pid,
            'pgid': x.pid, 'leader': 1, 'lstart': 'Sun Nov 1 00:00:00 2026', 'cap_s': 1, 'heartbeat': '',
            'detached': 0, 'source': 'manual', 'supervisor': '', 'cmd': 'an older job', 'note': ''})
        lst = json.loads(lanes(env, 'list', '--all', '--json').stdout)
        stale = json.loads(lanes(env, 'reap', '--stale', '--json').stdout)
        k = lanes(env, 'reap', '--stale', '--kill', '--grace', 1)
        print('    old entry, group number now used by others: %s; stale %s' % (
            [(e['state'], e['procs']) for e in lst], stale), file=sys.stderr)
        self.assertEqual([(e['state'], e['procs']) for e in lst], [('exited', 0)])
        self.assertEqual(stale, [])
        self.assertEqual(k.returncode, 0)
        self.assertEqual([k_ for k_ in kids if alive(k_)], kids)     # untouched

    def test_protected_process_reported_and_entry_kept(self):
        d, env = home('keep')
        launch = write(d, 'launch.sh', "'%s' -c 'import time; time.sleep(120)' %s &\n/bin/sleep 300 &\n"
                                       "wait\n" % (PY, MARKER))   # sh's own command line (/bin/sh launch.sh) stays plain
        sh = subprocess.Popen(['/bin/sh', launch])
        dummy = poll(lambda: [q.pid for q in pt.snapshot().values() if q.ppid == sh.pid and MARKER in q.command], 5,
                     0.1)[0]
        self.addCleanup(lambda: alive(dummy) and os.kill(dummy, signal.SIGKILL))
        lanes(env, 'add', '--lane', 't-keep', '--pid', sh.pid, '--cap', 1)
        time.sleep(2.5)
        k = lanes(env, 'reap', '--stale', '--kill', '--grace', 1)
        sh.wait(timeout=10)
        lst = json.loads(lanes(env, 'list', '--json').stdout)
        print('    protected child: reap rc %d (%s); still listed: %s' % (
            k.returncode, one_line(k.stdout)[-90:], [(e['state'], e['procs']) for e in lst]), file=sys.stderr)
        self.assertEqual(k.returncode, 1)
        self.assertIn('protected, not signalled: %d' % dummy, k.stdout)
        self.assertTrue(alive(dummy))
        self.assertEqual([(e['state'], e['procs']) for e in lst], [('running', 1)])   # stays registered
        os.kill(dummy, signal.SIGKILL)

    def test_protected_child_that_appears_during_cleanup_keeps_the_entry(self):
        d, env = home('late-child')
        pidf = os.path.join(d, 'dummy.pid')
        code = ('import os, signal, subprocess, sys, time\n'      # (its own command line must not hold MARKER)
                'def on_term(*a):\n'
                '    c = subprocess.Popen([sys.executable, "-c", "import os, time; os.setsid(); time.sleep(120)", '
                '%r + %r], stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, '
                'stderr=subprocess.DEVNULL)\n'
                '    open(sys.argv[1], "w").write(str(c.pid))\n'
                '    time.sleep(1.5)\n'
                '    sys.exit(0)\n'
                'signal.signal(signal.SIGTERM, on_term)\n'
                'time.sleep(300)\n') % (MARKER[:10], MARKER[10:])
        self.assertNotIn(MARKER, code)
        root = subprocess.Popen([PY, '-c', code, pidf])
        self.addCleanup(lambda: (root.kill(), root.wait()))
        time.sleep(0.5)
        self.assertEqual(lanes(env, 'add', '--lane', 't-late', '--pid', root.pid, '--cap', 1).returncode, 0)
        time.sleep(2.5)
        k = lanes(env, 'reap', '--stale', '--kill', '--grace', 4)
        root.wait(timeout=10)
        dummy = int(read(pidf))
        self.addCleanup(lambda: alive(dummy) and os.kill(dummy, signal.SIGKILL))
        lst = json.loads(lanes(env, 'list', '--json').stdout)
        print('    protected child started during the grace period: reap rc %d; still registered: %s' % (
            k.returncode, [(e['state'], e['procs']) for e in lst]), file=sys.stderr)
        self.assertEqual(k.returncode, 1)
        self.assertTrue(alive(dummy))
        self.assertEqual([(e['state'], e['procs']) for e in lst], [('running', 1)])

    def test_refusals_and_idempotence(self):
        d, env = home('refuse')
        self.assertEqual(lanes(env, 'add', '--lane', 'x', '--pid', 1, '--cap', 10).returncode, 1)
        dead = subprocess.Popen(['/usr/bin/true'])
        dead.wait()
        self.assertEqual(lanes(env, 'add', '--lane', 'x', '--pid', dead.pid, '--cap', 10).returncode, 1)
        # this test process is lanereg's parent: an ancestor's tree holds the caller's other work
        r = lanes(env, 'add', '--lane', 'x', '--pid', os.getpid(), '--cap', 10)
        self.assertEqual(r.returncode, 1)
        self.assertIn('ancestor', r.stderr)
        # a protected process (here: its command line matches SATQ_PROTECT) is never registered
        pub = subprocess.Popen(DUMMY_PROTECTED, start_new_session=True)
        time.sleep(0.3)
        r = lanes(env, 'add', '--lane', 'x', '--pid', pub.pid, '--cap', 10)
        pub.kill()
        pub.wait()
        self.assertEqual(r.returncode, 1)
        self.assertIn('refusing', r.stderr)
        # ppid 1 needs --detached; detached jobs are not orphans by themselves
        sh = subprocess.run(['/bin/sh', '-c', '/bin/sleep 300 >/dev/null 2>&1 & echo $!'], stdout=subprocess.PIPE,
                            universal_newlines=True)
        orphan = int(sh.stdout)
        self.addCleanup(lambda: alive(orphan) and os.kill(orphan, signal.SIGKILL))
        time.sleep(0.3)
        r1 = lanes(env, 'add', '--lane', 'x', '--pid', orphan, '--cap', 1000)
        r2 = lanes(env, 'add', '--lane', 'x', '--pid', orphan, '--cap', 1000, '--detached')
        r3 = lanes(env, 'add', '--lane', 'x', '--pid', orphan, '--cap', 1000, '--detached')
        stale = json.loads(lanes(env, 'reap', '--stale', '--json').stdout)
        self.assertEqual(r1.returncode, 1)
        self.assertIn('--detached', r1.stderr)
        self.assertEqual((r2.returncode, r3.returncode), (0, 0))
        self.assertEqual(r2.stdout, r3.stdout)
        self.assertIn('already registered', r3.stderr)
        self.assertEqual(stale, [])
        self.assertEqual(lanes(env, 'end', '--pid', orphan).returncode, 0)
        self.assertEqual(json.loads(lanes(env, 'list', '--json').stdout), [])
        r4 = lanes(env, 'add', '--lane', 'x', '--pid', orphan, '--cap', 1000, '--detached')    # reopened after end
        self.assertEqual((r4.returncode, r4.stdout), (0, r2.stdout))
        self.assertEqual([e['state'] for e in json.loads(lanes(env, 'list', '--json').stdout)], ['running'])
        self.assertEqual(lanes(env, 'end', '--id', r4.stdout.strip()).returncode, 0)
        os.kill(orphan, signal.SIGKILL)
        for args in (['reap'], ['add', '--lane', 'bad lane', '--pid', orphan, '--cap', 1],
                     ['add', '--lane', 'x', '--pid', orphan, '--cap', 'nan'], ['reap', '--stale', '--grace', 'inf'],
                     ['list', '--heartbeat-min', 'nan']):
            self.assertEqual(tool(env, LANEREG, *args).returncode, 2, args)

    def test_seen_updates_merge_and_prune(self):
        d, env = home('seen')
        self.addCleanup(setattr, pt, 'SEEN', pt.SEEN)
        pt.SEEN = os.path.join(d, 'lanes-seen')          # never the real lanes-seen/
        a, b = subprocess.Popen(['/bin/sleep', '30']), subprocess.Popen(['/bin/sleep', '30'])
        self.addCleanup(lambda: [(p.kill(), p.wait()) for p in (a, b)])
        time.sleep(0.2)
        procs = pt.snapshot()
        la, lb = procs[a.pid].lstart, procs[b.pid].lstart
        pt.seen_update('x', {a.pid: la}, procs, time.time())          # one writer records a
        pt.seen_update('x', {b.pid: lb}, procs, time.time())          # another records b: a is kept
        self.assertEqual(pt.seen_load('x'), {a.pid: la, b.pid: lb})
        pt.seen_update('x', {99999999: 'Sun Nov 1 00:00:00 2026'}, None, time.time())   # procs None: no pruning
        self.assertIn(99999999, pt.seen_load('x'))
        pt.seen_update('x', {}, procs, time.time())       # the long-gone identity is dropped, the live ones stay
        self.assertEqual(pt.seen_load('x'), {a.pid: la, b.pid: lb})
        pt.seen_drop('x')
        self.assertEqual(os.listdir(pt.SEEN), [])

    def test_kill_tree_never_signals_protected(self):
        dummy = subprocess.Popen(DUMMY_PROTECTED)
        self.addCleanup(lambda: (dummy.kill(), dummy.wait()))
        time.sleep(0.3)
        ls = pt.snapshot([dummy.pid])[dummy.pid].lstart
        survivors, refused, verified = pt.kill_tree(lambda procs: ({dummy.pid: ls}, set()), 1)
        self.assertEqual((survivors, refused, verified), ({}, {dummy.pid: ls}, True))
        self.assertIsNone(dummy.poll())

    def test_protected_set(self):
        procs = pt.snapshot()
        prot = pt.protected(procs)
        self.assertTrue({0, 1, os.getpid(), os.getppid()} <= prot)
        agents = [p.pid for p in procs.values() if os.path.basename(p.command.split(None, 1)[0] if p.command else '')
                  in pt.AGENT_NAMES]
        others = [p.pid for p in procs.values() if p.uid != os.getuid()]
        self.assertTrue(set(agents) <= prot)          # any agent running on this machine now
        self.assertTrue(set(others) <= prot)

    def test_protection_rules(self):
        def prot(command):
            return pt.is_protected_proc(pt.Proc(100, 1, 100, os.getuid(), 0, 'S', '', command))
        home = os.path.expanduser('~')
        yes = ['/sbin/launchd', '/usr/sbin/sshd -D', 'sshd: someone@ttys001', '/usr/libexec/logd',
               '/System/Library/CoreServices/Finder.app/Contents/MacOS/Finder', '/opt/x/bin/mosh-server new',
               '/Applications/Example.app/Contents/MacOS/Example', home + '/Applications/Example.app/Contents/MacOS/E',
               'claude', '/opt/x/bin/claude --resume', 'codex exec x', 'node /opt/homebrew/bin/gemini -p hi',
               '/usr/bin/python3 /tmp/x/bin/aider', '/opt/x/Python.app/Contents/MacOS/Python /tmp/y/bin/claude',
               'cursor-agent', 'opencode run', '/bin/sleep 9 ' + MARKER]
        no = ['/usr/local/bin/cadical -q case.cnf', 'kissat case.cnf', '/usr/bin/python3 -I solve.py claude',
              '/bin/sh -c "codex exec x"', 'node server.js', '/opt/x/bin/claude-helper', '/bin/sleep 300',
              '/Applications/Xcode.app/Contents/Developer/Toolchains/XcodeDefault.xctoolchain/usr/bin/clang -O2 a.c',
              '/usr/bin/grep claude notes.txt', '/bin/echo codex', '']
        self.assertEqual([c for c in yes if not prot(c)], [])
        self.assertEqual([c for c in no if prot(c)], [])


class TestSetup(unittest.TestCase):
    def test_version(self):
        for path, name in ((SATQ, 'satq'), (LANEREG, 'lanereg')):
            r = tool(dict(os.environ), path, '--version')
            self.assertEqual((r.returncode, r.stdout.strip()), (0, '%s %s' % (name, pt.__version__)))

    def test_bad_settings_are_usage_errors(self):
        d, env = home('settings')
        cases = [(SATQ, dict(env, SATQ_PROTECT='(unclosed'), ['status']),
                 (LANEREG, dict(env, SATQ_PROTECT='(unclosed'), ['list']),
                 (SATQ, dict(env, SATQ_SLOTS='six'), ['status']),
                 (SATQ, dict(env, SATQ_RESERVE_GB='lots'), ['run', '--admit-timeout', 1, '--lane', 'x', '--mem-gb', 0,
                                                            '--cap', 5, '--', '/usr/bin/true']),
                 (SATQ, dict(env, SATQ_SLOTS='0'), ['run', '--admit-timeout', 1, '--lane', 'x', '--mem-gb', 0,
                                                    '--cap', 5, '--', '/usr/bin/true'])]
        for aging in ('soon', '-1', 'nan', 'inf'):
            cases.append((SATQ, dict(env, SATQ_AGING_S=aging), ['run', '--admit-timeout', 1, '--lane', 'x',
                                                                '--mem-gb', 0, '--cap', 5, '--', '/usr/bin/true']))
        for path, e, args in cases:
            r = tool(e, path, *args)
            self.assertEqual(r.returncode, 2, (args, r.stderr))
        self.assertEqual(tsv(d), [])

    def test_default_slots_and_state_folder(self):
        d, env = home('defaults')
        st = json.loads(tool(dict(env, SATQ_SLOTS='3'), SATQ, 'status', '--json').stdout)
        self.assertEqual(len(st['slots']), 3)
        n = len(json.loads(tool(env, SATQ, 'status', '--json').stdout)['slots'])
        print('    default slots on this machine: %d' % n, file=sys.stderr)
        self.assertGreaterEqual(n, 1)
        # without SATQ_HOME and SATQ_LOCKS: $XDG_STATE_HOME/satq, created private, with the locks inside it
        xdg = os.path.join(d, 'xdg')
        e = dict(env, XDG_STATE_HOME=xdg)
        e.pop('SATQ_HOME')
        e.pop('SATQ_LOCKS')
        r = tool(e, SATQ, 'run', '--reserve-gb', 0, '--admit-timeout', 30, '--lane', 't-xdg', '--mem-gb', 0,
                 '--cap', 5, '--', '/usr/bin/true')
        self.assertEqual(r.returncode, 0, r.stderr)
        state = os.path.join(xdg, 'satq')
        self.assertEqual(os.stat(state).st_mode & 0o777, 0o700)
        self.assertTrue(os.path.isfile(os.path.join(state, 'satq.tsv')))
        self.assertTrue(os.path.exists(os.path.join(state, 'locks', 'satq-slot0')))
        self.assertEqual([r['lane'] for r in tsv(state)], ['t-xdg'])


if __name__ == '__main__':
    print('test homes under %s' % OUT, file=sys.stderr)
    unittest.main()
