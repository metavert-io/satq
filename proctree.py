"""proctree: code shared by satq and lanereg (macOS): process snapshots, process trees, stopping a tree
(SIGTERM, grace, SIGKILL) without touching the wrong processes, flock'd TSV files and the lane registry.

Identity. A process is its pid plus its start time (ps lstart, to the second). macOS hands out pids in sequence, so a
pid comes back only after the whole pid space (about 100,000) has been used; on a machine busy with short-lived
processes that has taken as little as half an hour. Every signal is checked against a ps snapshot taken just before
it, so a wrong process could only be hit if its pid were reused in that moment. That is best effort, not a kernel
guarantee. The one firm guarantee is satq's own job group: satq leaves the job's leader unreaped until it has
finished stopping the tree, so the group id stays pinned meanwhile.
Protected processes (protected()) are never signalled, with one exception: if ps itself fails, satq signals its own
pinned job group without a listing, which can only reach processes the job started.
A process group whose leader is gone is never adopted by its number alone (the number may have been reused): its
members are followed only if their identities were recorded while the entry could still be verified (the entry's
"seen" file, written by satq's samples and by lanereg add/list/reap).

Configuration (environment variables):
  SATQ_HOME     state folder: satq.tsv, lanes.tsv, lanes-seen/ and run/ (default $XDG_STATE_HOME/satq if
                XDG_STATE_HOME is an absolute path, else ~/.local/state/satq; created with mode 700)
  SATQ_LOCKS    folder for the slot and admission lock files (default $SATQ_HOME/locks). Every satq that uses the
                same lock folder shares the same slots.
  SATQ_PROTECT  a regular expression: processes whose command line it matches (re.search) are protected too
  SATQ_PS       the ps program (default /bin/ps; the tests point it at a failing or a slow one)
"""
import errno
import fcntl
import json
import os
import re
import signal
import subprocess
import sys
import time

__version__ = '1.0.0'


def _state_home():
    """The state folder: SATQ_HOME, else $XDG_STATE_HOME/satq if that is an absolute path, else ~/.local/state/satq."""
    home = os.environ.get('SATQ_HOME')
    if not home:
        xdg = os.environ.get('XDG_STATE_HOME', '')
        base = xdg if os.path.isabs(xdg) else os.path.join(os.path.expanduser('~'), '.local', 'state')
        home = os.path.join(base, 'satq')
    return os.path.abspath(os.path.expanduser(home))


HOME = _state_home()
LOCKS = os.path.abspath(os.path.expanduser(os.environ.get('SATQ_LOCKS') or os.path.join(HOME, 'locks')))
PS = os.environ.get('SATQ_PS') or '/bin/ps'
LANES = os.path.join(HOME, 'lanes.tsv')
SEEN = os.path.join(HOME, 'lanes-seen')
LANE_COLS = ['utc', 'event', 'id', 'lane', 'pid', 'pgid', 'leader', 'lstart', 'cap_s', 'heartbeat', 'detached',
             'source', 'supervisor', 'cmd', 'note']
LANE_RE = re.compile(r'^[A-Za-z0-9][A-Za-z0-9._:@/+-]{0,79}$')

# Never signalled, whatever a registry says, and never run by satq: the init process, remote access, the login
# session and the desktop (matched by the basename of the program a process runs) ...
PROTECTED_NAMES = {'launchd', 'sshd', 'sshd-session', 'mosh-server', 'tailscaled', 'Tailscale', 'login',
                   'loginwindow', 'WindowServer', 'Finder', 'Dock'}
