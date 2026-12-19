"""Exact Setup response fragments shared by CLI, recovery and relocation tests."""

_OFFER = [
    "usage_collection", "verification_runner", "effort_advisory", "viewer_reload",
    "review_wait", "review_answer_collection", "review_answer_correction",
]


def unattempted_setup_effects():
    """Core failure prevents every secondary stage, including work folders."""
    return {
        "usage": {
            "status": "not_attempted", "schema_to": 11,
            "planned_writes": [], "completed_writes": [], "error": None,
        },
        "usage_hooks": {
            "status": "not_attempted", "planned_writes": [], "completed_writes": [],
            "trust": "unknown", "next_action": None, "error": None,
        },
        "optional_features": {
            "features": {
                name: {
                    "requested": None, "selection": "undecided", "selection_source": "none",
                    "effective": "unknown", "status": "not_attempted", "error": None,
                }
                for name in [*_OFFER, "automatic_finalization"]
            },
            "offer": [], "viewer_default_interval_seconds": 30,
        },
        "task_folders": {
            "status": "not_attempted", "root": "task-work", "root_status": "not_checked",
            "tasks": [], "error": None,
        },
    }


def empty_project_preview(*, root_status, hook_writes):
    """Default choices, no configured connection and no Tasks."""
    expected = unattempted_setup_effects()
    expected["usage"]["status"] = "pending_core_setup"
    expected["usage_hooks"]["status"] = "not_requested"
    expected["task_folders"].update(status="preview", root_status=root_status)
    options = expected["optional_features"]
    options["offer"] = list(_OFFER)
    for row in options["features"].values():
        row.update(status="observed", effective="off")
    options["features"]["automatic_finalization"].update(selection="on", selection_source="default")
    options["verification_entry_setup"] = {
        "status": "connection_required", "connection": "missing", "trust": "unknown",
        "planned_writes": hook_writes, "completed_writes": [], "error": None,
    }
    return expected
