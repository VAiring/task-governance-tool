"""Publish an approved physical package core using the project transition lock."""

from __future__ import annotations

import argparse
import json
from pathlib import Path
import sys

sys.dont_write_bytecode = True
_SCRIPTS = Path(__file__).absolute().parent
_bootstrap = _SCRIPTS / "source_imports.py"
_source_namespace: dict = {}
exec(compile(_bootstrap.read_bytes(), str(_bootstrap), "exec"), _source_namespace)
_source_namespace["install"](_SCRIPTS)

from task_governance_tool import __version__
from task_governance_tool.package_deployment import PublicationError, publish
from task_governance_tool.state_transition import StateTransitionError


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--repo", type=Path, required=True)
    args = parser.parse_args()
    try:
        status = publish(_SCRIPTS.parent, repo=args.repo)
    except PublicationError as exc:
        print(json.dumps({"ok": False, "code": exc.code}))
        return 1
    except StateTransitionError as exc:
        print(json.dumps({"ok": False, "code": exc.code}))
        return 1
    print(json.dumps({"ok": True, "status": status, "package_version": __version__}))
    return 0


if __name__ == "__main__":
    sys.exit(main())