# ... AI coding agents' command-line programs, matched by basename both as the program itself and as the script an
# interpreter runs (node /opt/homebrew/bin/gemini, as a #! line starts it) ...
AGENT_NAMES = {'claude', 'codex', 'gemini', 'cursor-agent', 'aider', 'opencode'}
INTERPRETER_RE = re.compile(r'^(?:node|nodejs|bun|deno|python[0-9.]*|Python|pypy[0-9.]*|ruby|perl|sh|bash|zsh|dash)$')
# ... sshd's per-connection processes ("sshd: user@ttys001"), apps in /Applications or ~/Applications (Xcode's
# toolchains excepted: a job may well run its compiler), and system programs.
PROTECTED_RE = re.compile(r'^sshd|^(?:%s)?/Applications/(?!Xcode[^/]*\.app/)' % re.escape(os.path.expanduser('~')))
PROTECTED_PREFIXES = ('/System/', '/usr/libexec/', '/usr/sbin/', '/sbin/', '/Library/Apple/')


def _user_protect():
    pat = os.environ.get('SATQ_PROTECT', '')
    if not pat:
        return None, ''
    try:
        return re.compile(pat), ''
    except re.error as e:
        return None, 'SATQ_PROTECT is not a valid regular expression (%s): %r' % (e, pat)


USER_PROTECT_RE, _PROTECT_ERROR = _user_protect()


def setup_error(prog):
    """Why prog cannot run here ('' if it can): another system than macOS, or an invalid SATQ_PROTECT."""
    if sys.platform != 'darwin':
        return ('%s runs on macOS only: it relies on kqueue, vm_stat and the BSD ps, and its list of protected '
                'processes is written for macOS (this system is %s)' % (prog, sys.platform))
    return _PROTECT_ERROR


def ensure_home():
    """Create the state folder (mode 700: its files hold command lines) and the lock folder if they are missing."""
    for d in (HOME, LOCKS):
        if not os.path.isdir(d):
            os.makedirs(d, mode=0o700, exist_ok=True)


def utc(t=None):
    """A time (default: now) as UTC with milliseconds, e.g. 2026-12-09T00:08:01.520Z."""
    t = time.time() if t is None else t
    return time.strftime('%Y-%m-%dT%H:%M:%S', time.gmtime(t)) + '.%03dZ' % int(t % 1 * 1000)


def utc_epoch(s):
    """Inverse of utc() (also accepts whole seconds)."""
    import calendar
    s = s.rstrip('Z')
    frac = 0.0
    if '.' in s:
        s, f = s.split('.', 1)
        frac = float('0.' + f) if f.isdigit() else 0.0
    return calendar.timegm(time.strptime(s, '%Y-%m-%dT%H:%M:%S')) + frac


