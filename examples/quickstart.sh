#!/bin/sh
# The README's quick start, run against a throwaway state folder, so it never touches your own slots or logs.
# About 15 seconds; it only runs /bin/sleep.
#
#   sh examples/quickstart.sh
set -u
here=$(cd "$(dirname "$0")/.." && pwd)
satq="$here/satq"
SATQ_HOME=$(mktemp -d "${TMPDIR:-/tmp}/satq-example.XXXXXX") || exit 1
export SATQ_HOME
unset SATQ_LOCKS
trap 'rm -rf "$SATQ_HOME"' EXIT

echo "== 1. A hard cap: the job is stopped after 3 seconds, and satq exits 124"
"$satq" run --lane demo --mem-gb 0.1 --cap 3 -- /bin/sleep 60
echo "exit $?"

echo
echo "== 2. Five 3-second jobs sharing 2 slots"
for i in 1 2 3 4 5; do
  "$satq" run --lane demo --slots 2 --mem-gb 0.1 --cap 60 -- /bin/sleep 3 2>/dev/null &
done
sleep 2
"$satq" status --slots 2
wait

echo
echo "== 3. What happened (the rc column is the job's own exit code; status says why)"
"$satq" log -n 6
