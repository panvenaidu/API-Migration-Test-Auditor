"""Find the file that an import means. Knows only the paths of the project's files."""

from collections.abc import Iterable
from dataclasses import dataclass
from pathlib import PurePosixPath


@dataclass(frozen=True)
class Ref:
    """Names inside a module: "from tests import helpers" and "helpers.pull()" give
    Ref(0, "tests", ("helpers", "pull"))."""

    level: int
    """How many dots stand before the module: 1 is the folder of the file itself."""
    module: str
    names: tuple[str, ...] = ()


class Modules:
    """Finds the file that an import means. It knows only the files of the project."""

    def __init__(self, paths: Iterable[str]) -> None:
        self.paths = set(paths)
        self.folders = {
            str(folder) for path in self.paths for folder in PurePosixPath(path).parents
        }

    def file(self, place: str) -> str | None:
        """The file of a module such as tests/helpers, or None for a folder without __init__.py."""
        return next(
            (path for path in (f"{place}/__init__.py", f"{place}.py") if path in self.paths), None
        )

    def exists(self, place: str) -> bool:
        return self.file(place) is not None or place in self.folders

    def places(self, path: str, ref: Ref) -> list[str]:
        """Where the module of an import in this file can be.

        Python looks in the folders of its search path, and we do not know them. pytest adds the
        nearest folder without __init__.py, so the folders around the file come first. If none of
        them has the module, each place in the project that ends with its name counts.
        """
        above = [str(folder) for folder in PurePosixPath(path).parents]
        module = ref.module.replace(".", "/")
        if ref.level:
            start = above[ref.level - 1 : ref.level]
            places = [str(PurePosixPath(folder, module)) for folder in start]
            return [place for place in places if self.exists(place)]
        package = [folder for folder in above if f"{folder}/__init__.py" in self.paths]
        for known in (self.file, self.folders.__contains__):
            for folder in sorted(above, key=package.__contains__):
                if known(place := str(PurePosixPath(folder, module))):
                    return [place]
            modules = {path.removesuffix(".py").removesuffix("/__init__") for path in self.paths}
            anywhere = modules if known == self.file else self.folders
            if found := sorted(place for place in anywhere if f"/{place}".endswith(f"/{module}")):
                return found
        return []
