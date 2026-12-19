"""Target-owned entry for the repository's explicit unittest selections."""
from pathlib import Path
import sys
import unittest

if __name__ == "__main__":
    root = Path(__file__).resolve().parents[1]
    # Use only this fixed target's test tree and source package, independently
    # of discovery order or a package installed in the caller's environment.
    sys.path[:0] = [str(root), str(root / "task-governance-tool/scripts")]
    from tools.test_lanes import isolated_cli_caller

    # Match the repository CI fixture setup even in Runner's clean environment.
    # Tests of missing or mismatched identity retain their explicit overrides.
    with isolated_cli_caller():
        unittest.main(module=None)
