"""Find the data files that come with the tool: the rules, the change notes and pinned packages.

They live at the top of the repository, where people read and review them. An installed copy has no
repository around it, so the build puts copies into the package (see pyproject.toml).
"""

from pathlib import Path

PACKAGED = Path(__file__).parent / "shipped"
REPOSITORY = Path(__file__).resolve().parents[2]
INSTALLED = PACKAGED.is_dir()
"""True for an installed copy, False inside a clone of the repository."""


def shipped(path: str) -> Path:
    """The place of one data file or folder, named as in the repository."""
    return (PACKAGED if INSTALLED else REPOSITORY) / path


def own_rules(folder: Path) -> bool:
    """Whether a folder is, or lies in, an installed copy's own rules, however its path is written."""
    return INSTALLED and folder.resolve().is_relative_to(RULES.resolve())


RULES = shipped("rules/github")
NOTES = shipped("evaluation/retrieval/notes.json")
REQUIREMENTS = shipped("cases/requirements.txt")
