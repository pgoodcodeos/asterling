"""Shared release output, archive, and version checks."""

import ast
import os
import re
import tarfile
from collections.abc import Iterable, Iterator
from contextlib import contextmanager
from pathlib import Path, PurePosixPath


def release_version(root: Path, tag: str | None = None) -> str:
    import tomllib

    metadata = tomllib.loads((root / "pyproject.toml").read_text(encoding="utf-8"))
    version = metadata["project"]["version"]
    module = ast.parse((root / "core/asterling_finance/__init__.py").read_text(encoding="utf-8"))
    for node in module.body:
        if isinstance(node, ast.Assign) and any(
            isinstance(target, ast.Name) and target.id == "__version__" for target in node.targets
        ):
            app_version = ast.literal_eval(node.value)
            break
    else:
        raise ValueError("The application module does not define __version__.")

    if version != app_version:
        raise ValueError(f"Package version {version} does not match app version {app_version}.")

    if not re.fullmatch(r"[0-9]+\.[0-9]+\.[0-9]+", version):
        raise ValueError("Releases require a stable MAJOR.MINOR.PATCH version.")

    if tag is not None and tag != f"v{version}":
        raise ValueError(f"Release tag {tag} does not match version {version}.")

    return version


@contextmanager
def reserve_output(output: Path, destinations: Iterable[Path]) -> Iterator[None]:
    """Reserve an output directory and refuse to replace any existing artifact."""
    output.mkdir(parents=True, exist_ok=True)
    if os.name == "nt":
        # Windows cannot flock a directory. Delete the exclusive lock file on close, including after a crash.
        try:
            descriptor = os.open(output / ".build.lock", os.O_CREAT | os.O_EXCL | os.O_RDWR | os.O_TEMPORARY)
        except FileExistsError as exc:
            raise ValueError(f"Another build is using this output directory: {output}") from exc
    else:
        import fcntl

        descriptor = os.open(output, os.O_RDONLY)

    try:
        if os.name != "nt":
            try:
                fcntl.flock(descriptor, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError as exc:
                raise ValueError(f"Another build is using this output directory: {output}") from exc

        for destination in destinations:
            if os.path.lexists(destination):
                raise FileExistsError(f"Build output already exists: {destination}")

        yield
    finally:
        os.close(descriptor)


def extract_source(archive: Path, destination: Path) -> Path:
    """Extract our source distribution without links, devices, or escaping paths."""
    with tarfile.open(archive, "r:gz") as source:
        members = source.getmembers()
        for member in members:
            path = PurePosixPath(member.name)
            if path.is_absolute() or ".." in path.parts or not (member.isfile() or member.isdir()):
                raise ValueError(f"Unsafe source archive member: {member.name}")

        source.extractall(destination, members=members, filter="data")

    roots = list(destination.iterdir())
    if len(roots) != 1 or not roots[0].is_dir():
        raise ValueError("The source archive must contain exactly one project directory.")

    return roots[0]
