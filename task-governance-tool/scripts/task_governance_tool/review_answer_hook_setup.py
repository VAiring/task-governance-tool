"""Explicit Setup-only structured-answer hook definition, no hook execution."""

from copy import deepcopy
import json
import re
import tomllib

from .state_paths import inspect_physical_directory, path_lexically_exists
from .usage_hook_setup import _read, _publish, _unique_object, _reject_constant, MAX_CONFIG_BYTES


MARKER = "taskgov: collect structured review answer"
SERVER = "taskgov_review_wait"
TOOL = "review_answer_collect"


def _allowlist_end(text, start):
    """Locate one parsed string-array value, retaining all surrounding TOML."""
    index, depth, quote, triple, comment = start, 0, None, False, False
    while index < len(text):
        char = text[index]
        if comment:
            comment = char != "\n"
        elif quote is not None:
            delimiter = quote * (3 if triple else 1)
            if text.startswith(delimiter, index):
                index += len(delimiter) - 1
                quote = None
            elif quote == '"' and char == "\\":
                index += 1
        elif char == "#":
            comment = True
        elif char in ("'", '"'):
            quote = char
            triple = text.startswith(char * 3, index)
            if triple:
                index += 2
        elif char == "[":
            depth += 1
        elif char == "]":
            depth -= 1
            if depth == 0:
                return index + 1
        index += 1
    raise ValueError


def prepare_tool_allowlist(raw, *, tool=TOOL, expand=True):
    """Admit the one existing server/tool; never create launch configuration.

    The parsed before/after comparison is the write boundary. Unsupported TOML
    spelling is unavailable rather than reserializing unrelated configuration.
    """
    if raw is None:
        return None, "missing"
    text = raw.decode("utf-8-sig")
    document = tomllib.loads(text)
    servers = document.get("mcp_servers", {})
    if type(servers) is not dict:
        raise ValueError
    server = servers.get(SERVER)
    if server is None:
        return None, "missing"
    if type(server) is not dict or type(server.get("enabled", True)) is not bool:
        raise ValueError
    # Do not manufacture or repair a process, destination or authorization.
    if not any(type(server.get(key)) is str and server[key] for key in ("command", "url")):
        return None, "missing"
    disabled = server.get("disabled_tools", [])
    if type(disabled) is not list or any(type(item) is not str for item in disabled):
        raise ValueError
    if tool in disabled:
        if not expand:
            return None, "tool_not_allowed"
        raise ValueError
    connection = "configured" if server.get("enabled", True) else "disabled"
    if "enabled_tools" not in server:
        return None, connection
    enabled = server["enabled_tools"]
    if (type(enabled) is not list or any(type(item) is not str for item in enabled)
            or len(set(enabled)) != len(enabled)):
        raise ValueError
    if tool in enabled:
        return None, connection
    if not expand:
        return None, "tool_not_allowed"
    tables = list(re.finditer(r"(?m)^[ \t]*\[mcp_servers\.taskgov_review_wait\][ \t]*(?:#[^\r\n]*)?\r?$", text))
    if len(tables) != 1:
        raise ValueError
    table = tables[0]
    next_table = re.search(r"(?m)^[ \t]*\[", text[table.end():])
    end = table.end() + next_table.start() if next_table else len(text)
    entries = list(re.finditer(r"(?m)^[ \t]*enabled_tools[ \t]*=[ \t]*", text[table.end():end]))
    if len(entries) != 1:
        raise ValueError
    start = table.end() + entries[0].end()
    if start >= len(text) or text[start] != "[":
        raise ValueError
    finish = _allowlist_end(text, start)
    if finish > end:
        raise ValueError
    replacement = json.dumps([*enabled, tool], ensure_ascii=False)
    updated = text[:start] + replacement + text[finish:]
    expected = deepcopy(document)
    expected["mcp_servers"][SERVER]["enabled_tools"].append(tool)
    if tomllib.loads(updated) != expected:
        raise ValueError
    encoded = updated.encode("utf-8")
    if raw.startswith(b"\xef\xbb\xbf"):
        encoded = b"\xef\xbb\xbf" + encoded
    if len(encoded) > MAX_CONFIG_BYTES:
        raise ValueError
    return encoded, connection


def _owned(handler, desired):
    return type(handler) is dict and (handler.get("statusMessage") == desired["statusMessage"]
        or handler.get("server") == SERVER and handler.get("tool") == desired["tool"])


def _contains_owned(value, desired):
    if type(value) is dict:
        return _owned(value, desired) or any(_contains_owned(item, desired) for item in value.values())
    return type(value) is list and any(_contains_owned(item, desired) for item in value)


def merge_definition(document):
    event = {key: "${" + key + "}" for key in
             ("hook_event_name", "session_id", "agent_id", "turn_id", "stop_hook_active")}
    desired = dict(type="mcp_tool", server=SERVER, tool=TOOL, input={"event": event}, timeout=30, statusMessage=MARKER)
    return _merge_definition(document, desired, "SubagentStop", (None, "", "*"))


