"""Start the native snapshot capture with the integrated helper's one-shot precondition."""

from pathlib import Path
from contextlib import nullcontext
import re
import runpy
import sys


if __name__ == "__main__":
    sys.dont_write_bytecode = True
    scripts = Path(__file__).resolve().parent
    digest, *arguments = sys.argv[1:] if len(sys.argv) > 1 else [""]
    widths = {("review", "target", "set"): 128, ("verification", "receipt", "add"): 64}
    recovery = arguments[:2] == ["review", "prepare"] and digest == "-"
    if not recovery and (len(digest) != widths.get(tuple(arguments[:3])) or re.fullmatch(r"[0-9a-f]+", digest) is None):
        raise SystemExit(2)
    sys.path.insert(0, str(scripts))
    from task_governance_tool.review_finalization_capture import capture_packet_proof, expected_capture

    entry = scripts / "taskgov.py"
    sys.argv = [str(entry), *arguments]
    with capture_packet_proof() as source, (nullcontext() if recovery else expected_capture(digest)):
        try:
            runpy.run_path(str(entry), run_name="__main__")
        finally:
            if source.proof is not None:
                # This private trailer is outside the public JSON envelope and its byte limit.
                sys.stdout.flush()
                sys.stdout.buffer.write(b"\x1e" + source.proof.encode("ascii"))
