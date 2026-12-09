#!/bin/sh
# lanereg: register a job that was started without satq, watch it become stale, and stop it. Runs against a
# throwaway state folder, so it never touches your own registry. About 10 seconds; it only runs /bin/sleep.
#
#   sh examples/stale_jobs.sh
set -u
here=$(cd "$(dirname "$0")/.." && pwd)
lanereg="$here/lanereg"
SATQ_HOME=$(mktemp -d "${TMPDIR:-/tmp}/satq-example.XXXXXX") || exit 1
export SATQ_HOME
trap 'rm -rf "$SATQ_HOME"' EXIT

/bin/sleep 300 &
job=$!
echo "== A job (pid $job) started outside satq, registered right away with a 2-second cap"
id=$("$lanereg" add --lane example --pid "$job" --cap 2 2>/dev/null) || exit 1
echo "registered as entry $id"
"$lanereg" list

echo
echo "== 5 seconds later it is past twice its cap: stale. reap --stale only lists"
sleep 5
"$lanereg" reap --stale

echo
echo "== Stopping it: SIGTERM, then SIGKILL for whatever is left after the grace period"
"$lanereg" reap --stale --lane example --kill --grace 5
wait "$job"                           # the shell reports how its job ended ("Terminated: 15" = SIGTERM)
echo
echo "== The entry is ended: none of its processes is left"
"$lanereg" list --all