def _merge_definition(document, desired, event_name, matchers):
    if type(document) is not dict:
        raise ValueError
    result = deepcopy(document)
    events = result.setdefault("hooks", {})
    if type(events) is not dict:
        raise ValueError
    found = False
    for event, groups in events.items():
        if type(groups) is not list:
            raise ValueError
        for group in groups:
            if type(group) is not dict or type(group.get("hooks")) is not list:
                raise ValueError
            handlers = []
            for handler in group["hooks"]:
                if type(handler) is not dict:
                    raise ValueError
                if _owned(handler, desired):
                    if (event != event_name or group.get("matcher") not in matchers
                            or handler != desired):
                        raise ValueError
                    if not found:
                        handlers.append(desired)
                        found = True
                else:
                    handlers.append(handler)
            group["hooks"] = handlers
    if not found:
        group = {"hooks": [desired]}
        if matchers[0] is not None:
            group["matcher"] = matchers[0]
        events.setdefault(event_name, []).append(group)
    return result


def setup_answer_hook(root, *, enabled, read_only, diagnostic=None):
    """Return physical definition state only; server/trust remain unknown.

    Shared config publication primitives are reused, not numerical collection.
    Existing inline definitions are never silently duplicated or rewritten.
    """
    desired = merge_definition({})["hooks"]["SubagentStop"][0]["hooks"][0]
    return _setup_review_hook(root, enabled, read_only, diagnostic, desired,
                              "SubagentStop", (None, "", "*"), "review_answer", expand=True)


def setup_verification_entry_hook(root, *, enabled, read_only, diagnostic=None, observe_sources=None):
    from .verification_entry import EVENT, FIELDS, TOOL as entry_tool
    inputs = {field: "${" + field + "}" for field in FIELDS}
    inputs["event"] = "${hook_event_name}"
    desired = dict(type="mcp_tool", server=SERVER, tool=entry_tool, input=inputs, timeout=45,
                   statusMessage="taskgov: confirm verification entry")
    return _setup_review_hook(root, enabled, read_only, diagnostic, desired,
                              EVENT, ("^Bash$",), "verification_entry", expand=False,
                              observe_sources=observe_sources)


def _setup_review_hook(root, enabled, read_only, diagnostic, desired, event_name, matchers, label, *, expand,
                       observe_sources=None):
    if diagnostic is None:
        diagnostic = {}
    diagnostic.update(status="disabled", planned_writes=[], completed_writes=[],
                      connection="unknown", trust="unknown", error=None)
    if enabled is not True:
        return "off", False
    diagnostic["status"] = "unavailable"
    diagnostic["error"] = label + "_setup_unavailable"
    directory = root / ".codex"
    if path_lexically_exists(directory):
        inspect_physical_directory(directory, root=root)
    inline = _read(directory / "config.toml", root) if directory.exists() else None
    if inline and _contains_owned(tomllib.loads(inline[0].decode("utf-8-sig")).get("hooks", {}), desired):
        raise ValueError
    allowlist, connection = prepare_tool_allowlist(inline[0] if inline else None,
                                                  tool=desired["tool"], expand=expand)
    diagnostic["connection"] = connection
    path = directory / "hooks.json"
    original = _read(path, root) if directory.exists() else None
    document = json.loads(original[0].decode("utf-8-sig"), object_pairs_hook=_unique_object,
        parse_constant=_reject_constant) if original is not None else {}
    merged = _merge_definition(document, desired, event_name, matchers)
    changed = merged != document
    writes = diagnostic["planned_writes"]
    if changed:
        writes.append(label + "_hook_prepare")
    if allowlist is not None:
        writes.append("review_answer_tool_allowlist_prepare")
    if changed:
        raw = (json.dumps(merged, ensure_ascii=False, indent=2, allow_nan=False) + "\n").encode("utf-8")
        if len(raw) > MAX_CONFIG_BYTES:
            raise ValueError
        if not read_only:
            _publish(path, root, original, raw)
            diagnostic["completed_writes"].append(label + "_hook_prepare")
    if allowlist is not None and not read_only:
        _publish(directory / "config.toml", root, inline, allowlist)
        diagnostic["completed_writes"].append("review_answer_tool_allowlist_prepare")
    diagnostic["status"] = ("connection_required" if connection != "configured" else
        "preparation_required" if writes and read_only else "prepared" if writes else "current")
    diagnostic["error"] = None
    definition = "off" if changed and read_only else "on"
    if connection != "configured" or allowlist is not None and read_only:
        definition = "off"
    if definition == "on" and observe_sources is not None:
        observe_sources(tuple(source[1] if source is not None else None for source in (inline, original)))
    return definition, changed or allowlist is not None
