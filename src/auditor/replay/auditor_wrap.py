"""Runs inside the container. Stands between a test's fake answer and the test.

Both replay arms use it, so the wrapping itself cannot explain a difference.
"""

import os
import sys

MODE = os.environ["AUDITOR_MODE"]
FIELD = os.environ["AUDITOR_FIELD"]
VERSION = os.environ["AUDITOR_VERSION"]
ROUTE = os.environ["AUDITOR_ROUTE"]


def answer(value):
    """Return a copy of the fake answer, without the removed field in the change arm."""
    changed = dict(value)
    if FIELD in changed:
        # Tests may redirect sys.stdout. The real one still reaches the log.
        print(f"\n{MODE} {VERSION} {ROUTE} {FIELD}", file=sys.__stdout__, flush=True)
        if MODE == "omit":
            del changed[FIELD]
    return changed
