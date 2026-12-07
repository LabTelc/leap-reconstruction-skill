"""Locates the RekoSoft repository and puts it on sys.path (shared by the skill's scripts).

The repository is found from REKOSOFT_ROOT, the current directory, or the skill's own location
(<repo>/.claude/skills/leap-reconstruction/scripts).
"""
import os
import sys


def _is_repo(path):
    return os.path.isfile(os.path.join(path, "reconstruction_cli.py")) and \
        os.path.isfile(os.path.join(path, "tasks", "reconstruction_config.py"))


def find_repo():
    candidates = [os.environ.get("REKOSOFT_ROOT"), os.getcwd()]
    here = os.path.dirname(os.path.abspath(__file__))
    candidates += [os.path.normpath(os.path.join(here, *[".."] * n)) for n in range(1, 6)]
    for path in candidates:
        if path and _is_repo(path):
            return os.path.abspath(path)
    sys.exit("RekoSoft repository not found (https://github.com/LabTelc/RecoSoft, branch new_gui): run from its root "
             "folder or set REKOSOFT_ROOT to it")


REPO = find_repo()
if REPO not in sys.path:
    sys.path.insert(0, REPO)
