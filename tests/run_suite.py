"""Run from the repository root. Fail on background exceptions or leaked threads."""
import argparse
from pathlib import Path
import sys
import threading
import unittest


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('--no-skips', action='store_true', help='Require all integration dependencies')
    args = parser.parse_args()
    sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
    initial = set(threading.enumerate())
    errors = []
    original = threading.excepthook

    def capture(error):
        errors.append(error.thread.name)
        original(error)

    threading.excepthook = capture
    try:
        suite = unittest.defaultTestLoader.discover(str(Path(__file__).parent))
        result = unittest.TextTestRunner().run(suite)
        active = set(threading.enumerate()) - initial
        for thread in active:
            thread.join(timeout=0.25)
        leaked = sorted(t.name for t in active if t.is_alive())
    finally:
        threading.excepthook = original
    if leaked or errors:
        print('Uncaught thread exceptions:', errors, 'Threads still running:', leaked, file=sys.stderr)
    if result.skipped:
        for case, reason in result.skipped:
            print(f'Skipped {case}: {reason}', file=sys.stderr)
    return int(not result.wasSuccessful() or bool(errors or leaked or (args.no_skips and result.skipped)))


if __name__ == '__main__':
    raise SystemExit(main())
