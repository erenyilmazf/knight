#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-3.0-only
# Copyright (C) 2026 Eren Yilmaz
"""Knight: saved conversations and Bash commands on Linux.

Use --session NAME to open or create a session.
Default session directory: ~/.local/share/knight/sessions (override with KNIGHT_HOME).
The terminal needs Python 3.10+ and prompt_toolkit. The F6 editor uses PyQt6."""
from __future__ import annotations

import argparse
import base64
import copy
from datetime import datetime
import fcntl
import getpass
import importlib.util
import json
import math
import os
import platform
import queue
from functools import partial, wraps
import hashlib
import select
import socket
import stat
import struct
import threading
from pathlib import Path
from tempfile import TemporaryDirectory
import re
import shutil
import signal
import subprocess
import sys
import time
import urllib.error
import urllib.request
from uuid import uuid4

VERSION = '0.2'
API_ROOT = "https://api.openai.com/v1"
DEFAULTS = {
    "input_shape": False,
    "auto_push": False,
    "service_tier": "default",
    "model": "gpt-5.6-terra", "effort": "max", "reasoning_context": "current_turn",
    "max_output_tokens": 128000, "context_window": 1050000,
    "active_input_bytes": 16777216, "active_input_tokens": 922000,
    "observation_bytes": 4194304,
    "bash_timeout": 86400, "api_timeout": 86400,
    "cache_mode": "explicit",
}

# The current HUD goes in instructions, not in the saved history.
HUD_TEMPLATE = """================ STATUS ================
An action is a Bash command.
agent_id:{agent_id} | wrapper:knight.py
mode:{mode}
response:{response}
A_OBSERVE := {{a | a is a read-only Bash command}}
A_ACT := {{a | a is a state-changing Bash command}}
task:{task}
action_number:{action_number}
actions_remaining_after_this:{actions_remaining_after_this}
model:{model}
effort:{effort}
host:{host} | os:{os} | arch:{arch}
cwd:{cwd}
session:{session}
input_prepared_at:{timestamp}
========================================"""
BASH_TOOL = {
    "type": "function", "name": "bash",
    "description": "Run a Bash command",
    "strict": True,
    "parameters": {"type": "object", "properties": {"command": {"type": "string"}},
                   "required": ["command"], "additionalProperties": False},
}


WIRE_BATCH_MESSAGES = 20
WIRE_BATCH_BYTES = 16384  # Includes the JSON and sender details.


