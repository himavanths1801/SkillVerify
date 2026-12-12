"""Prints, one per line, every top-level module that the installed distributions provide (direct packages and their
dependencies alike). Run INSIDE the image; the output is docker/python-import-names.txt (see docker/README.md).

Left out: names that start with an underscore and are not a documented import name (build-time or interpreter helpers such
as _distutils_hack); and the names a project almost always has of its own (see PROJECT_NAMES): importing one of those in
repo code means the project's own module, which the sandbox does not have."""
import sys
from importlib.metadata import packages_distributions

KEEP_PRIVATE = {"_pytest"}   # the real import name of pytest's internals, listed in api/runnable.py PYTHON_PACKAGES
PROJECT_NAMES = {"test", "tests", "testing", "util", "utils", "main", "app", "config", "models", "solution", "src", "lib",
                 "common", "core", "helpers", "settings", "setup", "docs", "examples", "scripts", "benchmarks"}

names = set()
for name in packages_distributions():
    if name.startswith("_") and name not in KEEP_PRIVATE:
        continue
    if name in PROJECT_NAMES or not name.isidentifier() or name in sys.stdlib_module_names:
        continue   # stdlib names are allowed anyway
    names.add(name)
print("\n".join(sorted(names)))
