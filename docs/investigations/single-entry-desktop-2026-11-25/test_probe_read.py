import copy
from pathlib import Path
import sys
from unittest.mock import patch
from uuid import uuid4

import probe


root = Path(__file__).resolve().parent
sys.path.insert(0, str(Path(sys.argv[1]).resolve(strict=True)))
from task_governance_tool.review_wait_runtime.review_wait_host import PublicMcpHost

thread = str(uuid4())
turn = str(uuid4())
call = "exec-" + str(uuid4())
host_history = {
    "schemaVersion": 1,
    "thread": {"id": thread, "hostId": "local", "kind": "codex", "status": {"type": "active"}},
    "page": {"order": "newest_first", "limit": 1, "hasMore": False, "nextCursor": None},
    "turns": [{"id": turn, "status": "inProgress", "error": None, "startedAt": None,
               "completedAt": None, "durationMs": None, "items": [{
                   "id": call, "type": "commandExecution", "status": "completed",
                   "exitCode": 0, "cwd": str(root),
               }]}],
}


def host_factory(cls, *, metadata, codex_home, confirmed_timezone, timezone_source,
                 timeout_seconds, server_path):
    return cls(metadata=metadata, codex_home=codex_home, confirmed_timezone=confirmed_timezone,
               timezone_source=timezone_source, timeout_seconds=timeout_seconds,
               command=["fixture"], cwd=None, timezone_reader=None)


older_turn = copy.deepcopy(host_history)
older_turn["turns"][0]["id"] = str(uuid4())
idle = copy.deepcopy(host_history)
idle["thread"]["status"]["type"] = "idle"
duplicate = copy.deepcopy(host_history)
duplicate["turns"][0]["items"] *= 2
other_repo = copy.deepcopy(host_history)
other_repo["turns"][0]["items"][0]["cwd"] = str(root.parent)
failed = copy.deepcopy(host_history)
failed["turns"][0]["items"][0]["exitCode"] = 1

for history, expected in (
    (host_history, "public_hook_shell_joined"),
    (older_turn, "public_parent_or_turn_mismatch"),
    (idle, "public_parent_or_turn_mismatch"),
    (duplicate, "public_shell_call_unconfirmed"),
    (other_repo, "public_workspace_mismatch"),
    (failed, "public_shell_call_unconfirmed"),
):
    with (patch.object(PublicMcpHost, "from_environment", classmethod(host_factory)),
          patch.object(PublicMcpHost, "_json_call", return_value=history) as read):
        observed = probe.observe_shell({"threadId": thread}, root, turn, call)
        assert observed == expected, (observed, expected)
        assert read.call_args.args == ("read_thread", {
            "threadId": thread, "hostId": "local", "turnLimit": 1,
            "includeOutputs": False, "maxOutputCharsPerItem": 1,
        })

print("Active parent and exact shell read: six cases passed.")
