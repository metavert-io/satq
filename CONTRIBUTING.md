# Contributing to satq

Issues and pull requests are welcome: bug reports, fixes, protected processes for setups not covered yet, and
clearer documentation.

## Before you start

- satq runs on macOS only, needs Python 3.9 or later and uses the standard library only. Please keep it that way:
  no new dependencies, no build step, nothing that needs a newer Python than 3.9.
- For a change in behaviour, please open an issue first. The guarantees and limits in the README are what users
  rely on, so a change to them needs matching changes in the documentation and the tests.

## Running the tests and the examples

From the repository folder:

```bash
python3 -I tests/test_satq_lanereg.py -v     # about 3 minutes; toy jobs only, no solver needed
python3 -I tests/test_solve_until.py -v      # a stand-in solver; with PySAT installed, 17 real solvers as well
sh examples/quickstart.sh                    # the examples use throwaway state folders
sh examples/stale_jobs.sh
python3 examples/php_cnf.py 6 > /dev/null
```

Please run the satq and lanereg tests with macOS's own Python too (the oldest version satq supports):
`/usr/bin/python3 -I tests/test_satq_lanereg.py -v`. For the PySAT tests, install PySAT in a virtual environment as
in the README's [Install](README.md#install) section.

The tests never touch your own slots, logs or registry: each test uses its own temporary state and lock folders.
One test needs 12 GB of free memory and skips itself when there is less. CI
([.github/workflows/test.yml](.github/workflows/test.yml)) runs the same on GitHub's macOS runners with macOS's
Python, with Python 3.12 and PySAT, and with the latest Python 3.

## Style

- Follow the code around your change: plain functions with short docstrings that say what they do, lines of about
  120 characters at most, `%` formatting, and nothing a Python 3.9 would not run.
- Messages for users are plain sentences on stderr, prefixed `satq:` or `lanereg:`.
- Never signal a process without checking it against a fresh process listing and the protected list
  (`proctree.protected`), and add a test for any new way of finding or stopping a process. Tests use toy jobs
  (sleeps, short loops, small Python process trees), never real solvers, and only their own temporary folders.
- Update the README, the files in `docs/` and [CHANGELOG.md](CHANGELOG.md) with the change.

## Licence

Everything in this repository, code and documentation alike, is under the MIT License ([LICENSE](LICENSE)). By
contributing, you agree that your contributions are licensed under it too.
