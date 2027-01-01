"""For tests that handle text which must never reach a test log, such as the files of a package.

pytest explains a failed `assert` with the values in it. It also shows arguments and, if asked,
every local variable, and an unexpected error may quote its input. So these tests use `check`, and
`@quiet` lets only the message of a failed check through. Of any other error it gives just the type
and the line.
"""

import functools
import traceback

import pytest


class Problem(Exception):
    """A failed check. Its message names files and kinds, and never holds what is in a file."""


def check(passed, message):
    if not passed:
        raise Problem(message)


def quiet(function):
    """For a test or a fixture. A value that a fixture returns must hide its own content."""

    @functools.wraps(function)
    def only_the_message(*args, **kwargs):
        try:
            return function(*args, **kwargs)
        except Problem as problem:
            message = str(problem)
        except Exception as error:  # noqa: BLE001 - any error can quote its input
            own = function.__code__.co_filename
            lines = [
                f.lineno for f in traceback.extract_tb(error.__traceback__) if f.filename == own
            ]
            message = f"{type(error).__name__} at line {lines[-1]}. The details are left out"
        # Outside the `except`, so pytest does not know the first error and cannot show it.
        pytest.fail(message, pytrace=False)

    return only_the_message
