"""Was the field really taken out? The report and the explanation both ask here."""

from auditor.records import Run

BLAMES_REMOVAL = ("does something different when the field is gone", "The app behaved differently")
"""How saved findings, new and old, say that the app reacted to the missing field."""
CORRECTION = (
    " Correction: the field was not found in every run, so these numbers do not show that the app "
    "reacted to the missing field."
)


def in_every_run(runs: list[Run], arm: str) -> bool:
    """Whether the field was really found in each run of a step."""
    own = [run for run in runs if run.arm == arm]
    return bool(own) and all(run.match_count for run in own)


def not_removed(runs: list[Run]) -> str | None:
    """What to say when step 3 did not take the field out every time, or None when it did."""
    if in_every_run(runs, "change"):
        return None
    counts = [run.match_count for run in runs if run.arm == "change"]
    if not counts:
        return "The step that takes the field out never ran."
    if None in counts:
        return "Not every run finished, so nobody knows if the field was always taken out."
    if not any(counts):
        return "The field was never found in that step, so nothing was taken out."
    return f"The field was taken out in only {sum(map(bool, counts))} of {len(counts)} runs."


def corrected(limits: list[str], runs: list[Run]) -> list[str]:
    """The saved limits, with a correction behind one that blames a removal nobody saw.

    An older version of the tool wrote such limits. The saved record itself stays as it is.
    """
    if in_every_run(runs, "control") and in_every_run(runs, "change"):
        return limits
    return [
        limit + CORRECTION if any(text in limit for text in BLAMES_REMOVAL) else limit
        for limit in limits
    ]
