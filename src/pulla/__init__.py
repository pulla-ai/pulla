"""Pulla — pull-based work orders living outside any Agent harness."""

from pathlib import Path


def _version():
    # Editable installs can retain old dist-info after switching branches.
    package = Path(__file__).resolve().parent
    project = package.parents[1] / "pyproject.toml"
    if package.parent.name == "src" and project.is_file():
        import tomllib

        with project.open("rb") as f:
            return tomllib.load(f)["project"]["version"]

    from importlib import metadata

    try:
        return metadata.version("pulla")
    except metadata.PackageNotFoundError:
        return "0+unknown"


__version__ = _version()