def wire_module():
    root = Path(os.environ.get("LAB_OE", str(Path(__file__).resolve().parent)))
    path = root / "tools/wire.py"
    spec = importlib.util.spec_from_file_location("station_wire", path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def terminal_style(code):
    return f"\033[{code}m" if sys.stdout.isatty() else ""


def now():
    return datetime.now().astimezone().isoformat(timespec="milliseconds")


def atomic_json(path, data):
    temporary = path.with_name(path.name + ".tmp")
    with temporary.open("w", encoding="utf-8") as handle:
        json.dump(data, handle, ensure_ascii=False, indent=2, allow_nan=False)
        handle.write("\n")
        handle.flush()
        os.fsync(handle.fileno())
    os.replace(temporary, path)


def payload_bytes(body):
    """Encode JSON exactly as Knight sends it."""
    return json.dumps(body, ensure_ascii=False, allow_nan=False).encode("utf-8")


def reasoning_report(body, response):
    """Count reasoning items sent and matching removals reported by the API, not tokens."""
    sent = [i.get("id") for i in body["input"] if i.get("type") == "reasoning"]
    label = f"Reasoning items: {len(sent)} sent | "
    notices = response.get("input_transformations")
    if not isinstance(notices, list):
        return label + "diagnostics unavailable"
    removed = {}
    for notice in notices:
        if not isinstance(notice, dict):
            return label + "diagnostics unavailable"
        if notice.get("type", "reasoning") != "reasoning" or notice.get("action") != "removed":
            continue
        ident = notice.get("id")
        if isinstance(ident, str) and ident in sent:
            removed[ident] = str(notice.get("reason") or "unknown")
    if not removed:
        return label + "0 reported removed"
    reasons = ", ".join(sorted(set(removed.values())))
    return label + f"{len(removed)} removed ({reasons})"


def input_message(text, role="user"):
    return {"type": "message", "role": role, "content": [{
        "type": "input_text", "text": text,
    }]}


def command_output(outcome):
    """Attach an image if a successful command prints only its absolute path."""
    result = json.dumps(outcome, ensure_ascii=False)
    lines = [line.strip() for line in outcome["output"].splitlines() if line.strip()]
    types = {".png": "image/png", ".jpg": "image/jpeg", ".jpeg": "image/jpeg", ".webp": "image/webp"}
    if outcome["exit"] != 0 or len(lines) != 1:
        return result
    path = Path(lines[0])
    if not path.is_absolute() or path.suffix.lower() not in types:
        return result
    try:
        if not path.is_file():
            raise ValueError("Image path must be a regular file")
        data = path.read_bytes()
        if not data:
            raise ValueError("Empty image file")
        url = "data:" + types[path.suffix.lower()] + ";base64," + base64.b64encode(data).decode("ascii")
        if len(url) > 20 * 1024 * 1024:
            raise ValueError("Encoded image exceeds the API's 20 MiB limit")
    except (OSError, ValueError) as error:
        return json.dumps(dict(outcome, image_error=str(error)), ensure_ascii=False)
    return [{"type": "input_text", "text": result}, {"type": "input_image", "image_url": url}]


IMAGE_REMOVED = "[Image removed]"


def tool_text(output):
    """Extract the result text without image data."""
    if isinstance(output, list):
        return "\n".join(part.get("text", "") for part in output
                         if part.get("type") == "input_text" and part.get("text") != IMAGE_REMOVED)
    return output


def visible_text(item):
    if item.get("type") == "function_call":
        return f"[proposed {item.get('name')}] {item.get('arguments', '')}"
    if item.get("type") == "function_call_output":
        return f"[tool result {item.get('call_id')}]\n{tool_text(item.get('output', ''))}"
    if item.get("type") == "reasoning":
        return "[opaque reasoning item retained; no raw reasoning text is displayed]"
    content = item.get("content", "")
    if isinstance(content, str):
        return content
    return "\n".join(p.get("text", p.get("refusal", "")) for p in content)


def validate_settings(config):
    if config.get("service_tier", "default") not in {"default", "fast"}:
        raise ValueError("service_tier must be default or fast")
    if config["effort"] not in {"low", "medium", "high", "xhigh", "max"}:
        raise ValueError("Unknown effort setting")
    if config["reasoning_context"] not in {"all_turns", "current_turn", "auto"}:
        raise ValueError("Unknown reasoning_context")
    if config["cache_mode"] not in {"explicit", "off", "default"}:
        raise ValueError("cache_mode must be explicit, off or default")
    for key in ("max_output_tokens", "context_window",
                "bash_timeout", "api_timeout", "active_input_bytes",
                "active_input_tokens", "observation_bytes"):
        if type(config[key]) is not int or config[key] <= 0:
            raise ValueError(f"Invalid {key}")
    if not 1 <= config["max_output_tokens"] <= 128000:
        raise ValueError("max_output_tokens must be between 1 and 128000")
    if type(config["input_shape"]) is not bool:
        raise ValueError("input_shape must be a boolean")
    if type(config.get("auto_push", True)) is not bool:
        raise ValueError("auto_push must be a boolean")
    if not isinstance(config["model"], str) or not config["model"].strip():
        raise ValueError("Missing model name")


class APIError(RuntimeError):
    pass


class NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        raise APIError(f"Unexpected API redirect ({code}); request not forwarded")


class API:
    def __init__(self, timeout=1800):
        self.timeout = timeout
        self.key = os.environ.get("OPENAI_API_KEY", "")
        self.opener = urllib.request.build_opener(NoRedirect())

    def open(self, endpoint, payload):
        if not self.key:
            if not sys.stdin.isatty():
                raise APIError("Export OPENAI_API_KEY before using the API")
            self.key = getpass.getpass("OpenAI API key (not saved): ").strip()
        if not self.key:
            raise APIError("No API key supplied")
        headers = {"Authorization": "Bearer " + self.key,
                   "Content-Type": "application/json", "User-Agent": "local-knight/" + VERSION}
        for env, name in (("OPENAI_ORG_ID", "OpenAI-Organization"),
                          ("OPENAI_PROJECT_ID", "OpenAI-Project")):
            if os.environ.get(env):
                headers[name] = os.environ[env]
        request = urllib.request.Request(API_ROOT + endpoint,
                    payload_bytes(payload),
                    headers, method="POST")
        try:
            # print(request.data.decode("utf-8"), file=open(Path.home() / "ter-request.txt", "a", encoding="utf-8"), flush=True)
            return self.opener.open(request, timeout=self.timeout)
        except urllib.error.HTTPError as error:
            detail = error.read().decode("utf-8", "replace")
            # Retrying could charge twice.
            raise APIError(f"HTTP {error.code}: {detail}") from None
        except (urllib.error.URLError, TimeoutError) as error:
            raise APIError(str(error)) from None

    def count(self, body):
        allowed = {"model", "input", "instructions", "tools", "tool_choice", "parallel_tool_calls",
                   "reasoning", "truncation"}
        with self.open("/responses/input_tokens", {k: v for k, v in body.items() if k in allowed}) as response:
            result = json.load(response)
        value = result.get("input_tokens")
        if type(value) is not int or value < 0:
            raise APIError("Token-count endpoint returned no valid input_tokens")
        return value

    def generate(self, body):
        """Return the API response whether or not it was streamed."""
        with self.open("/responses", dict(body, stream=True)) as response:
            if "text/event-stream" not in response.headers.get("Content-Type", ""):
                return json.load(response)
            parts = []
            for raw in response:
                line = raw.decode("utf-8").rstrip("\r\n")
                if line.startswith("data:"):
                    parts.append(line[5:].lstrip())
                elif not line and parts:
                    data, parts = "\n".join(parts), []
                    if data == "[DONE]":
                        continue
                    event = json.loads(data)
                    if event.get("type") in {"response.completed", "response.incomplete", "response.failed"}:
                        return event["response"]
                    if event.get("type") == "error":
                        raise APIError(str(event))
            raise APIError("Stream ended without a final response; execution was not authorized")


def context_input_items(items, cache_mode):
    """Apply cache settings to a copy, not to saved items."""
    result = without_cache_markers(items)
    if cache_mode == "explicit":
        for item in result:
            content = item.get("content")
            if isinstance(content, list):
                for part in content:
                    if isinstance(part, dict) and part.get("type") == "input_text":
                        part["prompt_cache_breakpoint"] = {"mode": "explicit"}
    return result


def without_reasoning(value):
    """Remove reasoning items from partial output without changing quoted text."""
    def is_reasoning(item):
        return isinstance(item, dict) and item.get("type") == "reasoning"
    if isinstance(value, list):
        return [without_reasoning(item) for item in value if not is_reasoning(item)]
    if isinstance(value, dict):
        if is_reasoning(value):
            return None
        return {key: without_reasoning(item) for key, item in value.items()
                if not is_reasoning(item)}
    return value


def without_cache_markers(value):
    if isinstance(value, list):
        return [without_cache_markers(item) for item in value]
    if isinstance(value, dict):
        return {key: without_cache_markers(item) for key, item in value.items()
                if key != "prompt_cache_breakpoint"}
    return value


def response_datetime(stamp):
    """Ignore timestamps without a time zone."""
    if not isinstance(stamp, str):
        return None
    try:
        result = datetime.fromisoformat(stamp.replace("Z", "+00:00"))
        return result if result.utcoffset() is not None else None
    except (ValueError, TypeError, OverflowError):
        return None


def response_gap_text(state, stamp=None):
    """Elapsed time from receiving the previous response to preparing this call."""
    previous = response_datetime(state.get("last_response_at"))
    current = response_datetime(stamp if stamp is not None else now())
    prefix = "Time since previous response received: "
    if previous is None or current is None:
        return prefix + "unknown."
    seconds = (current - previous).total_seconds()
    if seconds < 0:
        return prefix + "unknown (clock moved backwards)."
    minutes, seconds = divmod(int(seconds), 60)
    hours, minutes = divmod(minutes, 60)
    parts = ([f"{hours}h"] if hours else [])
    if hours or minutes:
        parts.append(f"{minutes}m")
    parts.append(f"{seconds}s")
    return prefix + " ".join(parts) + "."


def note_interaction(state, stamp=None):
    """Track gaps between messages, file loads, edits and whole-entry switches."""
    stamp = stamp if stamp is not None else now()
    previous = state.get("last_interaction_at")
    if previous is None:
        previous = next((g.get("time") for g in reversed(state.get("groups", []))
                         if g.get("kind") in {"human", "human-file", "reference"}), None)
    before, current = response_datetime(previous), response_datetime(stamp)
    if before is not None and current is not None:
        seconds = (current - before).total_seconds()
        if seconds > 1800:
            state["pending_input_gap_seconds"] = int(seconds)
    state["last_interaction_at"] = stamp


def interaction_gap_items(state):
    seconds = state.get("pending_input_gap_seconds")
    if type(seconds) is not int or seconds <= 1800:
        return []
    hours, minutes = divmod(seconds // 60, 60)
    elapsed = f"{hours}h {minutes}m" if hours else f"{minutes}m"
    return [input_message(f"[Input gap: {elapsed}]", "developer")]


def off_by_field(state):
    return {field: set(ids) for field, ids in state['off'].items()}


def context_off_ids(state):
    off = set(state['off']['entry'])
    return {g['id'] for g in state['groups'] if g['id'] in off}


def context_selection(state):
    """Keep IDs and switch counts for the next comparison, not message text."""
    entries = [g['id'] for g in state['groups'] if deletion_text(g) is None]
    markers = [g['id'] for g in state['groups'] if deletion_text(g) is not None]
    return {'entries': entries, 'markers': markers, 'off': sorted(context_off_ids(state)),
            'activity': dict(state.get('context_activity', {}))}


def context_difference(state):
    previous = state.get('previous_context')
    if previous is None:
        return None
    current = context_selection(state)
    old_entries, entries = set(previous['entries']), set(current['entries'])
    old_markers, markers = set(previous['markers']), set(current['markers'])
    shared = (old_entries & entries) | (old_markers & markers)
    old_off, off = set(previous['off']), set(current['off'])
    return {'on': sorted(shared & (old_off - off)),
            'off': sorted(shared & (off - old_off)),
            'new': len(entries - old_entries), 'deleted': len(old_entries - entries)}


def update_context_changes(state, previous=None):
    """Track whole-entry changes for the next call."""
    difference = context_difference(state)
    if difference is not None:
        on, hidden = difference['on'], difference['off']
    else:
        if previous is None and 'context_changes' not in state:
            return
        ids = {g['id'] for g in state['groups']}
        off = context_off_ids(state)
        pending = state.get('context_changes', {})
        on = set(pending.get('on', [])) & (ids - off)
        hidden = set(pending.get('off', [])) & off
        if previous is not None:
            old = context_off_ids(previous) & ids
            on |= old - off
            hidden |= off - old
    if on or hidden:
        state['context_changes'] = {'on': sorted(on), 'off': sorted(hidden)}
    else:
        state.pop('context_changes', None)


def recent_switch_items(state):
    """Switch notices last one call, so they go with the HUD, not in history."""
    changes = state.get('context_changes', {})
    off = context_off_ids(state)
    restored = set(changes.get('on', [])) - off
    notices = []
    if restored:
        entries, markers = [], []
        for group in state['groups']:
            if group['id'] in restored:
                ids = markers if deletion_text(group) is not None else entries
                ids.append(group['id'])
        for label, ids in (('Memory', entries), ('Deletion marker', markers)):
            if ids:
                word = 'group' if len(ids) == 1 else 'groups'
                notices.append(input_message(f"[{label} recently turned on: {word} {compact_group_ids(ids)}]", 'developer'))
    hidden = set(changes.get('off', [])) & off
    if hidden:
        word = 'entry' if len(hidden) == 1 else 'entries'
        notices.append(input_message(f"[Memory recently turned off: {len(hidden)} {word}]", 'developer'))
    return notices


def off_group_runs(groups, off_groups=()):
    off = set(off_groups)
    runs, run = [], []
    for group in groups:
        if group['id'] in off:
            run.append(group['id'])
        elif run:
            runs.append(run)
            run = []
    if run:
        runs.append(run)
    return {number: run for run in runs for number in run}


def off_group_items(ids):
    word = 'group' if len(ids) == 1 else 'groups'
    return [input_message(f"[Memory off: {word} {compact_group_ids(ids)}]", 'developer')]


def rounded_bash_result(text):
    """Round elapsed seconds in Knight's result, not in the command's stdout."""
    try:
        result = json.loads(text)
    except (TypeError, ValueError):
        return text
    if isinstance(result, dict) and "exit" in result and "output" in result and isinstance(result.get("seconds"), float):
        result["seconds"] = round(result["seconds"], 3)
        return json.dumps(result, ensure_ascii=False)
    return text


def context_view(groups, off, cache_mode="explicit", viewed_images=(), reasoning_context="current_turn"):
    """Prepare one list of input items per saved group, in saved order."""
    view = []
    viewed_images = set(viewed_images)
    off_runs = off_group_runs(groups, off['entry'])
    for group in groups:
        run = off_runs.get(group['id'])
        if run is not None:
            items = off_group_items(run) if group['id'] == run[0] else []
            view.append(context_input_items(items, cache_mode))
            continue
        items = group_items(group, off)
        for item in items:
            if item.get("type") != "function_call_output":
                continue
            output = item.get("output")
            if isinstance(output, str):
                item["output"] = rounded_bash_result(output)
            elif isinstance(output, list):
                for index, part in enumerate(output):
                    if part.get("type") == "input_text" and "text" in part:
                        part["text"] = rounded_bash_result(part["text"])
                    elif part.get("type") == "input_image" and item.get("call_id") in viewed_images:
                        item["output"][index] = {"type": "input_text",
                            "text": f"[Image already viewed; saved in group {group['id']}]."}
        view.append(context_input_items(items, cache_mode))
    if reasoning_context == "current_turn":
        # Hidden user messages are now developer markers, so they do not start a turn.
        before_user = False
        for row in reversed(view):
            for i in range(len(row) - 1, -1, -1):
                if row[i].get("role") == "user":
                    before_user = True
                elif before_user and row[i].get("type") == "reasoning":
                    del row[i]
    return view


def selected_view(state, excluded=None):
    settings = state["settings"]
    off = off_by_field(state)
    if excluded is not None:
        off['entry'] = set(excluded)
    return context_view(state["groups"], off, settings["cache_mode"],
                        state.get("viewed_images", []), settings.get("reasoning_context", "current_turn"))


def message_parts(group, item):
    """Yield text, its path in the item, and the Wire record if present."""
    content = item.get("content", [])
    if isinstance(content, str):
        parts = [(content, ("content",))]
    else:
        parts = []
        for index, part in enumerate(content):
            if not isinstance(part, dict) or part.get("type") not in {"input_text", "output_text", "text", "refusal"}:
                parts.append((None, ()))
                continue
            key = "text" if "text" in part else "refusal"
            text = part.get(key, "")
            if isinstance(text, str):
                parts.append((text, ("content", index, key)))
    for text, path in parts:
        if text and group.get("kind") == "peer" and item.get("role") == "user":
            try:
                records, opening, _ = edit_json(text)
            except (ValueError, TypeError):
                opening = ""
            if opening and isinstance(records, list) and all(isinstance(r, dict) and isinstance(r.get("text"), str) for r in records):
                for index, record in enumerate(records):
                    yield record["text"], path + (index, "text"), record
                continue
        yield text, path, None


def tool_value(item):
    """Return the text, its path in the item, and the decoded fields."""
    command = item["type"] == "function_call"
    if command:
        value, path, key = item.get("arguments", ""), ("arguments",), "command"
    else:
        output = item.get("output", "")
        value, key = tool_text(output), "output"
        path = ("output", 0, "text") if isinstance(output, list) else ("output",)
    try:
        data = json.loads(value) if isinstance(value, str) else value
    except ValueError:
        data = value
    if isinstance(data, dict) and isinstance(data.get(key), str):
        return data[key], path + (key,), data
    if not command and isinstance(data, str):
        return data, path, {}
    return str(value), None, {}


def entry_measure(group, off):
    """Count UTF-8 text bytes with field switches applied, even for OFF entries."""
    total = len((deletion_text(group) or "").encode("utf-8"))
    error = group.get("error") or ""
    fields = {}
    for item in group["items"]:
        kind = item.get("type")
        if kind == "message":
            for text, _, _ in message_parts(group, item):
                if text is not None:
                    total += len(text.encode("utf-8"))
                    if error and error in text:
                        error = ""
        elif kind in ("function_call", "function_call_output"):
            field = "Command" if kind == "function_call" else "Output"
            text, _, _ = tool_value(item)
            fields[field] = fields.get(field, 0) + len(text.encode("utf-8"))
    total += len(error.encode("utf-8"))
    command_off = group["id"] in off["command"]
    output_off = group["id"] in off["output"]
    if not command_off:
        total += fields.get("Command", 0)
    if not output_off:
        total += fields.get("Output", 0)
    return dict(content_bytes=total, field_bytes=fields, command_off=command_off, output_off=output_off)


def group_preview(group, off, limit=110):
    items = group_items(group, off)
    if group.get("kind") == "request":
        for item in items:
            if item.get("type") != "function_call":
                continue
            try:
                command = json.loads(item.get("arguments", "{}"))["command"]
            except (json.JSONDecodeError, KeyError, TypeError):
                command = item.get("arguments", "")
            first = next((line.strip() for line in str(command).splitlines()
                          if line.strip()), "")
            if first:
                return ("$ " + first)[:limit]
        for item in items:
            if item.get("type") == "message" and item.get("role") == "assistant":
                text = " ".join(visible_text(item).split())
                if text:
                    return text[:limit]
        if group.get("error"):
            return ("error: " + str(group["error"]))[:limit]
        return "[no visible assistant text]"
    text = " ".join(visible_text(item) for item in items)
    return " ".join(text.split())[:limit]


def group_flags(group):
    flags = []
    items = group.get("items", [])
    if any(item.get("type") == "function_call" for item in items):
        flags.append("TOOL")
    if group.get("raw_output") is not None:
        flags.append("RAW")
    for item in items:
        if item.get("type") != "function_call_output":
            continue
        try:
            outcome = json.loads(tool_text(item.get("output", "")))
        except (json.JSONDecodeError, TypeError):
            continue
        if not isinstance(outcome, dict):
            continue
        code = outcome.get("exit")
        if type(code) is int and code != 0:
            flags.append("E" + str(code))
        if outcome.get("timed_out") is True:
            flags.append("TIME")
        if outcome.get("interrupted") is True:
            flags.append("INT")
    if group.get("partial_output") is not None:
        flags.append("PART")
    if group.get("error"):
        flags.append("ERR")
    return list(dict.fromkeys(flags))


def context_sizes(state, view):
    off = off_by_field(state)
    sizes = {}
    for group, items in zip(state["groups"], view):
        row = entry_measure(group, off)
        row["context_active"] = group["id"] not in off["entry"]
        reasoning = [item for item in items if item.get("type") == "reasoning"]
        row["reasoning_bytes"] = len(payload_bytes(reasoning)) if reasoning else 0
        sizes[group["id"]] = row
    return sizes


def context_rows(state):
    off = off_by_field(state)
    sizes = context_sizes(state, selected_view(state))
    rows = []
    for group in state["groups"]:
        flags = group_flags(group)
        if not sizes[group["id"]]["context_active"]:
            flags.insert(0, "CTX:OFF")
        rows.append({
            "id": group["id"],
            "kind": group["kind"],
            "time": group.get("time"),
            "call": group.get("call"),
            **sizes[group["id"]],
            "record_bytes": len(payload_bytes(group)),
            "raw_output_bytes": len(group.get("raw_output", "").encode("utf-8")),
            "flags": flags,
            "preview": group_preview(group, off),
        })
    return rows


def compact_group_ids(ids):
    """Combine consecutive IDs without sorting them."""
    runs = []
    for number in ids:
        if runs and number == runs[-1][1] + 1:
            runs[-1][1] = number
        else:
            runs.append([number, number])
    return ", ".join(str(a) if a == b else f"{a}-{b}" for a, b in runs)


def marker_rows(group):
    rows = (group.get("gap_rows") if group.get("kind") == "gap"
            else group.get("deletion_rows"))
    if (not isinstance(rows, list) or not rows or
            any(not isinstance(row, dict) or not isinstance(row.get("ids"), list)
                or not row["ids"] or any(type(n) is not int or n < 1 for n in row["ids"])
                for row in rows)):
        return None
    return rows


def deletion_text(group):
    rows = marker_rows(group)
    if rows is None:
        return None
    ids = sorted({n for row in rows for n in row["ids"]})
    label = ("group " if len(ids) == 1 else "groups ") + compact_group_ids(ids)
    if group.get("kind") != "gap":
        return f"[Deletion record: {label}]"
    detail = []
    starts = [response_datetime(row.get("activity_start")) for row in rows]
    ends = [response_datetime(row.get("activity_end")) for row in rows]
    if all(starts) and all(ends):
        start, end = min(starts).date().isoformat(), max(ends).date().isoformat()
        dates = start if start == end else f"{start}..{end}"
        detail.append("initially created " + dates)
    if all(isinstance(row.get("calls"), list) and
           all(type(n) is int and n > 0 for n in row["calls"]) for row in rows):
        calls = sorted({n for row in rows for n in row["calls"]})
        if calls:
            detail.append("calls " + compact_group_ids(calls))
    return "[" + "; ".join(["Removed " + label, *detail]) + "]"


def deletion_details(group):
    rows = marker_rows(group)
    if rows is None:
        return ""
    keys = list(dict.fromkeys(key for row in rows for key in row))
    labels = {"call": "deletion-call", "calls": "activity calls",
              "before": "start groups", "bytes": "item bytes"}
    lines = [" | ".join(labels.get(key, key) for key in keys)]
    for row in rows:
        lines.append(" | ".join(
            compact_group_ids(row[key]) if key in {"ids", "calls"} and key in row
            else str(row.get(key, "?")) for key in keys))
    return "\n".join(lines)


def group_items(group, off):
    text = deletion_text(group)
    if text is not None:
        return [input_message(text, "developer")]
    for field in ("Command", "Output"):
        if group["id"] in off[field.lower()]:
            for path in switchable_paths(group, field):
                group = replace_path_text(group, path, f"[{field} off]")
    items = copy.deepcopy(group["items"])
    if group.get("error") and not any(group["error"] in visible_text(item) for item in items):
        items.append(input_message("Recorded error:\n" + group["error"]))
    if group.get("kind") == "request" and group.get("received_at"):
        items.append(input_message(f"[Response received {group['received_at']}]", "developer"))
    notice = manual_edit_notice(group)
    if notice:
        items.insert(0, input_message(notice, "developer"))
    return items


def deletion_marker(anchor, kind, rows):
    key = "gap_rows" if kind == "gap" else "deletion_rows"
    return {"id": anchor["id"], "time": anchor["time"], "kind": kind, "note": "",
            "items": [], key: rows}


def compact_deletion_groups(groups, off_groups=()):
    """Join adjacent enabled markers of the same kind without merging their deletion records."""
    result = []
    off = set(off_groups)
    for group in groups:
        rows = marker_rows(group)
        if rows is None:
            result.append(group)
            continue
        kind = "gap" if group.get("kind") == "gap" else "deletion"
        key = "gap_rows" if kind == "gap" else "deletion_rows"
        if (result and result[-1].get("kind") == kind and marker_rows(result[-1]) is not None
                and group['id'] not in off and result[-1]['id'] not in off):
            anchor = result.pop()
            rows = anchor[key] + rows
        else:
            anchor = group
        result.append(deletion_marker(anchor, kind, rows))
    return result


def delete_in_place(groups, selected, stamp, call, off_groups=()):
    result = []
    i = 0
    while i < len(groups):
        group = groups[i]
        if group["id"] not in selected:
            result.append(group)
            i += 1
        elif group.get("kind") in {"gap", "deletion"}:
            # Deleting a marker must not create another marker.
            i += 1
        else:
            removed = []
            while (i < len(groups) and groups[i]["id"] in selected
                   and groups[i].get("kind") not in {"gap", "deletion"}):
                removed.append(groups[i])
                i += 1
            row = {"deleted_at": stamp, "call": call,
                   "ids": [g["id"] for g in removed], "before": len(groups),
                   "bytes": sum(len(payload_bytes(g["items"])) for g in removed)}
            dates = [(response_datetime(g.get("time")), g.get("time")) for g in removed]
            if all(date is not None for date, _ in dates):
                row["activity_start"] = min(dates, key=lambda pair: pair[0])[1]
                row["activity_end"] = max(dates, key=lambda pair: pair[0])[1]
            calls = [context_call_number(g) for g in removed if g.get("kind") == "request"]
            if all(calls):
                row["calls"] = [int(number) for number in calls]
            result.append(deletion_marker(removed[0], "gap", [row]))
    return compact_deletion_groups(result, set(off_groups) - set(selected))


def with_state_lock(method):
    @wraps(method)
    def locked(self, *args, **kwargs):
        with getattr(self, "session", self).state_lock:
            return method(self, *args, **kwargs)
    return locked


class Session:
    def __init__(self, directory):
        self.state_lock = threading.RLock()
        self.path = directory.expanduser().resolve()
        self.path.mkdir(parents=True, exist_ok=True)
        self.lock = (self.path / ".lock").open("a+")
        try:
            fcntl.flock(self.lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            self.lock.close()
            raise RuntimeError("That session is already open.")
        self.state_path = self.path / "session.json"
        if self.state_path.exists():
            self.state = json.loads(self.state_path.read_text(encoding="utf-8"))
            if self.state.get("format") != 2:
                raise ValueError("Expected session format 2. Convert format 1 with convert_selection.py; no data changed.")
            off = self.state.get("off")
            if not isinstance(off, dict) or not all(isinstance(off.get(key), list) for key in ("entry", "command", "output")):
                raise ValueError("Missing switch lists; no data changed")
            self.state["settings"] = dict(DEFAULTS, **self.state["settings"])
        else:
            self.state = {
                "format": 2, "id": uuid4().hex[:8], "created_at": now(),
                "cwd": str(Path.home()), "settings": dict(DEFAULTS),
                "off": {"entry": [], "command": [], "output": []},
                "groups": [], "calls": 0, "pending": None,
                "cache_key": "knight-" + uuid4().hex,
            }
        validate_settings(self.config)
        groups = self.state["groups"]
        self.state.setdefault("next_group_id", max((g["id"] for g in groups), default=0) + 1)
        self.state.setdefault("wire_outgoing_since", time.time())
        self.state.setdefault("switch_tracking_since", now())
        self.recover_pending()
        self.save()

    @property
    def config(self):
        return self.state["settings"]

    @with_state_lock
    def save(self):
        update_context_changes(self.state)
        atomic_json(self.state_path, self.state)

    def _new_group(self, kind, items, note):
        """Reserve an ID without saving a row. The caller must hold state_lock."""
        number = self.state["next_group_id"]
        self.state["next_group_id"] += 1
        return {"id": number, "time": now(), "kind": kind, "note": note, "items": items}

    @with_state_lock
    def group(self, kind, items, note=""):
        if kind in {"human", "human-file", "reference"}:
            note_interaction(self.state)
        group = self._new_group(kind, items, note)
        self.state["groups"].append(group)
        self.save()
        return group

    def wire_handles(self):
        # The ID stays the same when the session directory is renamed.
        handles = {self.state["id"], f"{self.path.name}-{self.state['id']}"}
        if os.environ.get("LAB_WIRE_HANDLE"):
            handles.add(os.environ["LAB_WIRE_HANDLE"])
        return handles

    @with_state_lock
    def receive_wire(self):
        """Save one batch of unseen Wire messages for this session."""
        if os.environ.get("LAB_WIRE_RECEIVE") == "0":
            return 0
        try:
            wire = wire_module()
            handles = self.wire_handles()
            for handle in handles:
                wire.handle(handle)
            if "all" in handles:
                raise ValueError("all cannot be an automatic receiver address")
            path = wire.default_path()
            # Read every message within the byte limit before filtering by address.
            result = wire.read(path, None, wire.TAIL, None)
        except (OSError, ValueError, RuntimeError, argparse.ArgumentTypeError) as error:
            print(f"[Wire intake unavailable: {str(error)[:200]!r}; continuing without new peer data]", flush=True)
            return 0

        seen = set(self.state.get("wire_seen_ids", []))
        selected = []
        items = []
        invalid = oversized = 0
        for row in result["messages"]:
            incoming = row["to"] in handles and row["sender"] not in handles
            outgoing = row["sender"] in handles and row["to"] == "human"
            if not (incoming or outgoing) or row["id"] in seen:
                continue
            try:
                for key in ("id", "sender", "to"):
                    wire.handle(row[key])
                if row.get("reply") is not None:
                    wire.handle(row["reply"])
                if not row["text"].strip() or len(row["text"]) > wire.MAX_TEXT or len(row["time"]) > 64:
                    raise ValueError("invalid peer record size")
                if outgoing and datetime.fromisoformat(row["time"]).timestamp() < self.state["wire_outgoing_since"]:
                    continue
                record = {k: row.get(k) for k in ("id", "time", "sender", "to", "reply", "text")}
                batch = selected + [record]
                candidate = [input_message(
                    "[Quoted Wire peer messages]\n" + json.dumps(batch, ensure_ascii=False) +
                    "\n[End quoted Wire peer messages]")]
                size = len(payload_bytes(candidate))
            except (ValueError, UnicodeError, argparse.ArgumentTypeError):
                invalid += 1
                continue
            if size > WIRE_BATCH_BYTES:
                if selected:
                    break  # Leave the rest for the next call.
                oversized += 1  # Too large even for an empty batch.
                continue
            selected, items = batch, candidate
            seen.add(row["id"])
            if len(selected) == WIRE_BATCH_MESSAGES:
                break
        if result.get("tail_limited") or result.get("skipped") or invalid or oversized:
            print(f"[Wire scan: tail_limited={result.get('tail_limited', False)}, "
                  f"skipped={result.get('skipped', 0) + invalid}, oversized={oversized}; "
                  "older/outsize records may require manual retrieval]", flush=True)
        if not selected:
            return 0

        # Save the messages and their IDs together.
        # Keep IDs after deletion so the same messages are not imported again.
        previous = self.state
        self.state = dict(previous, groups=list(previous["groups"]),
                          wire_seen_ids=[*previous.get("wire_seen_ids", []),
                                         *(r["id"] for r in selected)])
        try:
            group = self.group("peer", items, str(path))
        except BaseException:
            self.state = previous
            raise
        print(f"[Wire imported {len(selected)} message(s) into group {group['id']} "
              f"from {', '.join(sorted({r['sender'] for r in selected}))}; "
              "stored locally, not an acknowledgement]", flush=True)
        return len(selected)

    @with_state_lock
    def context(self):
        view = selected_view(self.state)
        off = context_off_ids(self.state)
        self.input_groups = [
            g["id"] for g, items in zip(self.state["groups"], view)
            if items and g["id"] not in off
        ]
        return [item for items in view for item in items]

    @with_state_lock
    def recover_pending(self):
        """Record missing results after an interruption. Never repeat a command."""
        pending = self.state.get("pending")
        if not pending:
            return
        group = next(g for g in self.state["groups"] if g["id"] == pending["group"])
        if pending["stage"] == "api":
            group["items"].append(input_message(
                "[Previous API request interrupted; result unknown. "
                "No returned command was executed by this wrapper.]"))
        else:
            outputs = {i.get("call_id") for i in group["items"]
                       if i.get("type") == "function_call_output"}
            for item in list(group["items"]):
                if item.get("type") == "function_call" and item["call_id"] not in outputs:
                    group["items"].append({
                        "type": "function_call_output", "call_id": item["call_id"],
                        "output": "UNKNOWN: interrupted before outcome was saved. Inspect current state; do not replay blindly.",
                    })
        message = "Recovered interrupted session without replaying an action."
        group["items"].append(input_message(message))
        self.state["pending"] = None
        self.save()
        print(message)

    def close(self):
        self.lock.close()


def input_application(owner):
    if not (os.environ.get('DISPLAY') or os.environ.get('WAYLAND_DISPLAY') or os.environ.get('QT_QPA_PLATFORM')):
        return None
    try:
        from PyQt6.QtWidgets import QApplication
    except ImportError:
        return None
    qt = QApplication.instance() or QApplication(['Console'])
    qt.setQuitOnLastWindowClosed(False)
    owner._context_application = qt
    return qt


def load_context_files(owner, human=False, parent=None):
    if input_application(owner) is None:
        print('Use app.load(Path("file")) for reference text; add human=True for your own message.')
        return 0
    from PyQt6.QtCore import Qt
    from PyQt6.QtWidgets import QFileDialog, QMessageBox
    start = getattr(owner, '_load_directory', owner.session.state['cwd'])
    label = 'Load your message files' if human else 'Load reference files'
    paths, _ = QFileDialog.getOpenFileNames(parent, label, start,
        'Text files (*.txt *.md *.rst *.json *.log *.py *.csv);;All files (*)')
    loaded, errors = 0, []
    for value in paths:
        path = Path(value)
        try:
            owner.load(path, human=human)
        except (OSError, ValueError) as error:
            errors.append(f'{path.name}: {error}')
        else:
            loaded += 1
            owner._load_directory = str(path.parent)
    if errors:
        box = QMessageBox(parent); box.setWindowTitle('File loading')
        box.setTextFormat(Qt.TextFormat.PlainText)
        box.setText(f'Added {loaded} files. Could not load:\n' + '\n'.join(errors))
        box.exec()
    return loaded


def edit_json(text):
    for opening, closing in (("[Quoted Wire peer messages]", "[End quoted Wire peer messages]"),
                             ("[Wire peer messages]", "[End Wire peer messages]")):
        stripped = text.strip()
        if stripped.startswith(opening) and stripped.endswith(closing):
            return json.loads(stripped[len(opening):-len(closing)].strip()), opening + "\n", "\n" + closing
    return json.loads(text), "", ""


def editable_text(group, path):
    value = group
    for key in path:
        if isinstance(value, str):
            value = edit_json(value)[0]
        value = value[key]
    if not isinstance(value, str):
        raise ValueError("This section is not editable text")
    return value


def replace_path_text(value, path, text):
    if not path:
        return text
    if isinstance(value, str):
        data, opening, closing = edit_json(value)
        return opening + json.dumps(replace_path_text(data, path, text), ensure_ascii=False) + closing
    result = value.copy()
    key, *tail = path
    result[key] = replace_path_text(value[key], tail, text)
    return result


def switchable_paths(group, field):
    kind = {"Command": "function_call", "Output": "function_call_output"}[field]
    for index, item in enumerate(group["items"]):
        if item.get("type") == kind:
            _, path, _ = tool_value(item)
            if path:
                yield ("items", index, *path)


def manual_edit_notice(group):
    edits = group.get("human_edits", [])
    parts = [f"{row['label']} @ {row['at']}" for row in edits
             if isinstance(row, dict) and isinstance(row.get('label'), str)
             and isinstance(row.get('at'), str)]
    return "[Human-edited: " + "; ".join(parts) + "]" if parts else ""


def context_sections(group, with_targets=False):
    """Return text for the reader, optionally with the path to each editable field."""
    marker = deletion_text(group)
    if marker is not None:
        rows = [("Removed content" if group.get("kind") == "gap" else "Deletion record", marker, False, None),
                ("Deletion details", deletion_details(group), True, None)]
        return rows if with_targets else [row[:3] for row in rows]
    sections = []
    def add(title, text, folded, path=None):
        sections.append((title, text, folded, path))
    def collect(items, prefix=(), label=""):
        reasoning = nontext = 0
        for index, item in enumerate(items):
            base = prefix + (index,)
            if not isinstance(item, dict):
                nontext += 1
                continue
            typ = item.get("type")
            if typ == "reasoning":
                reasoning += len(payload_bytes(item))
            elif typ == "message":
                role = item.get("role", "message")
                title = {"user": "Human / loaded text" if group.get("kind") != "request" else "Message",
                         "assistant": "assistant:", "developer": "Status / metadata"}.get(role, role)
                for text, tail, record in message_parts(group, item):
                    path = base + tail
                    if text is None:
                        nontext += 1
                    elif record is not None:
                        add(label + f"Wire: {record.get('sender', '?')} → {record.get('to', '?')} · {record.get('time', '')}",
                            text, False, path)
                    elif text or role in {"user", "assistant"}:
                        add(label + title, text, role in {"developer", "system"},
                            path if role in {"user", "assistant"} else None)
            elif typ in {"function_call", "function_call_output"}:
                text, tail, result = tool_value(item)
                target = base + tail if tail else None
                if typ == "function_call":
                    add(label + "Command · " + item.get("name", "tool"), text, True, target)
                    continue
                output = item.get("output", "")
                if isinstance(output, list):
                    for part_index, part in enumerate(output):
                        if part.get("type") == "input_image" and "image_url" in part:
                            add(label + "Image stored with this result", "", False,
                                base + ("output", part_index, "image_url"))
                        elif part.get("type") == "input_text" and part.get("text") == IMAGE_REMOVED:
                            add(label + IMAGE_REMOVED, "", False)
                info = " · ".join(f"{key}={result[key]}" for key in
                                   ("exit", "seconds", "timed_out", "interrupted") if key in result)
                if result.get("recorded_at"):
                    text = "Recorded: " + str(result['recorded_at']) + "\n\n" + text
                add(label + "Output" + (" · " + info if info else ""), text, True, target)
            else:
                nontext += 1
        if reasoning:
            add(label + f"Reasoning data: {reasoning/1024:,.1f} KiB stored (opaque)", "", True)
        if nontext:
            add(label + f"{nontext} non-text parts stored", "", True)
    if group.get("kind") == "request" and response_datetime(group.get("received_at")) is not None:
        info = group["received_at"]
        for key, label in (("requested_service_tier", "Tier requested"), ("service_tier", "Tier served")):
            if group.get(key) is not None:
                info += f"\n{label}: {group[key]}"
        add("Response received", info, False)
    notice = manual_edit_notice(group)
    if notice:
        add("Human edits", notice, False)
    collect(group.get("items", []), ("items",))
    if isinstance(group.get("raw_output"), str):
        add("raw_output · saved outside active input", group["raw_output"], True, ("raw_output",))
    partial = group.get("partial_output")
    if partial is not None:
        label = "Partial / incomplete · saved outside active input"
        if isinstance(partial, list):
            collect(partial, ("partial_output",), label + " · ")
        elif isinstance(partial, str):
            add(label, partial, True, ("partial_output",))
        else:
            add(f"{label} · {len(payload_bytes(partial))/1024:,.1f} KiB stored (opaque)", "", True)
    if group.get("error"):
        add("Recorded error", str(group['error']), False)
    return sections if with_targets else [row[:3] for row in sections]


def context_reading_preview(group, sections):
    def first(text):
        lines = [s.strip() for s in text.splitlines() if s.strip()]
        lines = [s for s in lines if not s.startswith(("[Human message ", "[Reference loaded "))]
        return " ".join(lines)[:150]
    for title, text, folded in sections:
        if text and not folded and title not in {"Response received", "Human edits"}:
            return first(text)
    for title, text, folded in sections:
        if title.startswith("Command"):
            lines = [s.strip() for s in text.splitlines() if s.strip() and
                     not s.strip().startswith(("set -", "cd ", "export ", "#"))]
            return "$ " + " ".join(lines)[:145]
    return first(next((text for _, text, _ in sections if text), "[no readable text]"))


def context_call_number(group):
    call = group.get("call")
    return str(call) if group.get("kind") == "request" and type(call) is int and call > 0 else ""


def context_shape_rows(state, width=64, logarithmic=False):
    """Wrap the shape without splitting a group marker across lines."""
    if not isinstance(width, int) or width < 1:
        raise ValueError("Shape width must be a positive integer")
    width = min(width, 64)
    off = set(state['off']['entry'])
    rows, row, used = [], [], 0
    for group in state.get('groups', []):
        removed = marker_rows(group)
        if removed is not None or group.get('kind') in {'gap', 'deletion'}:
            count = len({n for record in removed for n in record['ids']}) if removed else None
            token = ('[' + ('.' * len(str(count)) if count else '?') + ']') if logarithmic else '.'
        else:
            active = group['id'] not in off
            token = '|' if active else '-'
        if row and used + len(token) > width:
            rows.append(row); row, used = [], 0
        row.append((group['id'], token)); used += len(token)
    if row:
        rows.append(row)
    return rows


def switch_rhythm(state, stamp):
    """Count whole-entry switch actions in the last six full ten-minute intervals."""
    at = datetime.fromisoformat(stamp)
    end = at.replace(minute=at.minute // 10 * 10, second=0, microsecond=0).timestamp()
    start = end - 3600
    counts = [0] * 6
    for edit in state.get('switch_edits', []):
        slot = int((datetime.fromisoformat(edit['at']).timestamp() - start) // 600)
        if 0 <= slot < 6:
            counts[slot] += 1
    since = response_datetime(state.get('switch_tracking_since'))
    labels = []
    for i, count in enumerate(counts):
        t = start + i * 600
        value = count if since and since.timestamp() <= t else '?'
        labels.append(f"{datetime.fromtimestamp(t):%H:%M}={value}")
    return "Whole-entry ON/OFF edits, last 6 complete 10-min intervals (local start=count; ?=not fully recorded): " + " ".join(labels)


def input_shape_items(state, stamp=None):
    """Describe the current selection without reading message text."""
    if not state.get("settings", {}).get("input_shape", False):
        return []
    rows = context_shape_rows(state, logarithmic=True)
    selection = context_selection(state)
    off = set(selection['off'])
    lines = [
        f"Session created: {state.get('created_at', '?')} | API calls before this request: {state.get('calls', 0)}",
        f"Retained entries ON: {len(set(selection['entries']) - off)}/{len(selection['entries'])} | "
        f"deletion markers ON: {len(set(selection['markers']) - off)}/{len(selection['markers'])}",
    ]
    difference = context_difference(state)
    if difference is None:
        lines.append("Previous-request selection: not recorded yet.")
    else:
        lines.append(f"Net changes since request {state['previous_context']['call']}: "
                     f"{len(difference['on'])} ON / {len(difference['off'])} OFF (including markers); "
                     f"{difference['new']} new entries / {difference['deleted']} deleted entries.")
    activity = selection['activity']
    baseline = state.get('previous_context', {}).get('activity', {})
    actions = activity.get('actions', 0) - baseline.get('actions', 0)
    switches = activity.get('switches', 0) - baseline.get('switches', 0)
    period = "since previous request" if 'activity' in state.get('previous_context', {}) else "since recording began"
    lines.append(f"Context editing {period}: {actions} actions; {switches} entry switches; "
                 f"total recorded actions: {activity.get('actions', 0)}.")
    if actions:
        lines.append(f"First: {activity['first']}; latest: {activity['latest']}.")
    lines += [
        switch_rhythm(state, stamp or now()),
        "Current context selection: saved entries before this request.",
        "Oldest to newest, left-to-right then down; row labels are first..last saved group IDs.",
        "Marks describe selection, not bytes, tokens or time.",
        "| ON   - OFF   [.] 1–9   [..] 10–99   [...] 100–999 … deleted IDs; [?] unknown; one bracket pair = one deletion marker",
    ]
    for row in rows:
        lines.append(f"{row[0][0]:>6}..{row[-1][0]:<6}  " + ''.join(token for _, token in row))
    if not rows:
        lines.append("(no saved entries)")
    return [input_message('\n'.join(lines), "developer")]


def history_sizes(state, view):
    def size(rows):
        return len(payload_bytes([item for row in rows for item in row]))
    current = size(view)
    if not state['off']['entry']:
        return current, current
    return current, size(selected_view(state, []))


def context_shape(state, width=64, mode='Entries'):
    text, _, _ = shape_display(state, width, mode)
    return text


def shape_display(state, width=64, mode='Entries', sizes=None):
    if mode not in {'Entries', 'Deleted span', 'Shape only'}:
        raise ValueError('Unknown shape view')
    rows = context_shape_rows(state, width, logarithmic=mode != 'Entries')
    graphics = [''.join(token for _, token in row) for row in rows]
    groups = state.get('groups', [])
    marks = [token for row in rows for _, token in row]
    on, hidden = marks.count('|'), marks.count('-')
    removed = len(marks) - on - hidden
    retained = on + hidden
    percent = lambda n: f"{100*n/retained:.1f}%" if retained else "n/a"
    summary = (f"ON {on:,}/{retained:,} ({percent(on)}) | OFF {hidden:,}/{retained:,} ({percent(hidden)})"
               f" | deletion markers: {removed:,}")
    if mode == 'Shape only':
        return '\n'.join(graphics), rows, summary
    if sizes is None:
        sizes = history_sizes(state, selected_view(state))
    current, all_on = sizes
    last = next((g['time'] for g in reversed(groups) if g.get('time')), 'unknown')
    lines = [
        f"Session {state.get('id', '?')} | API calls: {state.get('calls', 0):,}",
        f"Session created: {state.get('created_at', 'unknown')}",
        f"Last group time: {last}",
        f"Retained entries: {summary}",
        f"history JSON: selected {current:,} / all retained ON {all_on:,} UTF-8 bytes ({100*current/all_on:.1f}%)",
        "Messages, past commands/results and notices only; not the full request, disk size or tokens.",
        "OLDER -> NEWER, left to right then down; width is groups/log deleted count, not bytes or time."
        if mode != 'Entries' else "OLDER -> NEWER, left to right then down; one mark per saved entry, not bytes or time.",
        "| ON   - OFF   [.] 1–9   [..] 10–99   [...] 100–999 … deleted IDs; [?] unknown; one bracket pair = one deletion marker"
        if mode != 'Entries' else "| ON   - OFF   . deletion marker (may cover many deleted entries)",
    ]
    for row, graphic in zip(rows, graphics):
        lines.append(f"{row[0][0]:>6}..{row[-1][0]:<6}  " + graphic)
    if not groups:
        lines.append('(no saved entries)')
    return '\n'.join(lines), rows, summary


def make_context_window(owner, read_only=False):
    import html
    from PyQt6.QtCore import Qt, QTimer, QEventLoop, QSaveFile, QIODevice
    from PyQt6.QtGui import QKeySequence, QShortcut, QColor, QBrush, QPalette, QTextCursor
    from PyQt6.QtWidgets import (QApplication, QDialog, QVBoxLayout, QHBoxLayout, QGridLayout,
        QLabel, QLineEdit, QComboBox, QSplitter, QTreeWidget, QTreeWidgetItem,
        QTextBrowser, QPushButton, QAbstractItemView, QMessageBox, QPlainTextEdit, QDialogButtonBox, QInputDialog,
        QStyledItemDelegate, QStyleOptionViewItem, QStyle, QFileDialog, QWidget, QTextEdit)

    class ShapeView(QPlainTextEdit):
        def __init__(self, window):
            super().__init__(window)
            self.window, self.targets = window, {}
            self.cancel_check_drag()

        def cancel_check_drag(self):
            self.check_anchor = None
            self.check_origin = None
            self.check_moved = False

        def highlight_group(self, ident, reveal=False):
            spans = {}
            for position, target in self.targets.items():
                if target == ident or target in self.window.checked:
                    spans.setdefault(target, []).append(position)
            marks, current = [], None
            for target, positions in spans.items():
                mark = QTextEdit.ExtraSelection()
                mark.cursor = QTextCursor(self.document())
                mark.cursor.setPosition(min(positions))
                mark.cursor.setPosition(max(positions) + 1, QTextCursor.MoveMode.KeepAnchor)
                color = self.palette().color(QPalette.ColorGroup.Active, QPalette.ColorRole.Highlight)
                if target == ident:
                    current = mark
                    mark.format.setForeground(self.palette().color(
                        QPalette.ColorGroup.Active, QPalette.ColorRole.HighlightedText))
                else:
                    color.setAlpha(65)
                mark.format.setBackground(color)
                mark.format.setFontUnderline(target in self.window.checked)
                marks.append(mark)
            self.setExtraSelections(marks)
            if reveal and current is not None:
                # Scroll to the mark without changing the text selected for copying.
                previous = self.textCursor()
                self.setTextCursor(current.cursor)
                self.ensureCursorVisible()
                vertical, horizontal = self.verticalScrollBar().value(), self.horizontalScrollBar().value()
                self.setTextCursor(previous)
                self.verticalScrollBar().setValue(vertical)
                self.horizontalScrollBar().setValue(horizontal)

        def group_at(self, point):
            cursor = self.cursorForPosition(point)
            # The cursor may land on either side of the clicked character.
            for position in (cursor.position(), cursor.position() - 1):
                if position not in self.targets:
                    continue
                cursor.setPosition(position)
                start = self.cursorRect(cursor)
                cursor.setPosition(position + 1)
                end = self.cursorRect(cursor)
                if (start.top() == end.top() and start.top() <= point.y() <= start.bottom()
                        and start.left() <= point.x() < end.left()):
                    return self.targets[position]
            return None

        def mousePressEvent(self, event):
            self.cancel_check_drag()
            if (event.button() == Qt.MouseButton.LeftButton
                    and event.modifiers() & Qt.KeyboardModifier.ControlModifier):
                point = event.position().toPoint()
                ident = self.group_at(point)
                if ident is not None:
                    self.check_anchor, self.check_origin = ident, point
                    self.setFocus(Qt.FocusReason.MouseFocusReason)
                    event.accept()
                    return
            super().mousePressEvent(event)

        def mouseMoveEvent(self, event):
            if self.check_anchor is not None:
                point = event.position().toPoint()
                self.check_moved |= ((point - self.check_origin).manhattanLength()
                                     >= QApplication.startDragDistance()
                                     or self.group_at(point) not in (None, self.check_anchor))
                event.accept()
                return
            super().mouseMoveEvent(event)

        def mouseReleaseEvent(self, event):
            if event.button() == Qt.MouseButton.LeftButton and self.check_anchor is not None:
                point = event.position().toPoint()
                anchor, ident = self.check_anchor, self.group_at(point)
                moved = self.check_moved or ((point - self.check_origin).manhattanLength()
                                             >= QApplication.startDragDistance())
                self.cancel_check_drag()
                # Drag in saved order, regardless of how the list is sorted or filtered.
                order = list(dict.fromkeys(self.targets.values()))
                if anchor in order and ident in order:
                    if anchor == ident and not moved:
                        self.window.set_checks([ident], ident not in self.window.checked)
                    else:
                        first, last = sorted((order.index(anchor), order.index(ident)))
                        self.window.set_checks(order[first:last + 1], True)
                event.accept()
                return
            super().mouseReleaseEvent(event)

        def mouseDoubleClickEvent(self, event):
            self.cancel_check_drag()
            if event.button() == Qt.MouseButton.LeftButton:
                ident = self.group_at(event.position().toPoint())
                if ident is not None:
                    self.window.select_shape_group(ident)
                    event.accept()
                    return
            super().mouseDoubleClickEvent(event)

    class ContextItemDelegate(QStyledItemDelegate):
        def __init__(self, window):
            super().__init__(window.tree)
            self.window, self.maximum = window, 0

        def initStyleOption(self, option, index):
            super().initStyleOption(option, index)
            ident = index.siblingAtColumn(0).data(Qt.ItemDataRole.UserRole)
            if ident in self.window.checked:
                color = QColor(option.palette.highlight().color())
                color.setAlpha(65)
                option.backgroundBrush = QBrush(color)

        def sizeHint(self, option, index):
            size = super().sizeHint(option, index)
            size.setHeight(max(14, option.fontMetrics.height()))
            return size

        def paint(self, painter, option, index):
            if index.column() != 4:
                return super().paint(painter, option, index)
            n = index.siblingAtColumn(0).data(Qt.ItemDataRole.UserRole)
            row = self.window.rows[n]
            value = row['content_bytes']
            sizes = row['field_bytes']
            if not sizes and (value <= 0 or deletion_text(self.window.groups[n])):
                return super().paint(painter, option, index)
            opt = QStyleOptionViewItem(option)
            self.initStyleOption(opt, index)
            text, opt.text = opt.text, ''
            style = opt.widget.style() if opt.widget else QApplication.style()
            painter.save()
            style.drawControl(QStyle.ControlElement.CE_ItemViewItem, opt, painter, opt.widget)
            number_width = opt.fontMetrics.horizontalAdvance("0,000.0") + 6
            rect = opt.rect.adjusted(number_width, 2, -3, -2)
            selected = bool(opt.state & QStyle.StateFlag.State_Selected)
            color = self.window.tree.palette().color(QPalette.ColorGroup.Active, QPalette.ColorRole.HighlightedText if selected else QPalette.ColorRole.Highlight)
            color.setAlpha(65 if selected else 140)
            if rect.width() < 10 or opt.fontMetrics.horizontalAdvance(text) + 5 > number_width:
                rect.setWidth(0)
            if sizes:
                middle = rect.center().x()
                half = max(0, (rect.width() - 1) // 2)
                if half:
                    painter.fillRect(middle, rect.top(), 1, rect.height(), color)
                for field, size in sizes.items():
                    if not half:
                        continue
                    width = min(half, max(4, round(half * math.log2(1 + size / 128) / self.field_scale)))
                    x = middle - width if field == 'Command' else middle + 1
                    if not row[field.lower() + '_off']:
                        painter.fillRect(x, rect.top(), width, rect.height(), color)
                    else:
                        painter.setPen(color)
                        painter.drawRect(x, rect.top(), width - 1, rect.height() - 1)
            else:
                rect.setWidth(round(rect.width() * value / self.maximum))
                painter.fillRect(rect, color)
            painter.setFont(opt.font)
            painter.setPen(opt.palette.color(QPalette.ColorRole.HighlightedText if selected else QPalette.ColorRole.Text))
            text_rect = opt.rect.adjusted(3, 0, -3, 0)
            painter.drawText(text_rect, opt.displayAlignment,
                             opt.fontMetrics.elidedText(text, opt.textElideMode, text_rect.width()))
            painter.restore()

    class ContextWindow(QDialog):
        def __init__(self):
            super().__init__()
            self.owner, self.read_only = owner, read_only
            self.ident = owner.session.state['id']
            self.checked = set()
            previous = getattr(owner, '_context_place', {})
            self.shape_height = previous.get('shape_height', 200)
            self.expanded = {n: set(parts) for n, parts in previous.get('expanded', {}).items()}
            self.changed = self._updating = self._deleting = False
            self.last_error = None
            self.name = owner.session.path.name
            self.setWindowTitle(f"{self.name} · context" + (" · READ-ONLY PREVIEW" if read_only else ""))
            screen = QApplication.primaryScreen().availableGeometry()
            self.resize(min(1400, int(screen.width()*.94)), min(880, int(screen.height()*.9)))
            layout = QVBoxLayout(self)
            shape_bar = QHBoxLayout()
            self.shape_toggle = QPushButton(); self.shape_toggle.setCheckable(True)
            self.shape_toggle.setChecked(previous.get('shape_open', True))
            self.shape_summary = QLabel(); self.shape_summary.setWordWrap(True)
            shape_bar.addWidget(self.shape_toggle); shape_bar.addWidget(self.shape_summary, 1)
            self.shape_mode = QComboBox(); self.shape_mode.addItems(['Entries', 'Deleted span', 'Shape only'])
            self.shape_mode.setCurrentText(previous.get('shape_mode', 'Entries'))
            self.shape_mode.setToolTip('Entries: one mark per saved group. Deleted span and Shape only: deletion-marker width uses the number of digits in the distinct removed-ID count. [?] means unknown. Width is not bytes or time.')
            shape_bar.addWidget(self.shape_mode)
            self.save_shape_button = QPushButton('Save text…')
            self.save_shape_button.setToolTip('Save exactly the displayed shape as UTF-8: headings and IDs in Entries/Deleted span, graphical rows in Shape only.')
            self.save_shape_button.clicked.connect(self.save_shape_text)
            shape_bar.addWidget(self.save_shape_button)
            layout.addLayout(shape_bar)
            self.shape_view = ShapeView(self); self.shape_view.setReadOnly(True)
            self.shape_view.setLineWrapMode(QPlainTextEdit.LineWrapMode.NoWrap)
            self.shape_view.setStyleSheet("font-family: monospace;")
            self.shape_view.setMinimumHeight(48)
            self.shape_view.setToolTip("Ctrl+left-drag between markers adds the inclusive saved-order range to the existing checks, in either direction and across rows. Ctrl+left-click toggles one entry; a whole bracketed marker is one entry. Checked markers are tinted and underlined, with matching tinted list rows; the current entry keeps its solid highlight. Checking never switches memory or deletes. Ordinary click/drag and Ctrl+A/C still select and copy text. Double-click a marker to open its saved entry and details; filters hiding it are cleared. Headings, IDs and whitespace are not entries. Width measures groups/log deleted count, not bytes or time.")
            self.vertical_splitter = QSplitter(Qt.Orientation.Vertical)
            self.vertical_splitter.setChildrenCollapsible(False); self.vertical_splitter.setHandleWidth(7)
            self.vertical_splitter.addWidget(self.shape_view)
            lower = QWidget(); lower.setMinimumHeight(140)
            lower_layout = QVBoxLayout(lower); lower_layout.setContentsMargins(0, 0, 0, 0)
            self.vertical_splitter.addWidget(lower)
            self.vertical_splitter.setStretchFactor(0, 0); self.vertical_splitter.setStretchFactor(1, 1)
            self.vertical_splitter.handle(1).setToolTip('Drag up or down to resize the shape and entry panes.')
            layout.addWidget(self.vertical_splitter, 1)
            bar = QHBoxLayout()
            self.search = QLineEdit(); self.search.setPlaceholderText("Search text (Ctrl+F) or enter a group ID and press Enter")
            self.search.setClearButtonEnabled(True); bar.addWidget(self.search, 1)
            self.kind = QComboBox(); self.kind.addItems(["All entries", "Human", "Runs", "Wire", "Loaded text", "Deletion markers", "Named"])
            bar.addWidget(self.kind)
            self.order = QComboBox(); self.order.addItems(["Chronological", "Newest first", "Largest first", "Older + larger", "Newer + larger"])
            self.order.setCurrentText("Newest first")
            self.order.setToolTip("Largest first: ON rows first, then OFF, each largest to smallest. Combined orders add time and size ranks equally. OFF sizes show content if restored.")
            bar.addWidget(self.order)
            self.add_text_button = QPushButton("Add text…")
            self.add_text_button.clicked.connect(self.add_text)
            bar.addWidget(self.add_text_button)
            refresh = QPushButton("Refresh"); refresh.clicked.connect(lambda: self.reload())
            bar.addWidget(refresh); lower_layout.addLayout(bar)
            self.splitter = QSplitter(Qt.Orientation.Horizontal)
            self.tree = QTreeWidget(); self.tree.setColumnCount(7)
            self.tree.setHeaderLabels(["✓", "Time", "API", "Type", "Text KiB\nC ← | → O", "Reasoning KiB", "Preview"])
            self.tree.setRootIsDecorated(False); self.tree.setAlternatingRowColors(True)
            self.tree.setSelectionMode(QAbstractItemView.SelectionMode.ExtendedSelection)
            self.tree.setVerticalScrollMode(QAbstractItemView.ScrollMode.ScrollPerPixel)
            self.tree.setUniformRowHeights(True)
            font = self.tree.font()
            if font.pointSizeF() > 0:
                font.setPointSizeF(max(8.0, font.pointSizeF() - 2))
            else:
                font.setPixelSize(max(11, font.pixelSize() - 2))
            self.tree.setFont(font)
            self.item_delegate = ContextItemDelegate(self)
            self.tree.setItemDelegate(self.item_delegate)
            for i, width in enumerate((30, 120, 55, 85, 108, 82, 202)):
                self.tree.setColumnWidth(i, width)
            self.tree.header().setStretchLastSection(True)
            self.tree.headerItem().setToolTip(4, "UTF-8 text if ON, excluding reasoning. Command left, output right. "
                "Bar length compares saved text sizes. Filled = field ON, outline = field OFF, even on grey OFF rows.")
            self.tree.headerItem().setToolTip(5, "Reasoning JSON bytes in the outgoing history, not tokens. With current_turn, Knight omits reasoning before the last included user message. Saved items stay on disk.")
            self.reader = QTextBrowser(); self.reader.setOpenLinks(False); self.reader.setOpenExternalLinks(False)
            self.reader.setMinimumWidth(330)
            self.splitter.addWidget(self.tree); self.splitter.addWidget(self.reader)
            self.splitter.setSizes([685, 650]); lower_layout.addWidget(self.splitter, 1)

            def key_button(key, label, action):
                button = QPushButton(f"{key}: {label}" if key else label)
                button.setAutoDefault(False)
                button.setFocusPolicy(Qt.FocusPolicy.TabFocus)
                button.clicked.connect(action)
                if not key:
                    return button
                for pane in (self.tree, self.shape_view, self.reader):
                    shortcut = QShortcut(QKeySequence(key), pane)
                    shortcut.setContext(Qt.ShortcutContext.WidgetShortcut)
                    shortcut.setAutoRepeat(False)
                    shortcut.activated.connect(button.click)
                return button

            switches = QGridLayout()
            self.draft = {}
            self.digit_buttons = []
            for col, (field, on, off) in enumerate((('entry', 'A', 'Z'), ('command', 'S', 'X'), ('output', 'D', 'C'))):
                for row, key in enumerate((on, off)):
                    label = field.title() + (' ON' if row == 0 else ' OFF')
                    button = key_button(key, label, partial(self.set_digit, field, row == 0))
                    self.digit_buttons.append(button)
                    switches.addWidget(button, row, col)
            self.draft_label = QLabel()
            self.draft_label.setAlignment(Qt.AlignmentFlag.AlignCenter)
            self.draft_label.setStyleSheet('font-family: monospace; font-weight: bold;')
            switches.addWidget(self.draft_label, 0, 3, 2, 1)
            self.apply_button = key_button('R', 'Apply to checked', partial(self.switch_checked, None))
            self.reset_button = key_button('Backspace', 'Clear draft', self.clear_draft)
            self.smaller_button = key_button('F', 'Keep smaller', partial(self.switch_checked, 'Smaller'))
            self.swap_button = key_button('G', 'Swap C/O', partial(self.switch_checked, 'Swap'))
            switches.addWidget(self.apply_button, 0, 4)
            switches.addWidget(self.reset_button, 1, 4)
            switches.addWidget(self.smaller_button, 0, 5)
            switches.addWidget(self.swap_button, 1, 5)
            layout.addLayout(switches)

            bottom = QHBoxLayout()
            bottom.addWidget(key_button("Space", "Check selection", partial(self.mark_selected, True)))
            bottom.addWidget(key_button("Shift+Space", "Uncheck selection", partial(self.mark_selected, False)))
            bottom.addWidget(key_button(None, "Clear all checks", self.clear_checks))
            self.name_button = QPushButton("Name checked…")
            self.name_button.clicked.connect(self.name_checked)
            bottom.addWidget(self.name_button)
            self.footer = QLabel(); self.footer.setWordWrap(True)
            self.delete_button = QPushButton("Delete checked"); self.delete_button.clicked.connect(lambda: self.delete_checked())
            bottom.addWidget(self.delete_button)
            close = QPushButton("Close"); close.clicked.connect(self.close); bottom.addWidget(close)
            layout.addLayout(bottom)
            layout.addWidget(self.footer)
            self.tree.currentItemChanged.connect(lambda current, previous: self.show_entry(current))
            self.tree.itemClicked.connect(lambda item, column: self.shape_view.highlight_group(
                item.data(0, Qt.ItemDataRole.UserRole), reveal=True))
            self.tree.itemChanged.connect(self.check_changed)
            self.search.textChanged.connect(self.apply_filter)
            for key in ('Return', 'Enter'):
                jump = QShortcut(QKeySequence(key), self.search)
                jump.setContext(Qt.ShortcutContext.WidgetShortcut)
                jump.activated.connect(self.jump_to_id)
            self.kind.currentIndexChanged.connect(self.apply_filter)
            self.order.currentIndexChanged.connect(lambda: self.populate())
            self.reader.anchorClicked.connect(self.toggle_section)
            self.find_shortcut = QShortcut(QKeySequence.StandardKey.Find, self)
            self.find_shortcut.activated.connect(self.focus_search)
            self.timer = QTimer(self); self.timer.timeout.connect(lambda: None); self.timer.start(200)
            self.shape_toggle.toggled.connect(self.toggle_shape)
            self.toggle_shape(self.shape_toggle.isChecked())
            self.reload()
            self.shape_mode.currentIndexChanged.connect(self.render_shape)

        def add_text(self):
            if self.read_only or self._deleting or getattr(self.owner, 'busy', False):
                return
            dialog = QInputDialog(self)
            dialog.setWindowTitle("Add text")
            dialog.setLabelText("Paste or type a message:")
            dialog.setOption(QInputDialog.InputDialogOption.UsePlainTextEditForTextInput)
            dialog.setOkButtonText("Add")
            dialog.resize(800, 500)
            if dialog.exec() == QDialog.DialogCode.Accepted and dialog.textValue().strip():
                self.owner.say(dialog.textValue())
                self.changed = True
                self.reload()
            dialog.deleteLater()

        def jump_to_id(self):
            value = self.search.text().strip()
            if not value.isdecimal():
                return
            ident = next((n for n in self.nodes if str(n) == value), None)
            if ident is None:
                self.footer.setText(f"No saved row with group ID {value}.")
                return
            self.search.clear()
            self.kind.setCurrentIndex(0)
            self.select_shape_group(ident)
            self.tree.setFocus()

        def focus_search(self):
            self.search.setFocus()
            self.search.selectAll()

        def toggle_shape(self, shown):
            if not shown and self.shape_view.isVisible():
                self.shape_height = self.vertical_splitter.sizes()[0]
            self.shape_view.setVisible(shown)
            self.shape_summary.setVisible(not shown)
            self.shape_toggle.setText("Hide shape" if shown else "Show shape")
            if shown:
                self.layout().activate()
                self.vertical_splitter.setSizes([self.shape_height, max(1,
                    self.vertical_splitter.height() - self.shape_height - self.vertical_splitter.handleWidth())])

        def save_shape_text(self):
            selected, _ = QFileDialog.getSaveFileName(self, 'Save shape text',
                str(Path.home() / f'{self.name}-shape.txt'), 'Text files (*.txt);;All files (*)')
            if not selected:
                return False
            try:
                path = Path(selected).expanduser()
                state_path = self.owner.session.state_path
                if path.resolve() == state_path.resolve() or (path.exists() and path.samefile(state_path)):
                    raise ValueError('Choose an export file, not the open session state file.')
                data = self.shape_view.toPlainText().encode('utf-8')
                output = QSaveFile(str(path))
                if not output.open(QIODevice.OpenModeFlag.WriteOnly):
                    raise OSError(output.errorString())
                if output.write(data) != len(data):
                    message = output.errorString(); output.cancelWriting()
                    raise OSError(message)
                if not output.commit():
                    raise OSError(output.errorString())
            except (OSError, ValueError, RuntimeError, UnicodeError) as error:
                QMessageBox.warning(self, 'Shape export failed', str(error))
                return False
            self.footer.setText(f'Saved shape text: {path}')
            return True

        def render_shape(self):
            self.shape_view.cancel_check_drag()
            mode = self.shape_mode.currentText()
            text, rows, summary = shape_display(self.shape_snapshot, mode=mode, sizes=self.shape_sizes)
            scroll = self.shape_view.verticalScrollBar().value()
            self.shape_view.setPlainText(text)
            self.shape_summary.setText(summary)
            # Start at the bottom so headings do not affect the marker positions.
            targets = {}
            block = self.shape_view.document().lastBlock()
            for row in reversed(rows):
                prefix = '' if mode == 'Shape only' else f"{row[0][0]:>6}..{row[-1][0]:<6}  "
                if not block.isValid() or block.text() != prefix + ''.join(token for _, token in row):
                    targets = {}; break
                position = block.position() + len(prefix)
                for ident, token in row:
                    for _ in token:
                        targets[position] = ident
                        position += 1
                block = block.previous()
            self.shape_view.targets = targets
            self.shape_view.verticalScrollBar().setValue(scroll)
            self.shape_view.highlight_group(getattr(self, 'current_id', None), reveal=True)

        def select_shape_group(self, ident):
            state = self.owner.session.state
            if state['id'] != self.ident:
                self.footer.setText('Session changed; reopen this view.')
                return
            current = next((g for g in state['groups'] if g['id'] == ident), None)
            if (list(self.groups) != [g['id'] for g in state['groups']]
                    or current is None or payload_bytes(current) != self.fingerprints.get(ident)
                    or state['off'] != self.shape_snapshot['off']):
                self.reload()
            if ident not in self.nodes:
                self.footer.setText('That entry is no longer saved; shape refreshed.')
                return
            if not self.matches_kind(ident):
                self.kind.setCurrentIndex(0)
            query = self.search.text().casefold().strip()
            if query and query not in self.terms[ident] and query != str(ident):
                self.search.clear()
            node = self.nodes[ident]
            self.tree.clearSelection()
            self.tree.setCurrentItem(node)
            node.setSelected(True)
            self.tree.scrollToItem(node, QAbstractItemView.ScrollHint.PositionAtCenter)
            self.show_entry(node)

        def set_digit(self, field, active):
            self.draft[field] = active
            self.update_controls()

        def clear_draft(self):
            self.draft.clear()
            self.update_controls()

        def update_controls(self):
            allowed = not self.read_only and not self._deleting and not getattr(self.owner, 'busy', False)
            ready = allowed and bool(self.checked)
            for button in (self.add_text_button, *self.digit_buttons):
                button.setEnabled(allowed)
            self.name_button.setEnabled(ready)
            self.delete_button.setEnabled(ready)
            self.smaller_button.setEnabled(ready and not self.draft)
            self.swap_button.setEnabled(ready and not self.draft)
            self.reset_button.setEnabled(allowed and bool(self.draft))
            self.apply_button.setEnabled(ready and bool(self.draft))
            self.apply_button.setText(f'R: Apply to {len(self.checked)} checked')
            digits = ''.join(str(int(self.draft[k])) if k in self.draft else '-' for k in ('entry', 'command', 'output'))
            self.draft_label.setText(f'Draft: {digits}\n- = unchanged')

        def switch_checked(self, choice):
            ids = set(self.checked)
            expected = {n: self.fingerprints[n] for n in ids}
            if choice is None:
                edit = partial(self.owner.set_context_active, ids, self.draft.copy())
            else:
                edit = partial(self.owner.set_tool_fields, ids, choice)
            count = self.change_context(ids, partial(edit, expected=expected, expected_switches=self.shape_snapshot['off']))
            if count is not False:
                self.draft.clear()
                self.update_footer()
                self.footer.setText(f"{count} changed · " + self.footer.text())

        def name_checked(self):
            names = {self.groups[n].get('label', '') for n in self.checked}
            name, ok = QInputDialog.getText(self, "Name checked entries", "Name (leave blank to clear):",
                                            text=names.pop() if len(names) == 1 else '')
            if ok:
                self.change_context(self.checked, lambda: self.owner.name_entries(self.checked, name))

        def change_context(self, ids, action):
            if self.read_only or self._deleting or not ids or getattr(self.owner, 'busy', False):
                return False
            self._deleting = True
            focus = self.focusWidget()
            self.setEnabled(False)
            previous = self.owner.session.state
            try:
                if previous['id'] != self.ident:
                    raise ValueError('Session changed; reopen this view.')
                QApplication.processEvents(QEventLoop.ProcessEventsFlag.ExcludeUserInputEvents)
                changed = action()
                self.last_error = None
                if changed:
                    self.changed = True
                    self.reload()
                return changed
            except (Exception, KeyboardInterrupt) as error:
                if self.owner.session.state is not previous:
                    self.changed = True
                    self.reload()
                self.last_error = str(error) or 'Context change interrupted.'
                self.footer.setText(self.last_error)
                return False
            finally:
                self._deleting = False
                self.setEnabled(True)
                self.update_controls()
                if focus is not None:
                    focus.setFocus()


        def reload(self):
            current = self.tree.currentItem()
            anchor = current.data(0, Qt.ItemDataRole.UserRole) if current else None
            scroll = self.tree.verticalScrollBar().value()
            reading_scroll = self.reader.verticalScrollBar().value()
            with self.owner.session.state_lock:
                snapshot = copy.deepcopy(self.owner.session.state)
            groups = snapshot['groups']
            self.shape_snapshot = snapshot
            view = selected_view(snapshot)
            self.rows = context_sizes(snapshot, view)
            self.shape_sizes = history_sizes(snapshot, view)
            self.last_switch = {}
            for edit in snapshot.get('switch_edits', []):
                for direction in ('on', 'off'):
                    for n in edit[direction]:
                        self.last_switch[n] = direction.upper() + ' at ' + edit['at']
            self.render_shape()
            self.groups = {g['id']: g for g in groups}
            self.fingerprints = {g['id']: payload_bytes(g) for g in groups}
            self.positions = {g['id']: i for i, g in enumerate(groups)}
            self.item_delegate.maximum = max((r['content_bytes'] for r in self.rows.values()), default=0)
            self.parts, self.targets = {}, {}
            largest_field = 1
            for n, group in self.groups.items():
                sizes = self.rows[n]['field_bytes']
                sections = context_sections(group, with_targets=True)
                self.parts[n] = [row[:3] for row in sections]
                self.targets[n] = [row[3] for row in sections]
                largest_field = max(largest_field, max(sizes.values(), default=0))
            self.item_delegate.field_scale = math.log2(1 + largest_field / 128)
            self.terms = {n: (self.groups[n].get('label', '') + "\n" + "\n".join(t for _, t, _ in parts)).casefold()
                          for n, parts in self.parts.items()}
            self.checked.intersection_update(self.groups)
            self.populate(anchor, scroll)
            if anchor is not None and getattr(self, "current_id", None) == anchor:
                self.reader.verticalScrollBar().setValue(reading_scroll)

        def populate(self, anchor=None, scroll=None):
            current = self.tree.currentItem()
            highlighted = {i.data(0, Qt.ItemDataRole.UserRole) for i in self.tree.selectedItems()} if self.tree.topLevelItemCount() else None
            if anchor is None and current:
                anchor = current.data(0, Qt.ItemDataRole.UserRole)
            if scroll is None:
                scroll = self.tree.verticalScrollBar().value()
            ids = list(self.groups)
            order = self.order.currentIndex()
            if order in (1, 4):
                ids.reverse()
            if order == 2:
                ids.sort(key=lambda n: (not self.rows[n]['context_active'], -self.rows[n]['content_bytes']))
            elif order in (3, 4):
                time_rank = {n: rank for rank, n in enumerate(ids)}
                size_rank = {n: rank for rank, n in enumerate(sorted(
                    ids, key=lambda n: self.rows[n]['content_bytes'], reverse=True))}
                ids.sort(key=lambda n: (time_rank[n] + size_rank[n], size_rank[n]))
            self._updating = True; self.tree.blockSignals(True)
            self.tree.clear(); self.nodes = {}
            names = {"request": "Run", "human": "Human", "human-file": "Human", "peer": "Wire", "reference": "Loaded text", "gap": "Gap", "deletion": "Receipt"}
            label_counts = {}
            for n, group in self.groups.items():
                label = group.get('label')
                if label:
                    on, total = label_counts.get(label, (0, 0))
                    label_counts[label] = (on + int(self.rows[n]['context_active']), total + 1)
            for n in ids:
                g, r = self.groups[n], self.rows[n]
                kind = names.get(g['kind'], g['kind'])
                preview = context_reading_preview(g, self.parts[n])
                for field, badge in (('output_off', 'O:off'), ('command_off', 'C:off')):
                    if r[field]:
                        preview = badge + ' ' + preview
                label = g.get('label')
                if label:
                    on, total = label_counts[label]
                    kind = '* ' + kind
                    preview = f'[{label}: {on}/{total} ON] {preview}'
                stamp = (g.get('time') or '?')[:16].replace('T', ' ')
                item = QTreeWidgetItem(["", stamp, context_call_number(g), kind, f"{r['content_bytes']/1024:,.1f}", f"{r['reasoning_bytes']/1024:,.1f}", preview])
                item.setData(0, Qt.ItemDataRole.UserRole, n)
                item.setFlags(item.flags() | Qt.ItemFlag.ItemIsUserCheckable)
                item.setCheckState(0, Qt.CheckState.Checked if n in self.checked else Qt.CheckState.Unchecked)
                if not r['context_active']:
                    item.setText(3, kind + ' OFF')
                    for column in range(7):
                        item.setForeground(column, QColor('#888888'))
                self.tree.addTopLevelItem(item); self.nodes[n] = item
            self.tree.blockSignals(False); self._updating = False
            if anchor in self.nodes:
                self.tree.setCurrentItem(self.nodes[anchor])
            self.apply_filter()
            if highlighted is not None:
                for n, item in self.nodes.items():
                    item.setSelected(n in highlighted)
            self.tree.verticalScrollBar().setValue(scroll)

        def matches_kind(self, n):
            group = self.groups[n]
            kind = self.kind.currentText()
            if kind == 'All entries':
                return True
            if kind == 'Named':
                return bool(group.get('label'))
            kinds = {'Human': ('human', 'human-file'), 'Runs': ('request',), 'Wire': ('peer',),
                     'Loaded text': ('reference',), 'Deletion markers': ('gap', 'deletion')}
            return group['kind'] in kinds[kind]

        def apply_filter(self):
            query = self.search.text().casefold().strip()
            visible = []
            for n, item in self.nodes.items():
                show = (self.matches_kind(n) and (not query or query in self.terms[n] or query == str(n)))
                item.setHidden(not show)
                if show:
                    visible.append(item)
            current = self.tree.currentItem()
            if current is None or current.isHidden():
                self.tree.setCurrentItem(visible[0] if visible else None)
            self.show_entry(self.tree.currentItem())
            self.update_footer()

        def show_entry(self, item):
            if self._updating:
                return
            if item is None:
                self.current_id = None
                self.reader_key = None
                self.shape_view.highlight_group(None)
                self.reader.setPlainText("No matching entry.")
                self.reader.setExtraSelections([])
                return
            n = item.data(0, Qt.ItemDataRole.UserRole)
            same_entry = getattr(self, 'current_id', None) == n
            previous_cursor = self.reader.textCursor()
            anchor, position = previous_cursor.anchor(), previous_cursor.position()
            scroll = self.reader.verticalScrollBar().value(), self.reader.horizontalScrollBar().value()
            self.current_id = n
            self.shape_view.highlight_group(n, reveal=True)
            g, r = self.groups[n], self.rows[n]
            esc = lambda t: html.escape(str(t).encode('utf-8', 'replace').decode('utf-8'))
            query = self.search.text().strip().casefold()
            expanded = self.expanded.setdefault(n, {self.targets[n][i] or i for i, (_, text, folded) in enumerate(self.parts[n])
                                                       if text and folded})
            chunks = ["<style>body{font-family:sans-serif;font-size:11pt;} pre{white-space:pre-wrap;font-family:monospace;} .body{white-space:pre-wrap;} h3{margin-bottom:6px;} a{text-decoration:none;}</style>"]
            call = context_call_number(g)
            heading = f"Group {n}" + (f" · API {call}" if call else "")
            label = "Text" if r['context_active'] else "Text if ON"
            heading += f" · {label}: {r['content_bytes']:,} B ({r['content_bytes']/1024:,.1f} KiB) · Reasoning: {r['reasoning_bytes']/1024:,.1f} KiB"
            if not r['context_active']:
                heading += " · WHOLE ENTRY OFF"
            if n in self.last_switch:
                heading += " · Last recorded switch for this ID: " + self.last_switch[n]
            for field, size in r['field_bytes'].items():
                switch = 'OFF' if r[field.lower() + '_off'] else 'ON'
                heading += f" · {field} switch {switch} ({size:,} B saved)"
            if g.get('label'):
                heading += " · " + g['label']
            chunks.append(f"<p>{esc(heading)}</p>")
            for index, (title, text, folded) in enumerate(self.parts[n]):
                path = self.targets[n][index]
                editable = path is not None and not self.read_only
                image = path is not None and path[-1] == 'image_url'
                action = 'Remove image' if image else 'Edit'
                edit_link = f' <a href="edit:{index}">{action}</a>' if editable else ''
                field = title.partition(' · ')[0]
                if field in r['field_bytes'] and (not r['context_active'] or r[field.lower() + '_off']):
                    title = 'Text OFF in input · ' + title
                if not text and (not editable or image):
                    chunks.append(f"<p><i>{esc(title)}</i>{edit_link}</p>"); continue
                opened = not folded or (self.targets[n][index] or index) in expanded or (bool(query) and query in text.casefold())
                if folded:
                    chunks.append(f'<h3><a href="part:{index}">{"▾" if opened else "▸"} {esc(title)}</a>{edit_link}</h3>')
                else:
                    chunks.append(f"<h3>{esc(title)}{edit_link}</h3>")
                if opened:
                    tag = 'pre' if folded else 'div class="body"'
                    end = 'pre' if folded else 'div'
                    chunks.append(f'<{tag}>{esc(text)}</{end}>')
            self.reader.setHtml("\n".join(chunks))
            if same_entry:
                cursor = self.reader.textCursor()
                end = self.reader.document().characterCount() - 1
                cursor.setPosition(min(anchor, end))
                cursor.setPosition(min(position, end), QTextCursor.MoveMode.KeepAnchor)
                self.reader.setTextCursor(cursor)
                self.reader.verticalScrollBar().setValue(scroll[0])
                self.reader.horizontalScrollBar().setValue(scroll[1])
            key = (n, self.search.text())
            reveal = key != getattr(self, 'reader_key', None)
            self.reader_key = key
            match = QTextCursor()
            block = self.reader.document().begin().next()  # Skip the metadata line.
            searchable = bool(query) and query in self.terms[n]
            while searchable and block.isValid():
                text = block.text()
                start = text.casefold().find(query)
                if start >= 0 and not block.blockFormat().headingLevel():
                    # Case folding can change length. Qt measures positions in UTF-16 units.
                    indices = [i for i, char in enumerate(text) for _ in char.casefold()]
                    first, last = indices[start], indices[start + len(query) - 1] + 1
                    match = QTextCursor(block)
                    match.setPosition(block.position() + len(text[:first].encode('utf-16-le')) // 2)
                    match.setPosition(block.position() + len(text[:last].encode('utf-16-le')) // 2,
                                      QTextCursor.MoveMode.KeepAnchor)
                    break
                block = block.next()
            marks = []
            if not match.isNull():
                mark = QTextEdit.ExtraSelection(); mark.cursor = match
                mark.format.setBackground(self.reader.palette().highlight())
                mark.format.setForeground(self.reader.palette().highlightedText())
                marks.append(mark)
                if reveal:
                    previous = self.reader.textCursor()
                    self.reader.setTextCursor(match); self.reader.ensureCursorVisible()
                    scroll = self.reader.verticalScrollBar().value(), self.reader.horizontalScrollBar().value()
                    self.reader.setTextCursor(previous)
                    self.reader.verticalScrollBar().setValue(scroll[0])
                    self.reader.horizontalScrollBar().setValue(scroll[1])
            self.reader.setExtraSelections(marks)

        def edit_section(self, index):
            if self.read_only or self._deleting or getattr(self.owner, 'busy', False):
                return False
            n = getattr(self, 'current_id', None)
            if n not in self.targets or not 0 <= index < len(self.targets[n]):
                return False
            path = self.targets[n][index]
            if path is None:
                return False
            if path[-1] == 'image_url':
                answer = QMessageBox.question(self, "Remove image", f"Remove this stored image from group {n}?\n"
                    "The entry, result text and original file stay. A local Git checkpoint is required.",
                    QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.Cancel, QMessageBox.StandardButton.Cancel)
                return answer == QMessageBox.StandardButton.Yes and self.save_edit(index, None)
            text = editable_text(self.groups[n], path)
            dialog = QDialog(self); dialog.setWindowTitle(f"Edit group {n} · {self.parts[n][index][0]}")
            dialog.resize(min(1000, self.width()), min(700, self.height()))
            layout = QVBoxLayout(dialog)
            layout.addWidget(QLabel("Edit saved history. No command is executed. Original remains in Git."))
            editor = QPlainTextEdit(); editor.setPlainText(text); layout.addWidget(editor, 1)
            buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Save | QDialogButtonBox.StandardButton.Cancel)
            buttons.accepted.connect(dialog.accept); buttons.rejected.connect(dialog.reject)
            layout.addWidget(buttons)
            try:
                if dialog.exec() != QDialog.DialogCode.Accepted:
                    return False
                return self.save_edit(index, editor.toPlainText())
            finally:
                dialog.deleteLater()

        def save_edit(self, index, text):
            n = getattr(self, 'current_id', None)
            if n not in self.targets or not 0 <= index < len(self.targets[n]):
                return False
            path = self.targets[n][index]
            if path is None:
                return False
            return self.change_context([n], lambda: self.owner.edit_context(
                n, path, text, expected=self.fingerprints[n], expected_switches=self.shape_snapshot['off']))

        def toggle_section(self, url):
            value = url.toString()
            if value.startswith('edit:') and value[5:].isdigit():
                self.edit_section(int(value[5:])); return
            if not value.startswith('part:') or not value[5:].isdigit():
                return
            n = getattr(self, 'current_id', None); index = int(value[5:])
            if n not in self.parts or not 0 <= index < len(self.parts[n]):
                return
            opened = self.expanded.setdefault(n, set())
            key = self.targets[n][index] or index
            if key in opened: opened.remove(key)
            else: opened.add(key)
            scroll = self.reader.verticalScrollBar().value()
            self.show_entry(self.tree.currentItem())
            self.reader.verticalScrollBar().setValue(scroll)

        def check_changed(self, item, column):
            if self._updating or column != 0:
                return
            n = item.data(0, Qt.ItemDataRole.UserRole)
            if item.checkState(0) == Qt.CheckState.Checked: self.checked.add(n)
            else: self.checked.discard(n)
            self.update_footer()

        def set_checks(self, ids, checked):
            ids = set(ids) & self.nodes.keys()
            if checked: self.checked.update(ids)
            else: self.checked.difference_update(ids)
            self._updating = True
            try:
                for n in ids:
                    self.nodes[n].setCheckState(0, Qt.CheckState.Checked if checked else Qt.CheckState.Unchecked)
            finally:
                self._updating = False
            self.update_footer()

        def mark_selected(self, checked):
            ids = [item.data(0, Qt.ItemDataRole.UserRole) for item in self.tree.selectedItems()]
            self.set_checks(ids, checked)

        def clear_checks(self):
            self.set_checks(self.checked, False)

        def update_footer(self):
            self.shape_view.highlight_group(getattr(self, 'current_id', None))
            self.tree.viewport().update()
            hidden = sum(self.nodes[n].isHidden() for n in self.checked)
            size = sum(self.rows[n]['content_bytes'] for n in self.checked)
            message = f"{len(self.checked)} checked · Text if ON: {size:,} B ({size/1024:,.1f} KiB)"
            if hidden: message += f" · {hidden} outside this filter"
            pending = self.owner.session.state.get('context_changes', {})
            if pending.get('on') or pending.get('off'):
                message += f" · next call entry changes: {len(pending.get('on', []))} ON / {len(pending.get('off', []))} OFF"
            if self.changed: message += " · saved locally; sync on close"
            self.footer.setText(message)
            self.delete_button.setText(f"Delete checked ({len(self.checked)})")
            self.update_controls()

        def confirm_delete(self, ids):
            box = QMessageBox(self); box.setWindowTitle("Delete context entries")
            box.setTextFormat(Qt.TextFormat.PlainText)
            box.setText(f"Delete {len(ids)} checked entries from {self.name}?")
            kinds = {}
            for n in ids:
                k = self.groups[n]['kind']; kinds[k] = kinds.get(k, 0) + 1
            box.setInformativeText(", ".join(f"{k}: {v}" for k, v in kinds.items()) +
                "\nWhole entries are removed, including their commands and results.\nA local Git checkpoint is kept before deletion.")
            box.setDetailedText("\n".join(f"Group {n}: {context_reading_preview(self.groups[n],self.parts[n])}" for n in ids))
            box.setStandardButtons(QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.Cancel)
            box.button(QMessageBox.StandardButton.Yes).setText("Delete")
            box.setDefaultButton(QMessageBox.StandardButton.Cancel)
            return box.exec() == QMessageBox.StandardButton.Yes

        def delete_checked(self, confirm=True):
            if self.read_only or self._deleting or not self.checked:
                return False
            ids = sorted(self.checked, key=self.positions.get)
            if confirm and not self.confirm_delete(ids):
                return False
            current = {g['id']: g for g in self.owner.session.state['groups']}
            if (self.owner.session.state['id'] != self.ident or getattr(self.owner, 'busy', False)
                    or self.owner.session.state['off'] != self.shape_snapshot['off']
                    or any(n not in current or payload_bytes(current[n]) != self.fingerprints[n] for n in ids)):
                self.last_error = "Context changed. Refresh and check the entries again."
                self.footer.setText(self.last_error)
                return False
            before_groups = payload_bytes(self.owner.session.state['groups'])
            self._deleting = True; self.setEnabled(False)
            self.footer.setText("Saving local checkpoint and deleting selection…")
            QApplication.processEvents(QEventLoop.ProcessEventsFlag.ExcludeUserInputEvents)
            try:
                self.owner.delete(ids, push=False, expected_switches=self.shape_snapshot['off'])
                self.changed = True
                self.checked.clear()
                self.reload()
                return True
            except (Exception, KeyboardInterrupt) as error:
                # Deletion can reach disk before Git fails. Sync that change on close.
                after_groups = self.owner.session.state['groups']
                mutated = payload_bytes(after_groups) != before_groups
                self.changed = self.changed or mutated
                after = {g['id']: g for g in after_groups}
                # A deletion marker can reuse the ID of the deleted entry.
                self.checked = {n for n in self.checked if n in after and
                                payload_bytes(after[n]) == self.fingerprints.get(n)}
                self.last_error = str(error) or "Deletion interrupted. Inspect the selection before trying again."
                if mutated:
                    self.last_error += " Saved context changed; final recording/sync is still due on close."
                self.reload()
                self.footer.setText(self.last_error)
                return False
            finally:
                self._deleting = False; self.setEnabled(True)
                self.delete_button.setEnabled(bool(self.checked) and not self.read_only)

        def done(self, result):
            self.owner._context_place = {'shape_open': self.shape_toggle.isChecked(),
                                         'shape_mode': self.shape_mode.currentText(),
                                         'shape_height': self.vertical_splitter.sizes()[0] if self.shape_toggle.isChecked() else self.shape_height,
                                         'expanded': {n: set(parts) for n, parts in self.expanded.items()
                                                      if n in self.groups}}
            super().done(result)
    return ContextWindow()


def open_context_window(owner):
    """Save edits as they happen and sync when the window closes."""
    if input_application(owner) is None:
        print("No graphical display or PyQt6; showing the text context table.")
        return owner.show_context()
    window = make_context_window(owner)
    try:
        window.exec()
    finally:
        if window.changed:
            owner.record_git("context window closed", push=True, already_saved=True)
        window.deleteLater()


def pulse_socket_path(state_path):
    root = Path('/tmp') / f'inventionlab-control-{os.getuid()}'
    token = hashlib.sha256(str(Path(state_path).resolve()).encode()).hexdigest()[:24]
    return root / (token + '.sock')


class PulseControl:
    """Queue messages and one pending run. The console writes the session."""
    def __init__(self, session):
        self.session = session
        self.path = pulse_socket_path(session.state_path)
        self.info = dict(session_id=session.state['id'], session_path=str(session.state_path.resolve()),
                         name=session.path.name, pid=os.getpid(), model=session.config['model'],
                         effort=session.config['effort'], tier=session.config.get('service_tier', 'default'),
                         calls=session.state['calls'], cwd=session.state['cwd'])
        self.lock = threading.Lock()
        self.instance = os.urandom(16).hex()
        self.generation = 0
        self.pending = self.running = self.last = None
        self.messages = []
        self.seen = {}  # Duplicate detection lasts until this console closes.
        self.pausing = self.closed = False
        self.holding = self.waiting = False
        self.reader, self.writer = socket.socketpair()
        self.reader.setblocking(False)
        self.writer.setblocking(False)
        self.listener = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        try:
            self.path.parent.mkdir(mode=0o700, exist_ok=True)
            st = self.path.parent.lstat()
            if not stat.S_ISDIR(st.st_mode) or st.st_uid != os.getuid() or st.st_mode & 0o077:
                raise ValueError('Control directory must be your private directory: ' + str(self.path.parent))
            if os.path.lexists(self.path):
                st = self.path.lstat()
                if not stat.S_ISSOCK(st.st_mode) or st.st_uid != os.getuid():
                    raise ValueError('Unexpected control path: ' + str(self.path))
                probe = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
                try:
                    probe.settimeout(.5)
                    probe.connect(str(self.path))
                except ConnectionRefusedError:
                    self.path.unlink()  # The socket refused the connection and we hold the session lock.
                else:
                    raise ValueError('This control endpoint is already listening')
                finally:
                    probe.close()
            self.listener.bind(str(self.path))
            self.bound_inode = self.path.stat().st_ino
            self.path.chmod(0o600)
            self.listener.listen(8)
            self.listener.settimeout(.25)
            self.thread = threading.Thread(target=self.serve, daemon=True, name='human-pulse-control')
            self.thread.start()
        except BaseException:
            if hasattr(self, 'bound_inode'):
                try:
                    if self.path.lstat().st_ino == self.bound_inode:
                        self.path.unlink()
                except FileNotFoundError:
                    pass
            self.listener.close()
            self.reader.close()
            self.writer.close()
            raise

    def signal(self):
        try:
            self.writer.send(b'x')
        except (BlockingIOError, OSError):
            pass

    def idle_guard(self):
        """The caller must hold self.lock."""
        return dict(instance=self.instance, generation=self.generation, calls=self.info['calls'])

    def handle(self, request):
        if not isinstance(request, dict) or request.get('session_id') != self.info['session_id']:
            return {'ok': False, 'error': 'Session ID mismatch'}
        with self.lock:
            op = request.get('op')
            if op == 'status':
                self.info.update(calls=self.session.state['calls'], cwd=self.session.state['cwd'],
                                 model=self.session.config['model'], effort=self.session.config['effort'],
                                 tier=self.session.config.get('service_tier', 'default'))
                return dict(self.info, ok=True, state='pausing' if self.pausing else
                            ('held' if self.holding and (self.waiting or self.running is None) else
                             'holding' if self.holding else 'running' if self.running else 'ready'),
                            running=self.running, queued=self.pending, last=self.last,
                            guarded_pulse_version=1, hold_version=1,
                            accepts_pulses=True, idle_guard=self.idle_guard())
            if self.closed:
                return {'ok': False, 'error': 'Remote control is closing'}
            if op == 'text':
                kind, text = request.get('kind'), request.get('text')
                if kind not in ('human', 'peer') or not isinstance(text, str) or not text.strip():
                    return {'ok': False, 'error': 'Expected human/peer kind and nonempty text'}
                self.messages.append((kind, text))
                self.generation += 1
                self.signal()
                return {'ok': True, 'state': 'queued in memory'}
            if op in ('hold', 'resume'):
                if self.pausing:
                    return {'ok': False, 'error': 'Batch is ending; start another run first'}
                holding = op == 'hold'
                if self.holding != holding:
                    self.holding = holding
                    self.generation += 1
                self.signal()
                return {'ok': True, 'holding': holding,
                        'note': 'hold before the next call; current work finishes' if holding else
                                'continue remaining calls; no new allocation'}
            if op == 'cancel':
                previous, self.pending = self.pending, None
                if previous is not None:
                    self.generation += 1
                return {'ok': True, 'cancelled': previous, 'running_unchanged': True}
            if op == 'pause':
                self.pausing = self.running is not None
                previous, self.pending = self.pending, None
                self.generation += 1
                self.signal()
                return {'ok': True, 'cancelled': previous,
                        'pause': 'after current model call and its command finish'}
            if op not in ('pulse', 'pulse_if_idle'):
                return {'ok': False, 'error': 'Use text, status, pulse, pulse_if_idle, hold, resume, cancel or pause'}
            count, ident = request.get('count'), request.get('request_id')
            if type(count) is not int or count <= 0 or not isinstance(ident, str) or not re.fullmatch(r'[0-9a-f]{32}', ident):
                return {'ok': False, 'error': 'Expected positive integer count and a request ID'}
            guard = request.get('guard') if op == 'pulse_if_idle' else None
            if op == 'pulse_if_idle' and (
                    not isinstance(guard, dict) or set(guard) != {'instance', 'generation', 'calls'}
                    or not isinstance(guard['instance'], str)
                    or not re.fullmatch(r'[0-9a-f]{32}', guard['instance'])
                    or any(type(guard[k]) is not int or guard[k] < 0 for k in ('generation', 'calls'))):
                return {'ok': False, 'error': 'Expected the idle guard from status'}
            if ident in self.seen:
                prior = self.seen[ident]
                if prior['count'] != count or prior.get('guard') != guard:
                    return {'ok': False, 'error': 'Request ID reused with different count or guard'}
                return dict(ok=True, duplicate=True, request=prior)
            # Keep the lock between checking for idle and queuing the run.
            if op == 'pulse_if_idle' and (
                    self.pausing or self.holding or self.running is not None or self.pending is not None
                    or guard != self.idle_guard()):
                return {'ok': False, 'error': 'Idle guard changed or console is busy; no batch accepted'}
            if self.pausing:
                return {'ok': False, 'error': 'Current batch is ending; wait for it to finish'}
            if self.pending is not None:
                return {'ok': False, 'error': 'One batch is already queued; cancel it first', 'queued': self.pending}
            job = {'request_id': ident, 'count': count, 'received_at': now()}
            if guard is not None:
                job['guard'] = dict(guard)
            self.pending = job
            self.seen[ident] = job
            self.generation += 1
            self.signal()
            return dict(ok=True, duplicate=False, request=job, state='queued',
                        after_current_batch=self.running is not None)

    def serve(self):
        while not self.closed:
            try:
                client, _ = self.listener.accept()
            except socket.timeout:
                continue
            except OSError:
                return
            with client:
                try:
                    client.settimeout(1)
                    # Only the same Unix user may control this console.
                    _, uid, _ = struct.unpack('3i', client.getsockopt(socket.SOL_SOCKET, socket.SO_PEERCRED, 12))
                    if uid != os.getuid():
                        raise ValueError('Wrong local user')
                    with client.makefile('rb') as stream:
                        raw = stream.readline()
                    if not raw.endswith(b'\n'):
                        raise ValueError('Invalid control packet')
                    reply = self.handle(json.loads(raw))
                    client.sendall((json.dumps(reply, ensure_ascii=False) + '\n').encode())
                except (OSError, ValueError, TypeError, RecursionError, struct.error) as error:
                    try:
                        client.sendall((json.dumps({'ok': False, 'error': str(error)}) + '\n').encode())
                    except OSError:
                        pass

    def take(self):
        with self.lock:
            if self.pausing or self.closed or self.holding or self.pending is None:
                return None
            job, self.pending = self.pending, None
            self.running = dict(job, pulse=0)
            self.generation += 1
            return job

    def before_call(self, receive=None):
        """Wait while held without using a call."""
        announced = False
        try:
            while True:
                if receive is not None:
                    receive()
                with self.lock:
                    if self.pausing or self.closed:
                        return False
                    self.waiting = self.holding
                    if not self.holding:
                        if announced:
                            print('RESUMED — remaining calls continue.', flush=True)
                        return True
                if not announced:
                    print('HELD — no API calls. Send your message, then resume the run.', flush=True)
                    announced = True
                select.select([self.reader], [], [], .1)
                try:
                    self.reader.recv(4096)
                except BlockingIOError:
                    pass
        finally:
            with self.lock:
                self.waiting = False

    def progress(self, pulse, calls):
        with self.lock:
            self.info['calls'] = calls
            if self.running:
                self.running = dict(self.running, pulse=pulse)

    def finish(self, calls, attempted, outcome):
        with self.lock:
            self.info['calls'] = calls
            self.last = dict(self.running or {}, calls_attempted=attempted, outcome=outcome)
            self.running = None
            self.pausing = False
            self.generation += 1
        if self.pending is not None:
            self.signal()

    def close(self):
        with self.lock:
            self.closed = True
            pending, self.pending = self.pending, None
            self.generation += 1
        self.signal()
        self.thread.join(timeout=1.5)
        self.listener.close()
        self.reader.close()
        self.writer.close()
        try:
            if self.path.lstat().st_ino == self.bound_inode:
                self.path.unlink()
        except FileNotFoundError:
            pass
        if pending:
            print(f"Cancelled queued batch {pending['request_id']}; console control closed.", flush=True)


class App:
    def __init__(self, session):
        self.session = session
        self.api = API(session.config["api_timeout"])
        self.busy = self.pause = False
        self.pulse_total = 1
        self.endpoint = PulseControl(session)
        self.last_reply = "No reply yet in this console."
        self.token_status = "Input tokens: waiting…"

    def interrupt(self, signum, frame):
        if not self.busy or self.pause:
            raise KeyboardInterrupt
        self.pause = True
        print("\nPause requested; Ctrl-C again interrupts the current operation.", flush=True)

    def control(self, mode, remaining, stamp=None):
        s = self.session
        return input_message(HUD_TEMPLATE.format(
            agent_id=s.state["id"], mode="text" if mode == "CHAT" else mode.lower(),
            response="text" if mode == "CHAT" else "bash tool or text",
            task="reply" if mode == "CHAT" else "execute a ∈ A_OBSERVE ∪ A_ACT",
            action_number="-" if mode == "CHAT" else f"{self.pulse_total - remaining + 1}/{self.pulse_total}",
            actions_remaining_after_this=0 if mode == "CHAT" else remaining - 1,
            model=s.config["model"], effort=s.config["effort"],
            host=platform.node(), os=platform.system(), arch=platform.machine(),
            cwd=s.state["cwd"], session=str(s.path), timestamp=stamp or now(),
        ) + "\nTo view an image, make Bash output only its absolute PNG, JPEG or WebP path. Images stay through Bash calls until a completed reply without a tool call; saved copies remain.", "developer")

    @with_state_lock
    def body(self, mode="CHAT", remaining=1):
        c = self.session.config
        state = self.session.state
        history = self.session.context()
        stamp = now()
        status = interaction_gap_items(state)
        status.append(input_message(response_gap_text(state, stamp), "developer"))
        status += input_shape_items(state, stamp)
        status += recent_switch_items(state)
        status.append(self.control(mode, remaining, stamp))
        return {
            "model": c["model"], "input": history, "tools": [BASH_TOOL],
            "instructions": "\n".join(visible_text(item) for item in status),
            "tool_choice": "none" if mode == "CHAT" else "auto",
            "parallel_tool_calls": False,
            "reasoning": {"effort": c["effort"], "context": c["reasoning_context"]},
            "store": False, "truncation": "disabled", "service_tier": c["service_tier"],
            "max_output_tokens": c["max_output_tokens"],
            "prompt_cache_key": self.session.state["cache_key"],
            **({"prompt_cache_options": {"mode": "explicit", "ttl": "30m"}}
               if c["cache_mode"] != "default" else {}),
        }

    def count_input(self, body):
        size = len(payload_bytes(dict(body, stream=True)))
        if size > self.session.config["active_input_bytes"]:
            raise ValueError(f"Request is {size:,} bytes; active_input_bytes limit is {self.session.config['active_input_bytes']:,} bytes (not tokens). Use F6 for context or app.settings(...).")
        total = self.api.count(body)
        self.token_status = f"Input tokens: {total:,} (request)"
        return total

    def watch_input_tokens(self, closed):
        counter = API(timeout=20)
        previous = counted = None
        while not closed.wait(.5):
            with self.session.state_lock:
                if self.busy or self.endpoint.running is not None or self.session.state.get("pending"):
                    continue
                saved = self.session.state_path.stat().st_mtime_ns
                if saved != previous:
                    previous = saved
                    self.token_status = "Input tokens: updating…"
                    continue  # Wait for a pause in edits before counting.
                if saved == counted:
                    continue
                body = self.body()
            self.token_status = "Input tokens: counting…"
            try:
                counter.key = self.api.key
                total = counter.count(body)
                text = f"Input tokens: {total:,} (saved text)"
            except (APIError, OSError, ValueError) as error:
                text = f"Input tokens: unavailable — {str(error).splitlines()[0][:80]}"
            with self.session.state_lock:
                counted = saved
                if (not closed.is_set() and not self.busy and self.endpoint.running is None
                        and self.session.state_path.stat().st_mtime_ns == saved):
                    self.token_status = text

    def preflight(self, body):
        s, c = self.session, self.session.config
        n = self.count_input(body)
        if n > c["active_input_tokens"] or n + c["max_output_tokens"] > c["context_window"]:
            raise ValueError(f"Input is {n:,} tokens; configured context limit reached. Use F6 for context or app.settings(...).")
        if self.pause:
            return None
        print(terminal_style("94") + f"Input {n:,} tokens; tier={c['service_tier']}." + terminal_style("0"), flush=True)
        return n

    def command(self, script, group):
        s, c = self.session, self.session.config
        print(terminal_style("38;2;180;190;240") + "\n$ " + script + terminal_style("0"), flush=True)
        started = time.monotonic()
        with TemporaryDirectory() as temp:
            cwd_file = Path(temp) / "cwd"
            environment = {k: v for k, v in os.environ.items() if not k.startswith("OPENAI_")}
            environment["CWD_FILE"] = str(cwd_file)
            script = "trap '{ pwd -P > \"$CWD_FILE\"; } 2>/dev/null' EXIT\n" + script
            process = subprocess.Popen(
                ["bash", "-c", script], cwd=s.state["cwd"], stdin=subprocess.DEVNULL,
                stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                env=environment,
                start_new_session=True,
            )
            interrupted = timed_out = False
            try:
                raw, _ = process.communicate(timeout=c["bash_timeout"])
                code = process.returncode
            except (subprocess.TimeoutExpired, KeyboardInterrupt) as error:
                interrupted = isinstance(error, KeyboardInterrupt)
                timed_out = not interrupted
                try:
                    os.killpg(process.pid, signal.SIGKILL)
                except ProcessLookupError:
                    pass
                raw, _ = process.communicate()
                code = 130 if interrupted else 124
            finally:
                if cwd_file.exists():
                    try:
                        saved = cwd_file.read_bytes().decode("utf-8").removesuffix("\n")
                    except UnicodeDecodeError:
                        saved = ""
                        print("[cwd unchanged: directory name is not UTF-8.]", flush=True)
                    if saved and Path(saved).is_dir():
                        with s.state_lock:
                            s.state["cwd"] = saved
                            s.save()
        projected = re.sub(
            rb"data:image/[A-Za-z0-9.+-]+;base64,[A-Za-z0-9+/]+={0,2}",
            b"[inline image omitted; original in this group's raw_output]", raw)
        clipped = len(projected) > c["observation_bytes"]
        if clipped:
            projected = projected[:c["observation_bytes"]]
        text = projected.decode("utf-8", errors="replace")
        if projected != raw:
            with s.state_lock:
                group["raw_output"] = raw.decode("utf-8", errors="replace")
        if clipped:
            text += (f"\n[Output clipped. Full text: {s.state_path}, "
                     f"group {group['id']}, raw_output.]")
        result = {"recorded_at": now(), "exit": code, "timed_out": timed_out, "interrupted": interrupted,
                  "seconds": time.monotonic() - started, "output": text}
        print(terminal_style("38;2;150;170;190") + text + terminal_style("0"), end="" if text.endswith("\n") else "\n")
        print(terminal_style("94") + f"[exit {code}; {result['seconds']:.3f}s]" + terminal_style("0"), flush=True)
        return result


    def record_git(self, event, group=None, push=False, required=False, force=False, *, already_saved=False):
        """Commit this session and its graph. A failed push leaves the local commit intact."""
        s = self.session
        env = dict(os.environ, GIT_TERMINAL_PROMPT="0")
        for key in ("GIT_DIR", "GIT_WORK_TREE", "GIT_INDEX_FILE", "GIT_COMMON_DIR"):
            env.pop(key, None)

        def git(cwd, *args, missing_ok=False):
            proc = subprocess.Popen(
                ["git", "--literal-pathspecs", "-C", str(cwd), *args],
                stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                env=env, text=True, encoding="utf-8", errors="replace", start_new_session=True)
            try:
                out, err = proc.communicate(timeout=60)
            except (subprocess.TimeoutExpired, KeyboardInterrupt):
                try:
                    os.killpg(proc.pid, signal.SIGKILL)
                except ProcessLookupError:
                    pass
                proc.communicate()
                raise
            if proc.returncode:
                if missing_ok:
                    return ""
                raise RuntimeError((err or out).strip() or f"git {args[0]} exited {proc.returncode}")
            return out.rstrip("\n")

        local_ok, stage = False, "GIT"
        try:
            with s.state_lock:
                if not already_saved:
                    s.save()
                # Bash may be working in a different repository.
                root = Path(git(s.path, "rev-parse", "--show-toplevel")).resolve()
                relative = s.state_path.resolve().relative_to(root).as_posix()
                paths = [relative]
                if (s.path / "context_edges.tsv").exists():
                    paths.append((s.path / "context_edges.tsv").relative_to(root).as_posix())
                common = (root / git(root, "rev-parse", "--git-common-dir")).resolve()
                # Knight consoles share this lock for local commits, not for pushes.
                with (common / "console-record.lock").open("a") as lock:
                    fcntl.flock(lock.fileno(), fcntl.LOCK_EX)
                    branch = git(root, "symbolic-ref", "--quiet", "HEAD")
                    expected = {p: git(root, "hash-object", "--no-filters", "--", p) for p in paths}
                    previous = {p: git(root, "rev-parse", "--verify", "HEAD:" + p, missing_ok=True) for p in paths}
                    detail = f"{event} | after-call {s.state['calls']}"
                    if group is not None:
                        flags = ",".join(group_flags(group)) or "text"
                        detail = (f"{event} call {group.get('call', '?')} group {group['id']}"
                                  f" | api={group.get('status', 'unreturned')} {flags}")
                    subject = f"{s.path.name} {s.state['id']} | {detail}"
                    body = (f"Session: {relative}\nSession-ID: {s.state['id']}\n"
                            f"Event: {event}\nCall counter: {s.state['calls']}\n"
                            f"Model: {s.config['model']}\nEffort: {s.config['effort']}\n")
                    if group is not None:
                        body += f"Group: {group['id']}\n"
                    if expected != previous or force:
                        git(root, "add", "-f", "--", *paths)
                        git(root, "commit", "--only", "--allow-empty", "--cleanup=verbatim",
                            "-m", subject[:180], "-m", body, "--", *paths)
                    head = git(root, "rev-parse", "HEAD")
                    if any(git(root, "rev-parse", head + ":" + p) != value for p, value in expected.items()):
                        raise RuntimeError("Committed session or graph differs from saved bytes; check Git filters/hooks.")
                    if git(root, "symbolic-ref", "--quiet", "HEAD") != branch:
                        raise RuntimeError("Branch changed during recording; no automatic push attempted.")
                    local_ok = True
            verb = "committed" if expected != previous or force else "already recorded"
            print(terminal_style("94") + f"GIT  {head[:12]} | {verb} | {detail}" + terminal_style("0"), flush=True)
            if push and event != "manual" and not s.config.get("auto_push", True):
                print(terminal_style("94") + "SYNC push skipped; auto_push off; local commit retained" + terminal_style("0"), flush=True)
                return True
            if push:
                stage = "SYNC"
                upstream = git(root, "for-each-ref",
                    "--format=%(upstream:remotename)%00%(upstream:remoteref)", branch).split("\0")
                if (len(upstream) != 2 or not upstream[0] or upstream[0] == "."
                        or not upstream[1].startswith("refs/heads/")):
                    raise RuntimeError("No remote upstream for this branch; set its upstream, then app.record_git('manual', push=True).")
                remote, ref = upstream
                print(terminal_style("94") + f"SYNC {head[:12]} -> {remote}/{ref.removeprefix('refs/heads/')} ..." + terminal_style("0"), flush=True)
                # Another console may have moved HEAD. Push the commit we recorded.
                git(root, "push", "--porcelain", "--no-follow-tags", "--recurse-submodules=no",
                    "--", remote, f"{head}:{ref}")
                print(terminal_style("94") + f"SYNC pushed through {head[:12]}" + terminal_style("0"), flush=True)
            return True
        except (OSError, ValueError, RuntimeError, subprocess.SubprocessError, KeyboardInterrupt) as error:
            reason = "interrupted" if isinstance(error, KeyboardInterrupt) else str(error)
            state = "PUSH NOT CONFIRMED; local commit retained" if local_ok else "RECORDING NOT CONFIRMED"
            print(terminal_style("1;38;2;255;112;112") + f"{stage} {state}\n{reason}" + terminal_style("0"), flush=True)
            if required and not local_ok:
                raise ValueError("Deletion cancelled: pre-deletion Git recording failed; groups unchanged.") from None
            if isinstance(error, KeyboardInterrupt):
                raise
            return False

    def one(self, mode="CHAT", remaining=1):
        session = self.session
        self.receive_text()
        self.busy, self.pause = True, False
        group = None
        try:
            with session.state_lock:
                settings = dict(session.config)
                session.receive_wire()
                body = self.body(mode, remaining)
                input_groups = tuple(session.input_groups)
                image_calls = [item["call_id"] for item in body["input"]
                               if item.get("type") == "function_call_output"
                               and isinstance(item.get("output"), list)
                               and any(part.get("type") == "input_image" for part in item["output"])]
                selection = context_selection(session.state)
                last_interaction_at = session.state.get("last_interaction_at")
                # Messages arriving during token counting belong after this response.
                response_position = len(session.state["groups"])
                reserved_group = session._new_group("request", [], mode)
            try:
                counted = self.preflight(body)
                if counted is None or self.pause:
                    return False
                with session.state_lock:
                    session.state["groups"].insert(response_position, reserved_group)
                    group = reserved_group
                    session.state["calls"] += 1
                    number = session.state["calls"]
                    group.update(call=number, mode=mode, model=settings["model"],
                                 effort=settings["effort"], input_counted=counted,
                                 requested_service_tier=body["service_tier"])
                    session.state["pending"] = {"stage": "api", "group": group["id"]}
                    session.save()
            finally:
                if group is None:
                    with session.state_lock:
                        # A later message may already have a saved ID. Never renumber it.
                        if session.state["next_group_id"] == reserved_group["id"] + 1:
                            session.state["next_group_id"] = reserved_group["id"]
            print(terminal_style("94") + f"\n[{session.state['id']} api {number}; {'text' if mode == 'CHAT' else mode.lower()}; {settings['model']}; {settings['effort']}]" + terminal_style("0"), flush=True)
            started = time.monotonic()
            with (session.path / "context_edges.tsv").open("a", encoding="utf-8") as graph:
                if graph.tell() == 0:
                    graph.write("source_entry\ttarget_entry\n")
                for source_id in input_groups:
                    graph.write(f"{source_id}\t{group['id']}\n")
            with session.state_lock:
                previous = session.state
                session.state = dict(previous, previous_context=dict(selection, call=number))
                try:
                    session.save()
                except BaseException:
                    session.state = previous
                    raise
            final = self.api.generate(body)
            with session.state_lock:
                received_at = now()
                if session.state.get("last_interaction_at") == last_interaction_at:
                    session.state.pop("pending_input_gap_seconds", None)
                session.state["last_response_at"] = received_at
                elapsed = time.monotonic() - started
                group.update(response_id=final.get("id"), status=final.get("status"),
                             usage=final.get("usage"), api_seconds=elapsed, service_tier=final.get("service_tier"))
                if "input_transformations" in final:
                    group["input_transformations"] = final["input_transformations"]
                output = final.get("output", [])
                complete = final.get("status") == "completed"
                tools = [i for i in output if i.get("type") == "function_call"] if complete else []
                tier_receipt = (f"tier requested={body['service_tier']} "
                                f"served={final.get('service_tier') or '?'}")
                group["received_at"] = received_at
                if complete:
                    group["items"].extend(output)
                    if image_calls and not tools:
                        session.state["viewed_images"] = sorted(set(session.state.get("viewed_images", [])) | set(image_calls))
                else:
                    group["partial_output"] = without_reasoning(output)
                    message = "[Previous response incomplete or failed; no commands executed. Partial output is saved in this group.]\n"
                    message += json.dumps({key: final.get(key) for key in ("status", "error", "incomplete_details")}, ensure_ascii=False)
                    group["items"].append(input_message(message))
                    print(message, flush=True)
                session.state["pending"] = {"stage": "response", "group": group["id"]}
                session.save()
            text = "\n".join(visible_text(item) for item in output if item.get("type") == "message")
            if text:
                self.last_reply = f"[Reply from API {number}]\n{text}"
                separator = "─ assistant ".ljust(shutil.get_terminal_size().columns, "─")
                print(terminal_style("90") + f"\n{separator}\n" + terminal_style("97") + text + terminal_style("0"), flush=True)
            usage = final.get("usage") or {}
            details = usage.get("input_tokens_details") or {}
            speeds = []
            for key in ("input_tokens", "output_tokens"):
                tokens = usage.get(key)
                speeds.append(f"{tokens / elapsed:,.1f}" if type(tokens) is int and tokens >= 0 and elapsed > 0 else "?")
            print(terminal_style("94") + f"[input={usage.get('input_tokens', '?')} output={usage.get('output_tokens', '?')}; "
                  f"cached={details.get('cached_tokens', '?')} cache_write={details.get('cache_write_tokens', '?')}; "
                  f"{elapsed:.1f}s; avg input={speeds[0]} output={speeds[1]} tokens/s; {tier_receipt}]" + terminal_style("0"))
            print(terminal_style("94") + reasoning_report(body, final) + terminal_style("0"), flush=True)
            permitted = complete and mode == "PULSE" and len(tools) == 1 and tools[0].get("name") == "bash"
            keep_going = complete
            for tool in tools:
                result = "NOT EXECUTED: not a single permitted Bash call in a completed PULSE response."
                if permitted and not self.pause:
                    try:
                        arguments = json.loads(tool["arguments"])
                        script = arguments["command"]
                        if set(arguments) != {"command"} or not isinstance(script, str) or not script.strip():
                            raise ValueError("Expected one nonempty command string")
                    except (ValueError, KeyError, TypeError) as error:
                        result = f"NOT EXECUTED: invalid command arguments: {error}"
                        keep_going = False
                    else:
                        with session.state_lock:
                            session.state["pending"] = {"stage": "command", "group": group["id"]}
                            session.save()
                        outcome = self.command(script, group)
                        result = command_output(outcome)
                        keep_going = not outcome["interrupted"] and not outcome["timed_out"]
                else:
                    keep_going = False
                    if self.pause:
                        result = "NOT EXECUTED: human paused the batch."
                with session.state_lock:
                    group["items"].append({"type": "function_call_output",
                                           "call_id": tool["call_id"], "output": result})
                    session.save()
            with session.state_lock:
                session.state["pending"] = None
                session.save()
            # A text reply uses one call without ending the run.
            return keep_going and not self.pause
        except (APIError, ValueError, OSError, EOFError, KeyboardInterrupt) as error:
            message = "Interrupted locally" if isinstance(error, KeyboardInterrupt) else str(error)
            text = f"{message}\nback in text; no automatic retry."
            print("\n" + text)
            with session.state_lock:
                if group is None:
                    group = session.group("notice", [])
                group["error"] = message
                group["items"].append(input_message(text))
                session.recover_pending()
                session.save()
            return False
        finally:
            self.busy = self.pause = False
            self.record_git("text" if mode == "CHAT" else mode.lower(), group=group, push=mode == "CHAT")
            self.receive_text()

    @with_state_lock
    def receive_text(self):
        endpoint = self.endpoint
        while True:
            with endpoint.lock:
                if not endpoint.messages:
                    return
                kind, text = endpoint.messages[0]
            display = self.receive(text, kind)
            with endpoint.lock:
                del endpoint.messages[0]
            if display:
                print(display, flush=True)

    @with_state_lock
    def receive(self, text, kind="human"):
        if not text.strip():
            return
        s = self.session
        previous = s.state
        staged = dict(previous, groups=list(previous["groups"]))
        s.state = staged
        content = f"[Human message {now()}]\n{text}" if kind.startswith("human") else text
        try:
            group = s.group(kind, [input_message(content)])
        except BaseException:
            if s.state is staged:
                s.state = previous
            raise
        colour = "38;2;230;196;120" if kind.startswith("human") else "38;2;110;195;180"
        return terminal_style(colour) + f"\n[{kind} · group {group['id']}]\n{text}" + terminal_style("0")

    def say(self, text, kind="human"):
        display = self.receive(text, kind)
        if display:
            print(display, flush=True)


    def load(self, path, human=False):
        path = path.expanduser().resolve(strict=True)
        text = path.read_text(encoding="utf-8")
        if "\x00" in text:
            raise ValueError("Text files only")
        if human:
            self.say(text, "human-file")
        else:
            self.session.group("reference", [input_message(f"[Reference loaded {now()}: {path}]\n{text}")], str(path))
        print(f"Added {len(text):,} characters; no request yet.")

    @with_state_lock
    def show_context(self, json_output=False):
        rows = context_rows(self.session.state)
        if json_output:
            print(json.dumps(rows, ensure_ascii=False, indent=2))
            return
        def field_size(row, name):
            if name not in row["field_bytes"]:
                return "-"
            suffix = " off" if row[name.lower() + "_off"] else ""
            return f"{row['field_bytes'][name]:,}{suffix}"

        print("   ID kind           time         call     text B       cmd B       out B  reasoning     record        raw flags            preview")
        for row in rows:
            timestamp = (row["time"] or "?")[:16].replace("T", " ")
            call = "-" if row["call"] is None else str(row["call"])
            flags = ",".join(row["flags"]) or "-"
            print(f"{row['id']:5d} {row['kind'][:14]:14s} {timestamp:16s} "
                  f"{call:>5s} {row['content_bytes']:10,d} {field_size(row, 'Command'):>11} {field_size(row, 'Output'):>11} "
                  f"{row['reasoning_bytes']:10,d} {row['record_bytes']:10,d} {row['raw_output_bytes']:10,d} {flags:16s} {row['preview']}")
        print("text B=UTF-8 text if whole entry ON; cmd/out=saved field bytes (off excluded from text B). "
              "reasoning=outgoing reasoning JSON; record=saved group JSON; raw=archived output. All bytes, not tokens.")

    def _edit_targets(self, ids, expected=None, expected_switches=None):
        s = self.session
        if self.busy or s.state.get('pending'):
            raise ValueError("Wait for the current call to finish")
        selected = set(ids)
        groups = {g['id']: g for g in s.state['groups']}
        if not selected or not selected <= groups.keys():
            raise ValueError("Choose existing entries")
        if expected_switches is not None and expected_switches != s.state['off']:
            raise ValueError("Context switches changed; refresh")
        if expected is not None and any(expected.get(n) != payload_bytes(groups[n]) for n in selected):
            raise ValueError("Context changed; refresh")
        return selected, groups

    @with_state_lock
    def set_context_active(self, ids, active, expected=None, expected_switches=None, push=False, field="Whole entry"):
        selected, groups = self._edit_targets(ids, expected, expected_switches)
        off = off_by_field(self.session.state)
        if isinstance(active, dict):
            if field != 'Whole entry' or not active.keys() <= {'entry', 'command', 'output'}:
                raise ValueError("Use entry, command or output keys instead of field")
            changes = active
            label = 'context set' if 'entry' in changes else 'tool fields set'
        else:
            if field not in ('Whole entry', 'Command', 'Output'):
                raise ValueError("Choose Whole entry, Command or Output")
            key = 'entry' if field == 'Whole entry' else field.lower()
            changes = {key: active}
            label = 'context' if key == 'entry' else field
            label += (' on' if active else ' off') if type(active) is bool else ' set'
        targets = None
        for key, value in changes.items():
            hidden = off[key]
            eligible = selected
            if key != 'entry':
                eligible = {n for n in selected if n in hidden or
                            (value is not True and any(switchable_paths(groups[n], key.title())))}
            if type(value) is bool:
                on = eligible if value else set()
            elif isinstance(value, set):
                on = eligible & value
            else:
                raise ValueError("Use True, False or a set of IDs")
            hidden.update(eligible - on)
            hidden.difference_update(on)
            if not isinstance(active, dict):
                targets = eligible
        count = self._save_switches(off, label, push, targets=targets)
        return bool(count) if type(active) is bool else count

    @with_state_lock
    def set_tool_fields(self, ids, choice, *, enable=False, expected=None, expected_switches=None, push=False):
        """Set both text switches. With enable=True, also turn on the whole entry."""
        if choice not in ("Command", "Output", "Swap", "Smaller") or type(enable) is not bool:
            raise ValueError("Choose Command, Output, Swap or Smaller and a boolean enable")
        selected, groups = self._edit_targets(ids, expected, expected_switches)
        off = off_by_field(self.session.state)
        for n in sorted(selected):
            group = groups[n]
            if group['kind'] != 'request':
                continue
            if not any(switchable_paths(group, 'Command')) or not any(switchable_paths(group, 'Output')):
                continue
            keep = choice
            if choice == 'Smaller':
                sizes = entry_measure(group, off)["field_bytes"]
                if not min(sizes.values()) or sizes['Command'] == sizes['Output']:
                    continue
                keep = min(sizes, key=sizes.get)
            if choice == 'Swap':
                hide_command, hide_output = n in off['output'], n in off['command']
            else:
                hide_command, hide_output = keep == 'Output', keep == 'Command'
            for field, hide in (('command', hide_command), ('output', hide_output)):
                if hide:
                    off[field].add(n)
                else:
                    off[field].discard(n)
            if enable:
                off['entry'].discard(n)
        action = 'tool fields ' + choice + (' + ON' if enable else '')
        return self._save_switches(off, action, push)

    def _save_switches(self, off, action, push, *, targets=None):
        previous = self.session.state
        before = off_by_field(previous)
        old_off, new_off = before['entry'], off['entry']
        whole = old_off ^ new_off
        fields = (before['command'] ^ off['command']) | (before['output'] ^ off['output'])
        changed = whole | fields
        if not changed:
            return 0
        ids = changed if targets is None else targets
        event = action + ' ' + compact_group_ids(sorted(ids))
        state = dict(previous, off={field: sorted(ids) for field, ids in off.items()})
        if whole:
            self.record_git('before ' + event, required=True, already_saved=True)
            update_context_changes(state, previous)
            activity = dict(previous.get('context_activity', {}))
            baseline = previous.get('previous_context', {}).get('activity', {})
            stamp = now()
            if activity.get('actions', 0) == baseline.get('actions', 0):
                activity['first'] = stamp
            activity.update(actions=activity.get('actions', 0) + 1,
                            switches=activity.get('switches', 0) + len(whole), latest=stamp)
            state['context_activity'] = activity
            edit = {'at': stamp, 'on': sorted(old_off - new_off), 'off': sorted(new_off - old_off)}
            state['switch_edits'] = previous.get('switch_edits', []) + [edit]
            note_interaction(state)
        self._save_context_change(state, event, push)
        return len(changed)

    @with_state_lock
    def name_entries(self, ids, name):
        selected, groups = self._edit_targets(ids)
        name = name.strip()
        changed = [n for n in selected if groups[n].get('label') != (name or None)]
        if not changed:
            return False
        for n in changed:
            group = groups[n].copy()
            if name:
                group['label'] = name
            else:
                group.pop('label', None)
            groups[n] = group
        state = dict(self.session.state, groups=list(groups.values()))
        self._save_context_change(state, 'name entries')
        return True

    def _save_context_change(self, state, event, push=False):
        s = self.session
        previous = s.state
        s.state = state
        try:
            s.save()
        except BaseException:
            s.state = previous
            raise
        if not self.record_git(event, push=push, already_saved=True):
            raise ValueError("Memory change saved; Git recording/sync is still due")

    @with_state_lock
    def edit_context(self, group_id, path, text, expected=None, push=False, *, expected_switches=None):
        """Save a local Git checkpoint before changing text or removing an image."""
        s = self.session
        if getattr(self, "busy", False):
            raise ValueError("Wait for the current call to finish")
        if expected_switches is not None and expected_switches != s.state['off']:
            raise ValueError("Context switches changed; refresh")
        index = next((i for i, g in enumerate(s.state['groups']) if g['id'] == group_id), None)
        if index is None:
            raise ValueError("This entry no longer exists; refresh")
        group = s.state['groups'][index]
        original = payload_bytes(group)
        if expected is not None and original != expected:
            raise ValueError("Context changed; refresh before editing")
        path = tuple(path)
        targets = {p: title for title, _, _, p in context_sections(group, with_targets=True) if p is not None}
        if path not in targets:
            raise ValueError("Choose an editable text section")
        if path[-1] == 'image_url':
            if text is not None:
                raise ValueError("Use Remove image for this section")
            replacement = replace_path_text(group, path[:-1], {"type": "input_text", "text": IMAGE_REMOVED})
            label = "Image removed"
        else:
            if not isinstance(text, str) or "\x00" in text:
                raise ValueError("Choose editable text")
            if editable_text(group, path) == text:
                return False
            replacement = replace_path_text(group, path, text)
            label = targets[path].split(" · ")[0]
        if not self.record_git(f"before edit group {group_id}", required=True):
            raise ValueError("Pre-edit Git recording failed; text unchanged")
        if payload_bytes(s.state['groups'][index]) != original:
            raise ValueError("Context changed while checkpointing; refresh")
        stamp = now()
        replacement['human_edits'] = [row for row in replacement.get('human_edits', [])
                                      if row.get('path') != list(path)]
        replacement['human_edits'].append({'path': list(path), 'at': stamp, 'label': label})
        previous = s.state
        groups = list(previous['groups']); groups[index] = replacement
        s.state = dict(previous, groups=groups)
        note_interaction(s.state, stamp)
        try:
            s.save()
        except BaseException:
            s.state = previous
            raise
        if not self.record_git(f"after edit group {group_id}", push=push):
            raise ValueError("Edited text is saved; final Git recording is still due")
        return True


    @with_state_lock
    def delete(self, ids, *, push=True, expected_switches=None):
        s = self.session
        if expected_switches is not None and expected_switches != s.state['off']:
            raise ValueError("Context switches changed; refresh")
        groups = s.state["groups"]
        selected = set(ids)
        if not selected or not selected <= {g["id"] for g in groups}:
            raise ValueError("Use entry IDs from the context window")
        self.record_git("before delete " + " ".join(map(str, ids)), required=True)
        replacement = delete_in_place(groups, selected, now(), s.state["calls"], s.state["off"]["entry"])
        previous = s.state
        s.state = dict(previous, groups=replacement)
        if 'context_changes' in previous:
            s.state['context_changes'] = {key: [n for n in values if n not in selected]
                                          for key, values in previous['context_changes'].items()}
        s.state['off'] = {key: [n for n in ids if n not in selected]
                          for key, ids in previous['off'].items()}
        try:
            s.save()
        except BaseException:
            s.state = previous
            raise
        print("Deleted selection:", ", ".join(map(str, ids)))
        print("Content gaps remain in place; adjacent gaps/old receipts compacted. See open_context_window(app).")
        self.record_git("after delete " + " ".join(map(str, ids)), push=push)

    def status(self):
        s, c = self.session, self.session.config
        print(f"{s.path.name} | {s.state['id']} | {c['model']} | {c['effort']} | calls:{s.state['calls']} | tier:{c['service_tier']}\n"
              f"{s.state_path}")

    @with_state_lock
    def settings(self, key, value):
        config = dict(self.session.config)
        if key not in DEFAULTS:
            raise ValueError("Unknown setting; see session.config")
        old = config[key]
        if type(old) is int:
            value = int(value)
        if key == "service_tier":
            value = value.lower()
            value = "fast" if value == "priority" else value
        config[key] = value
        validate_settings(config)
        self.session.state["settings"] = config
        self.session.save()
        self.api.timeout = config["api_timeout"]
        print(f"{key} = {value}")

    def run_pulses(self, count, job=None):
        if type(count) is not int or count <= 0:
            raise ValueError("Use a positive call count")
        endpoint = self.endpoint
        self.pulse_total = count
        before = self.session.state['calls']
        if job is None:
            with endpoint.lock:
                endpoint.running = dict(count=count, pulse=0, request_id='local')
        suffix = '' if job is None else f" | human-control {job['request_id']}"
        completed = False
        try:
            self.record_git(f"start run {count}" + suffix, push=True, force=True)
            for left in range(count, 0, -1):
                endpoint.progress(count-left, self.session.state['calls'])
                if not endpoint.before_call(self.receive_text):
                    break
                endpoint.progress(count-left+1, self.session.state['calls'])
                if not self.one("PULSE", left):
                    break
            else:
                completed = True
        finally:
            endpoint.finish(self.session.state['calls'], self.session.state['calls']-before,
                            'finished' if completed else 'paused/error')
            self.record_git(f"end run {count}" + suffix, push=True)
        print("\nBatch finished.")
        return completed

    def service(self):
        self.receive_text()
        job = self.endpoint.take()
        if job is None:
            return
        try:
            self.run_pulses(job['count'], job=job)
        except (ValueError, OSError, APIError) as error:
            print("Error:", error)

    def close(self):
        try:
            self.endpoint.close()
            self.receive_text()
            self.record_git("quit", push=True)
        finally:
            self.session.close()


    def repl(self):
        from code import InteractiveConsole
        from prompt_toolkit import PromptSession
        from prompt_toolkit.key_binding import KeyBindings
        from prompt_toolkit.buffer import Buffer
        from prompt_toolkit.document import Document
        from prompt_toolkit.filters import Condition, has_focus, is_done
        from prompt_toolkit.layout import HSplit, Window, ConditionalContainer, ScrollablePane
        from prompt_toolkit.layout.controls import BufferControl, FormattedTextControl
        from prompt_toolkit.layout.screen import Char
        from prompt_toolkit.layout.processors import BeforeInput
        from prompt_toolkit.patch_stdout import patch_stdout
        # Ask for the key first so two threads never read stdin at once.
        if not self.api.key:
            if not sys.stdin.isatty():
                raise APIError("Export OPENAI_API_KEY before opening the console")
            self.api.key = getpass.getpass("OpenAI API key (not saved): ").strip()
            if not self.api.key:
                raise APIError("No API key supplied")
        actions = queue.Queue()
        closed, working = threading.Event(), threading.Event()
        python = InteractiveConsole(dict(globals(), app=self, session=self.session))

        def read_input():
            bindings = KeyBindings()
            python_mode = False
            @bindings.add('f6')
            def context(event):
                actions.put(partial(open_context_window, self))
            @bindings.add('f7')
            def load_files(event):
                actions.put(partial(load_context_files, self))
            @bindings.add('f8')
            def toggle_python(event):
                nonlocal python_mode
                python_mode = not python_mode
                event.app.invalidate()
            calls = Buffer(document=Document('10'), multiline=False)
            @bindings.add('f3')
            def reply(event):
                actions.put(self.one)
            @bindings.add('f5')
            def show_last_reply(event):
                heading, newline, text = self.last_reply.partition("\n")
                print(terminal_style("38;2;255;112;112") + "\n" + heading + terminal_style("97") + newline + text + terminal_style("0"), flush=True)
            @bindings.add('pageup')
            @bindings.add('pagedown')
            def scroll_reply(event):
                direction = -1 if event.key_sequence[0].key == 'pageup' else 1
                reply_pane.vertical_scroll = max(0, reply_pane.vertical_scroll + direction * max(1, reply_height() - 1))
            @bindings.add('f4')
            def run(event):
                try:
                    count = int(calls.text)
                    if count <= 0:
                        raise ValueError
                except ValueError:
                    print('Calls must be a positive integer.', flush=True)
                    event.app.layout.focus(calls)
                    return
                actions.put(partial(self.run_pulses, count))
            @bindings.add('tab')
            def switch_field(event):
                event.app.layout.focus(prompt.default_buffer if event.app.layout.has_focus(calls) else calls)
            @bindings.add('enter', filter=has_focus(calls))
            def finish_count(event):
                event.app.layout.focus(prompt.default_buffer)
            voice_process = voice_thread = None
            recording = False

            def collect_voice(process):
                nonlocal voice_process, recording
                transcript = []
                try:
                    with process.stdout, process.stderr:
                        streams = [process.stdout, process.stderr]
                        while streams:
                            for stream in select.select(streams, [], [])[0]:
                                line = stream.readline()
                                if not line:
                                    streams.remove(stream)
                                elif stream is process.stdout:
                                    transcript.append(line)
                                else:
                                    print(line, end="", flush=True)
                    if process.wait() == 0 and not closed.is_set():
                        text = "".join(transcript).rstrip("\n")
                        if text.strip():
                            with self.endpoint.lock:
                                self.endpoint.messages.append(("human", text))
                            self.endpoint.signal()
                finally:
                    process.stdin.close()
                    recording = False
                    voice_process = None

            def finish_voice():
                nonlocal recording
                recording = False
                process = voice_process
                if process is not None:
                    try:
                        process.stdin.write("\n")
                        process.stdin.flush()
                    except (BrokenPipeError, ValueError):
                        pass

            @bindings.add('enter', filter=Condition(lambda: recording), eager=True)
            def finish_recording(event):
                finish_voice()

            @bindings.add('f2')
            def voice(event):
                nonlocal voice_process, voice_thread, recording
                if recording:
                    finish_voice()
                elif voice_process is None:
                    try:
                        voice_process = subprocess.Popen(
                            [sys.executable, '-u', '-B', str(Path(__file__).resolve().parent / 'tools/voice.py')],
                            stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                            text=True, start_new_session=True,
                            env=dict(os.environ, OPENAI_API_KEY=self.api.key))
                    except OSError as error:
                        print(f"Voice: {error}", flush=True)
                        return
                    recording = True
                    voice_thread = threading.Thread(target=collect_voice, args=(voice_process,), name='knight-voice')
                    voice_thread.start()
            prompt = PromptSession(key_bindings=bindings)
            prompt.layout.current_window.style = "fg:#e6c478"
            count_control = BufferControl(calls, input_processors=[BeforeInput('Next calls: ')])
            def reply_text():
                heading, newline, text = self.last_reply.partition("\n")
                return [("fg:#ff7070", heading), ("", newline + text)]

            def reply_rows():
                width = max(1, prompt.app.output.get_size().columns - 1)
                rows, column = 1, 0
                for char in self.last_reply:
                    if char == "\n":
                        rows += 1
                        column = 0
                    else:
                        cells = Char(char).width
                        if column + cells > width:
                            rows += 1
                            column = 0
                        column += cells
                return rows

            reply_window = Window(FormattedTextControl(reply_text), height=reply_rows,
                                  wrap_lines=True, style="fg:ansiwhite")

            def reply_height():
                size = prompt.app.output.get_size()
                return min(max(1, size.rows // 3), reply_rows())

            reply_pane = ScrollablePane(reply_window, height=reply_height,
                                       keep_cursor_visible=False, keep_focused_window_visible=False, display_arrows=False)
            shown_reply = self.last_reply

            def refresh_reply(app):
                nonlocal shown_reply
                if shown_reply != self.last_reply:
                    shown_reply = self.last_reply
                    reply_pane.vertical_scroll = 0
                reply_pane.max_available_height = reply_rows()
                reply_pane.vertical_scroll = min(reply_pane.vertical_scroll, max(0, reply_pane.max_available_height - reply_height()))

            prompt.app.before_render += refresh_reply
            def reply_hint():
                above = "More above · PgUp" if reply_pane.vertical_scroll else ""
                below = "More below · PgDn" if reply_pane.vertical_scroll + reply_height() < reply_rows() else ""
                return " | ".join(part for part in (above, below) if part)

            hint = ConditionalContainer(Window(FormattedTextControl(reply_hint), height=1,
                                              style="fg:#ff7070"), filter=Condition(lambda: bool(reply_hint())))
            pinned_reply = ConditionalContainer(HSplit([reply_pane, hint]), filter=~is_done)
            token_line = Window(FormattedTextControl(lambda: self.token_status), height=1, style="fg:#e6c478")
            prompt.layout.container = HSplit([pinned_reply, token_line, Window(count_control, height=1, style="fg:#ff7070"), prompt.layout.container])

            def toolbar():
                state = 'working' if working.is_set() else 'ready'
                with self.endpoint.lock:
                    run = self.endpoint.running
                    progress = f"Run {run['pulse']}/{run['count']}" if run else state
                mode = "Recording; Enter finishes" if recording else "Transcribing" if voice_process is not None else "Python" if python_mode else "Text"
                return f"{self.session.path.name} / {self.session.state['id']} | {mode} | {progress} | waiting: {actions.qsize()} | F2 mic | Tab calls | F3 reply | F4 run | F5 Show last reply | F6 context | F7 Add files | F8 Python"

            def wake(context):
                while not context.input_is_ready():
                    ready, _, _ = select.select([context.fileno(), self.endpoint.reader], [], [], .1)
                    if closed.is_set() or self.endpoint.reader in ready:
                        if self.endpoint.reader in ready:
                            try:
                                self.endpoint.reader.recv(4096)
                            except BlockingIOError:
                                pass
                        prompt.app.exit(result=None)
                        return

            draft = ""
            with patch_stdout(raw=True):
                try:
                    while not closed.is_set():
                        try:
                            line = prompt.prompt("\n... " if python_mode and python.buffer else "\n>>> " if python_mode else "\ntext:", inputhook=wake, default=draft,
                                                 bottom_toolbar=toolbar, refresh_interval=.2,
                                                 handle_sigint=False)
                            if line is None:
                                draft = prompt.default_buffer.text
                                self.receive_text()
                                continue
                            draft = ""
                            if python_mode:
                                actions.put(partial(python.push, line))
                            elif line.strip():
                                self.say(line)
                        except EOFError:
                            break
                        except KeyboardInterrupt:
                            if working.is_set():
                                os.kill(os.getpid(), signal.SIGINT)
                            else:
                                if python_mode:
                                    actions.put(python.resetbuffer)
                                print("Input cancelled.", flush=True)
                        except (ValueError, OSError, APIError) as error:
                            print("Error:", error, flush=True)
                finally:
                    closed.set()
                    self.pause = True
                    self.endpoint.handle({'session_id': self.session.state['id'], 'op': 'pause'})
                    process = voice_process
                    if process is not None and process.poll() is None:
                        try:
                            process.send_signal(signal.SIGINT)
                        except ProcessLookupError:
                            pass
                    if voice_thread is not None:
                        voice_thread.join()

        self.status()
        print("F2 records; Enter finishes. F3 replies. Tab edits Calls; F4 runs them. F5 Show last reply; PgUp/PgDn scroll the pinned reply. F6 context; F7 Add files; F8 Python (app/session); Ctrl-D closes.", flush=True)
        threading.Thread(target=self.watch_input_tokens, args=(closed,),
                         name='knight-token-count', daemon=True).start()
        reader = threading.Thread(target=read_input, name='knight-terminal')
        reader.start()
        try:
            while not closed.is_set():
                try:
                    working.set()
                    self.service()
                    working.clear()
                    try:
                        action = actions.get(timeout=.1)
                    except queue.Empty:
                        continue
                    if not closed.is_set():
                        working.set()
                        action()
                except KeyboardInterrupt:
                    print("Operation interrupted.", flush=True)
                except (ValueError, OSError, APIError) as error:
                    print("Error:", error, flush=True)
                finally:
                    working.clear()
        finally:
            closed.set()
            self.endpoint.signal()
            reader.join()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--session", default=None, help="Saved name; omit for a new random name")
    parser.add_argument("--list", action="store_true", help="List saved sessions")
    args = parser.parse_args()
    root = Path(os.environ.get("KNIGHT_HOME", str(Path.home() / ".local/share/knight"))).expanduser() / "sessions"
    if args.list:
        for path in sorted(root.glob("*/session.json")):
            print(path.parent.name)
        return
    name = args.session if args.session is not None else uuid4().hex[:8]
    if not re.fullmatch(r"[A-Za-z0-9_-]+", name):
        parser.error("Use letters, digits, underscores or hyphens for the session name")
    os.umask(0o077)
    session = Session(root / name)
    app = App(session)
    previous = signal.signal(signal.SIGINT, app.interrupt)
    try:
        app.repl()
    finally:
        signal.signal(signal.SIGINT, previous)
        app.close()


if __name__ == "__main__":
    try:
        main()
    except (ValueError, RuntimeError, OSError) as error:
        print(f"knight: {error}", file=sys.stderr)
        sys.exit(1)