def dur(s):
    """Seconds as H:MM:SS ('-' for None)."""
    if s is None:
        return '-'
    s = int(max(0, s))
    return '%d:%02d:%02d' % (s // 3600, s // 60 % 60, s % 60)


def clean(v):
    """A value as text without tabs or line breaks, for a TSV cell."""
    return str(v).replace('\t', ' ').replace('\n', ' ').replace('\r', ' ')


class Proc(object):
    """One process in a snapshot: pid, ppid, pgid, uid, rss_kb, stat (ps state letters), lstart (start time as ps
    prints it, to the second) and command (the full command line)."""
    __slots__ = ('pid', 'ppid', 'pgid', 'uid', 'rss_kb', 'stat', 'lstart', 'command')

    def __init__(self, pid, ppid, pgid, uid, rss_kb, stat, lstart, command):
        self.pid, self.ppid, self.pgid, self.uid = pid, ppid, pgid, uid
        self.rss_kb, self.stat, self.lstart, self.command = rss_kb, stat, lstart, command

    @property
    def zombie(self):
        return 'Z' in self.stat


class SnapshotError(RuntimeError):
    """ps failed, so nothing about the processes can be checked."""


def snapshot(pids=None, timeout=30):
    """{pid: Proc} for every process (or only `pids`), from one ps call. Raises SnapshotError if ps fails (a full
    listing that comes back empty is a failure too, never "no processes")."""
    args = [PS, '-o', 'pid=,ppid=,pgid=,uid=,rss=,stat=,lstart=,command=']
    if pids:
        args += ['-p', ','.join(str(int(p)) for p in pids)]
    else:
        args.insert(1, '-A')
    env = dict(os.environ, LC_ALL='C', LANG='C')
    try:
        r = subprocess.run(args, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, universal_newlines=True,
                           errors='replace', env=env, timeout=timeout)
    except (OSError, subprocess.SubprocessError) as e:
        raise SnapshotError('%s: %s' % (PS, e))
    procs = {}
    for line in r.stdout.splitlines():
        t = line.split(None, 11)
        if len(t) < 11:
            continue
        try:
            pid, ppid, pgid, uid, rss = (int(x) for x in t[:5])
        except ValueError:
            continue
        procs[pid] = Proc(pid, ppid, pgid, uid, rss, t[5], ' '.join(t[6:11]), t[11] if len(t) > 11 else '')
    if not pids and (r.returncode != 0 or not procs):
        raise SnapshotError('%s -A exited %d with %d processes listed' % (PS, r.returncode, len(procs)))
    if pids and r.returncode not in (0, 1):       # 1: some of the pids do not exist
        raise SnapshotError('%s -p exited %d' % (PS, r.returncode))
    return procs


def lstart_epoch(s):
    """A start time as ps prints it (local time) in seconds since the epoch, or None."""
    try:
        return time.mktime(time.strptime(s, '%a %b %d %H:%M:%S %Y'))
    except (ValueError, TypeError, OverflowError):
        return None


def same(procs, pid, lstart):
    """The process `pid` is still the one that started at `lstart`, and has not exited."""
    p = procs.get(pid)
    return p is not None and p.lstart == lstart and not p.zombie


def children_map(procs):
    """{parent pid: [child pids]} for a snapshot."""
    kids = {}
    for p in procs.values():
        if p.pid != p.ppid:
            kids.setdefault(p.ppid, []).append(p.pid)
    return kids


def descendants(procs, roots, kids=None):
    """Pids below `roots` in the parent tree (roots themselves not included; pid 0/1 never used as a root)."""
    kids = children_map(procs) if kids is None else kids
    out, stack = set(), [r for r in roots if r > 1]
    while stack:
        for k in kids.get(stack.pop(), ()):
            if k > 1 and k not in out:
                out.add(k)
                stack.append(k)
    return out


def ancestors(procs, pid):
    """pid, its parent, its parent's parent and so on, up to launchd (or the first pid missing from procs)."""
    out, x = set(), pid
    while x in procs and x > 1 and x not in out:
        out.add(x)
        x = procs[x].ppid
    out.add(x)
    return out


def is_protected_proc(p):
    """A process that is never signalled, whoever started it: see PROTECTED_NAMES, AGENT_NAMES, PROTECTED_RE,
    PROTECTED_PREFIXES and SATQ_PROTECT."""
    words = p.command.split(None, 2) if p.command else []
    exe = words[0] if words else ''
    base = os.path.basename(exe)
    if base in PROTECTED_NAMES or base in AGENT_NAMES or exe.startswith(PROTECTED_PREFIXES):
        return True
    if len(words) > 1 and INTERPRETER_RE.match(base) and os.path.basename(words[1]) in AGENT_NAMES:
        return True             # an agent run by an interpreter: node /opt/homebrew/bin/gemini
    return bool(PROTECTED_RE.search(p.command) or (USER_PROTECT_RE is not None and USER_PROTECT_RE.search(p.command)))


def protected(procs, include_ancestors=True):
    """Pids that are never signalled: 0 and 1, this process and (by default) its ancestors, other users' processes,
    and agent, remote-access, desktop and system processes and anything SATQ_PROTECT matches (is_protected_proc)."""
    prot = {0, 1, os.getpid()}
    if include_ancestors:
        prot |= ancestors(procs, os.getpid())
    uid = os.getuid()
    for p in procs.values():
        if p.uid != uid or is_protected_proc(p):
            prot.add(p.pid)
    return prot


def signal_all(procs, targets, pgids, sig, prot):
    """Send `sig` to each process group in `pgids` (only if it has a live member and no protected member, and is not
    our own group) and to each {pid: lstart} in `targets` that is still that process in `procs`. Returns the pids
    signalled. The check is against the snapshot: best effort (see the module docstring)."""
    mine = os.getpgrp()
    done = set()
    for g in pgids:
        members = [p for p in procs.values() if p.pgid == g and not p.zombie]
        if g <= 1 or g == mine or not members or any(p.pid in prot for p in members):
            continue
        try:
            os.killpg(g, sig)
            done |= {p.pid for p in members}
        except OSError:
            pass
    for pid, ls in targets.items():
        if pid in done or pid in prot or not same(procs, pid, ls):
            continue
        try:
            os.kill(pid, sig)
            done.add(pid)
        except OSError:
            pass
    return done


def kill_tree(collect, grace, say=None, poll=0.5, pinned=(), hurry=None, hurry_grace=10.0):
    """Stop a set of processes: SIGTERM (and SIGCONT), wait up to `grace` seconds, SIGKILL whatever is left.

    collect(procs) -> ({pid: lstart}, {pgid}) names the targets in a fresh snapshot. It is called at every poll, and
    every process ever named stays a target while it is the same process; the descendants of all of them are
    targets too, so processes that leave the group, lose their parent or are started during the grace period are
    still stopped. `pinned`: process groups whose id cannot have been reused (satq's job group: its leader is not
    reaped yet); only when ps fails are they signalled without a snapshot (and so without the protection check).
    `hurry()`: once it returns true, at most `hurry_grace` more seconds of grace. Each ps call is limited to the time
    left in the current phase (at most 10 s), so a hanging ps cannot stretch the grace period much.
    Protected processes (protected()) are never signalled when ps works.
    Returns (survivors, refused, verified): {pid: lstart} still alive after SIGKILL; {pid: lstart} alive but
    protected, so never signalled; verified is False when the last ps failed and nothing could be checked."""
    tracked = {}
    mine = os.getpgrp()
    phase_end = [time.monotonic() + max(0.0, grace)]

    def blind(sig):
        for g in pinned:
            if g > 1 and g != mine:
                try:
                    os.killpg(g, sig)
                except OSError:
                    pass

    def look():
        try:
            procs = snapshot(timeout=min(10.0, max(1.0, phase_end[0] - time.monotonic())))
        except SnapshotError as e:
            if say:
                say('cannot list processes (%s)' % e)
            return None
        t, g = collect(procs)
        for q, l in tracked.items():
            if same(procs, q, l):
                t.setdefault(q, l)
        for d in descendants(procs, list(t)):
            t.setdefault(d, procs[d].lstart)
        live = {q: l for q, l in t.items() if same(procs, q, l)}
        tracked.update(live)
        prot = protected(procs)
        return (procs, {q: l for q, l in live.items() if q not in prot}, {q: l for q, l in live.items() if q in prot},
                set(g) | set(pinned), prot)

    def say_refused(refused):
        if say and refused:
            say('not signalled (protected): %s' % ' '.join(map(str, sorted(refused))))

    seen = look()
    termed = set()
    if seen is None:
        verified = False
        procs, killable, refused, pgids, prot = None, {}, {}, set(pinned), set()
        if not pinned:
            return {}, {}, False
        blind(signal.SIGTERM)
        blind(signal.SIGCONT)
    else:
        verified = True
        procs, killable, refused, pgids, prot = seen
        if not killable:
            say_refused(refused)
            return {}, refused, True
        if say:
            say('SIGTERM to %d process(es): %s' % (len(killable), ' '.join(map(str, sorted(killable)))))
        termed = signal_all(procs, killable, pgids, signal.SIGTERM, prot)
        signal_all(procs, killable, pgids, signal.SIGCONT, prot)    # a stopped process acts on SIGTERM once resumed
    end = time.monotonic() + max(0.0, grace)
    hurried = False
    while time.monotonic() < end:
        if hurry is not None and not hurried and hurry():
            hurried = True
            end = min(end, time.monotonic() + hurry_grace)
        phase_end[0] = end
        time.sleep(min(poll, max(0.0, end - time.monotonic())))
        seen = look()
        if seen is None:
            verified = False
            continue
        verified = True
        procs, killable, refused, pgids, prot = seen
        if not killable:
            break
        fresh = {q: l for q, l in killable.items() if q not in termed}
        if fresh:
            termed |= signal_all(procs, fresh, set(), signal.SIGTERM, prot)
            signal_all(procs, fresh, set(), signal.SIGCONT, prot)
    if killable or not verified:
        if say:
            say('SIGKILL to %s still alive after the grace period' % (
                '%d process(es): %s' % (len(killable), ' '.join(map(str, sorted(killable)))) if verified
                else 'whatever is'))
        if verified:
            signal_all(procs, killable, pgids, signal.SIGKILL, prot)
        else:
            blind(signal.SIGKILL)
        end = time.monotonic() + 5
        phase_end[0] = end
        while time.monotonic() < end:
            time.sleep(0.2)
            seen = look()
            if seen is None:
                verified = False
                blind(signal.SIGKILL)
                continue
            verified = True
            procs, killable, refused, pgids, prot = seen
            if not killable:
                break
            signal_all(procs, killable, pgids, signal.SIGKILL, prot)
    say_refused(refused)
    return (killable if verified else {}), refused, verified


# ---- files -------------------------------------------------------------------------------------------------------

def flock_wait(f, mode, timeout):
    """flock with a time limit: True once locked, False after `timeout` seconds."""
    end = time.monotonic() + timeout
    while True:
        try:
            fcntl.flock(f, mode | fcntl.LOCK_NB)
            return True
        except OSError as e:
            if e.errno not in (errno.EAGAIN, errno.EWOULDBLOCK):
                raise
        if time.monotonic() >= end:
            return False
        time.sleep(0.05)


def append_tsv(path, cols, row, timeout=10.0):
    """Append one row (a dict) under an exclusive flock on the file (waiting at most `timeout` seconds, then
    TimeoutError); writes the header first if the file is new."""
    d = os.path.dirname(path)
    if d:
        os.makedirs(d, exist_ok=True)
    line = '\t'.join(clean(row.get(c, '')) for c in cols) + '\n'
    with open(path, 'a') as f:
        if not flock_wait(f, fcntl.LOCK_EX, timeout):
            raise TimeoutError('%s is locked by another writer' % path)
        if os.fstat(f.fileno()).st_size == 0:
            f.write('\t'.join(cols) + '\n')
        f.write(line)
        f.flush()


def read_tsv(path, cols, timeout=10.0):
    """Rows of a TSV written by append_tsv, as dicts (missing file: []). Reads without the lock if a writer holds
    it for longer than `timeout` (a partly written last line is then skipped)."""
    try:
        f = open(path)
    except OSError as e:
        if e.errno == errno.ENOENT:
            return []
        raise
    with f:
        flock_wait(f, fcntl.LOCK_SH, timeout)
        text = f.read()
    rows = []
    lines = text.split('\n')
    for i, line in enumerate(lines[:-1]):          # the last piece is '' (or a line still being written)
        v = line.split('\t')
        if i == 0 and v and v[0] == cols[0]:
            continue
        if len(v) < 2:
            continue
        v += [''] * (len(cols) - len(v))
        rows.append(dict(zip(cols, v)))
    return rows


def write_json_atomic(path, obj):
    """Write obj as JSON to a temporary file next to path, then rename it into place."""
    tmp = '%s.tmp%d' % (path, os.getpid())
    with open(tmp, 'w') as f:
        json.dump(obj, f)
    os.replace(tmp, path)


# ---- the lane registry -------------------------------------------------------------------------------------------

def entry_id(pid, lstart):
    """A registry entry's id: the pid and the process's start time in whole seconds, e.g. 19610.1796780292."""
    e = lstart_epoch(lstart)
    return '%d.%d' % (pid, int(e if e is not None else time.time()))


def seen_path(eid):
    """The file of process identities recorded for an entry: lanes-seen/<id>.json."""
    return os.path.join(SEEN, eid + '.json')


def seen_load(eid):
    """{pid: lstart} recorded for an entry (empty if none)."""
    try:
        with open(seen_path(eid)) as f:
            return {int(k): v for k, v in json.load(f).items()}
    except (OSError, ValueError, AttributeError):
        return {}


def seen_save(eid, procs_seen):
    """Replace an entry's recorded identities ({pid: lstart}); best effort."""
    try:
        os.makedirs(SEEN, exist_ok=True)
        write_json_atomic(seen_path(eid), {str(k): v for k, v in procs_seen.items()})
    except OSError:
        pass


def seen_update(eid, found, procs, snap_time, timeout=2.0):
    """Merge `found` ({pid: lstart}, all checked against `procs`) into the entry's seen file, under a per-entry lock
    so concurrent writers (satq's samples, lanereg) never drop each other's identities. Identities that are not in
    `procs` but started more than 5 s before the snapshot have exited and are dropped (procs None: nothing is
    dropped). Best effort: skipped if the lock cannot be had within `timeout` seconds."""
    try:
        os.makedirs(SEEN, exist_ok=True)
        with open(seen_path(eid)[:-5] + '.lock', 'a') as lk:
            if not flock_wait(lk, fcntl.LOCK_EX, timeout):
                return
            old = seen_load(eid)
            merged = dict(old)
            merged.update(found)
            for q, l in list(merged.items()):
                if procs is not None and q not in found and not same(procs, q, l):
                    st = lstart_epoch(l)
                    if st is not None and st < snap_time - 5:
                        del merged[q]
            if merged != old:
                write_json_atomic(seen_path(eid), {str(k): v for k, v in merged.items()})
    except OSError:
        pass


def seen_drop(eid):
    """Remove an entry's recorded identities and their lock file."""
    for p in (seen_path(eid), seen_path(eid)[:-5] + '.lock'):
        try:
            os.unlink(p)
        except OSError:
            pass


def registry_add(lane, pid, cap_s, heartbeat='', detached=False, source='manual', supervisor='', note='',
                 procs=None, allow_exited=False, timeout=10.0):
    """Register a running process under a lane, with the processes of its tree as its first "seen" set.
    allow_exited: also register a process that has exited but is not reaped yet (satq, for a job that ended at once
    but may have left processes behind). Returns the entry dict (also appended to lanes.tsv)."""
    procs = snapshot() if procs is None else procs
    p = procs.get(pid)
    if p is None or (p.zombie and not allow_exited):
        raise ValueError('pid %d is not running' % pid)
    row = {'utc': utc(), 'event': 'add', 'id': entry_id(pid, p.lstart), 'lane': lane, 'pid': pid, 'pgid': p.pgid,
           'leader': int(p.pgid == pid), 'lstart': p.lstart, 'cap_s': cap_s, 'heartbeat': heartbeat or '',
           'detached': int(bool(detached)), 'source': source, 'supervisor': supervisor, 'cmd': p.command[:400],
           'note': note}
    e = dict(row, leader=bool(row['leader']))
    tree, _ = entry_tree(procs, e, {})
    seen_save(row['id'], tree)
    append_tsv(LANES, LANE_COLS, row, timeout=timeout)
    return row


def registry_end(eid, note=''):
    """Mark an entry as ended (an 'end' row in lanes.tsv) and drop its recorded identities."""
    append_tsv(LANES, LANE_COLS, {'utc': utc(), 'event': 'end', 'id': eid, 'note': note})
    seen_drop(eid)


def registry_entries(include_ended=False):
    """Registered entries in order, each a dict with the 'add' row's fields plus 'ended' (the end row or None)."""
    adds, order, ends = {}, [], {}
    for r in read_tsv(LANES, LANE_COLS):
        if r['event'] == 'add':                 # a later add of the same process reopens it
            if r['id'] not in adds:
                order.append(r['id'])
            adds[r['id']] = r
            ends.pop(r['id'], None)
        elif r['event'] == 'end':
            ends[r['id']] = r
    out = []
    for i in order:
        e = dict(adds[i])
        e['ended'] = ends.get(i)
        try:
            e['pid'], e['pgid'], e['leader'] = int(e['pid']), int(e['pgid']), e['leader'] == '1'
            e['cap_s'] = float(e['cap_s'] or 0)
        except ValueError:
            continue
        e['detached'] = e['detached'] == '1'
        if include_ended or not e['ended']:
            out.append(e)
    return out


def entry_tree(procs, e, seen):
    """Live processes of a registered entry in this snapshot: ({pid: lstart}, {pgid that may be signalled}).

    The entry's processes are: the registered process, if it is still the same process (pid and start time); if it
    was registered as a process-group leader, the members of its group, but only while that leader still exists
    (running, or exited and not yet reaped), because only then can the group id not have been reused; every
    process in `seen` (the entry's recorded identities) that is still the same process; and all descendants of
    these. A group whose leader is gone is never adopted by its number."""
    pid, ls = e['pid'], e['lstart']
    p = procs.get(pid)
    roots, pgids = {}, set()
    if p is not None and p.lstart == ls:
        if not p.zombie:
            roots[pid] = ls
        if e['leader']:
            members = {q.pid: q.lstart for q in procs.values() if q.pgid == pid and not q.zombie}
            roots.update(members)
            if members:
                pgids.add(pid)
    for q, l in seen.items():
        if same(procs, q, l):
            roots[q] = l
    targets = dict(roots)
    for d in descendants(procs, list(roots)):
        if not procs[d].zombie:
            targets[d] = procs[d].lstart
    return targets, pgids


def observe(procs, e, snap_time):
    """entry_tree() with the entry's seen file, and record what was found in it (merged with what is there now;
    identities that started well before this snapshot but are not in it are dropped: they have exited)."""
    t, g = entry_tree(procs, e, seen_load(e['id']))
    seen_update(e['id'], t, procs, snap_time)
    return t, g


def entry_status(procs, e, now, hb_min, tree):
    """State and stale reasons of an entry, given its tree from observe():
    dict(state, reasons, procs, rss_mb, age_s, hb_age_s, ppid, orphans)."""
    targets = tree
    st = {'state': 'running' if targets else 'exited', 'reasons': [], 'procs': len(targets),
          'rss_mb': round(sum(procs[p].rss_kb for p in targets) / 1024.0, 1), 'age_s': None, 'hb_age_s': None,
          'ppid': procs[e['pid']].ppid if e['pid'] in targets else None, 'orphans': []}
    t0 = lstart_epoch(e['lstart'])
    added = utc_epoch(e['utc'])
    st['age_s'] = None if t0 is None else round(now - t0)
    if e['heartbeat']:
        try:
            mtime = os.stat(e['heartbeat']).st_mtime
        except OSError:
            mtime = added
        st['hb_age_s'] = round(now - max(mtime, added))     # an old file does not count before registration
    if not targets:
        return st
    if e['cap_s'] > 0 and st['age_s'] is not None and st['age_s'] > 2 * e['cap_s']:
        st['reasons'].append('over 2x cap (%s > 2 x %s)' % (dur(st['age_s']), dur(e['cap_s'])))
    if st['hb_age_s'] is not None and st['hb_age_s'] > hb_min * 60:
        st['reasons'].append('heartbeat %s old (> %g min)' % (dur(st['hb_age_s']), hb_min))
    st['orphans'] = sorted(q for q in targets if procs[q].ppid == 1 and not (q == e['pid'] and e['detached']))
    if st['orphans']:
        st['reasons'].append('parent died (ppid 1: %s)' % ' '.join(map(str, st['orphans'])))
    return st
