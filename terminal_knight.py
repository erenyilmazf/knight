#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-3.0-only
# Copyright (C) 2026 Eren Yilmaz
"""Terminal Knight: standard-library Python console, hand compaction, Bash and optional Git.

Use --session NAME to open or create a log. Use --list to see log names."""

import argparse
import base64
from datetime import datetime
import fcntl
import getpass
import json
import os
import platform
from functools import wraps
from itertools import groupby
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
MODEL_ENTRY = "model_response"
NO_RESPONSE = "no_response_recorded"
API_ROOT = "https://api.openai.com/v1"
DEFAULTS = {
    "input_shape": False,
    "input_switch_stats": False,
    "input_markers": True,
    "input_switch_notices": True,
    "git_enabled": True,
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
agent_id:{agent_id} | wrapper:{wrapper}
mode:{mode}
allowed_model_output:{response}
A_OBSERVE := {{a | a is a read-only Bash command}}
A_ACT := {{a | a is a state-changing Bash command}}
task:{task}
pulse_in_run:{action_number}
pulses_left_after_this:{actions_remaining_after_this}
model:{model}
effort:{effort}
host:{host} | os:{os} | arch:{arch}
cwd:{cwd}
log_directory:{log_directory}
========================================"""
BASH_TOOL = {
    "type": "function", "name": "bash",
    "description": "Run a Bash command",
    "strict": True,
    "parameters": {"type": "object", "properties": {"command": {"type": "string"}},
                   "required": ["command"], "additionalProperties": False},
}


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


def make_text_message(text, role="user"):
    return {"type": "message", "role": role, "content": [{"type": "input_text", "text": text}]}


VOICE_MODEL = "gpt-6.3-astra"
VOICE_DIR = Path.home() / ".local/state/knight/voice"
VOICE_TYPES = {".wav": "audio/wav", ".ogg": "audio/ogg", ".mp3": "audio/mpeg",
               ".m4a": "audio/mp4", ".webm": "audio/webm"}
VOICE_PROMPT = "Start with [Transcript] and the speaker's exact words, then respond."


def voice_path(name):
    if not re.fullmatch(r"[a-f0-9]{32}\.[a-z0-9]+", name) or Path(name).suffix not in VOICE_TYPES:
        raise ValueError("Invalid recording name")
    return VOICE_DIR / name


def read_voice(path):
    path = Path(path).expanduser()
    suffix = path.suffix.lower()
    if suffix not in VOICE_TYPES or not path.is_file() or not 0 < path.stat().st_size < 37 * 1024**2:
        raise ValueError("Choose a nonempty WAV, Ogg, MP3, M4A or WebM under 37 MiB")
    return suffix, path.read_bytes()


def has_voice(item):
    parts = item.get('content')
    return isinstance(parts, list) and any(p.get('type') == 'input_audio' for p in parts)


def audio_part(suffix, data):
    encoded = base64.b64encode(data).decode('ascii')
    return {"type": "input_audio", "audio_url": f"data:{VOICE_TYPES[suffix]};base64,{encoded}"}


def format_bash_result(outcome):
    """Return JSON and, for a single image path with exit code 0, the image."""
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


def bash_result_text(output):
    return output[0]["text"] if isinstance(output, list) else output


def visible_text(item):
    if item.get("type") == "function_call":
        return f"[proposed {item.get('name')}] {item.get('arguments', '')}"
    if item.get("type") == "function_call_output":
        return f"[Command result {item.get('call_id')}]\n{bash_result_text(item.get('output', ''))}"
    if item.get("type") == "reasoning":
        return "[Reasoning data]"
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
    for key in ("input_shape", "input_switch_stats", "input_markers", "input_switch_notices", "git_enabled", "auto_push"):
        if type(config.get(key, DEFAULTS[key])) is not bool:
            raise ValueError(f"{key} must be a boolean")
    if not isinstance(config["model"], str) or not config["model"].strip():
        raise ValueError("Missing model name")


class APIError(RuntimeError):
    pass


class NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        raise APIError(f"Unexpected API redirect ({code}); Knight did not forward the input")


class API:
    def __init__(self, timeout=1800):
        self.timeout = timeout
        self.key = os.environ.get("OPENAI_API_KEY", "")
        self.opener = urllib.request.build_opener(NoRedirect())

    def require_key(self):
        if self.key:
            return
        if not sys.stdin.isatty():
            raise APIError("Export OPENAI_API_KEY before using the API")
        self.key = getpass.getpass("OpenAI API key (not saved): ").strip()
        if not self.key:
            raise APIError("No API key supplied")

    def post_to_openai(self, endpoint, payload):
        self.require_key()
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
            if endpoint == "/responses":
                self.sent_at = now()
            return self.opener.open(request, timeout=self.timeout)
        except urllib.error.HTTPError as error:
            detail = error.read().decode("utf-8", "replace")
            if 'data:audio/' in detail:
                detail = 'OpenAI rejected audio; omitted the echoed recording.'
            # Retrying could charge twice.
            raise APIError(f"HTTP {error.code}: {detail}") from None
        except (urllib.error.URLError, TimeoutError) as error:
            raise APIError(str(error)) from None

    def count_input_tokens(self, body):
        allowed = {"model", "input", "instructions", "tools", "tool_choice", "parallel_tool_calls",
                   "reasoning", "truncation"}
        with self.post_to_openai("/responses/input_tokens", {k: v for k, v in body.items() if k in allowed}) as response:
            result = json.load(response)
        value = result.get("input_tokens")
        if type(value) is not int or value < 0:
            raise APIError("Token-count endpoint returned no valid input_tokens")
        return value

    def send_input_and_read_response(self, body):
        """Return the API response whether or not it was streamed."""
        with self.post_to_openai("/responses", dict(body, stream=True)) as response:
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


def add_cache_breakpoints(items):
    for item in items:
        content = item.get("content")
        if not isinstance(content, list):
            continue
        for part in content:
            if isinstance(part, dict) and part.get("type") == "input_text":
                part["prompt_cache_breakpoint"] = {"mode": "explicit"}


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


def parse_timestamp(stamp):
    """Ignore timestamps without a time zone."""
    if not isinstance(stamp, str):
        return None
    try:
        result = datetime.fromisoformat(stamp.replace("Z", "+00:00"))
        return result if result.utcoffset() is not None else None
    except (ValueError, TypeError, OverflowError):
        return None


def off_by_field(state):
    return {field: set(ids) for field, ids in state['attributes']['off'].items()}


def entry_eco(entry, off):
    n = entry["id"]
    types = {item.get("type") for item in entry["items"]}
    enabled = int(n not in off["entry"])
    command = int(n not in off["command"]) if "function_call" in types else "-"
    output = int(n not in off["output"]) if "function_call_output" in types else "-"
    return f"{enabled}{command}{output}"


def hidden_entry_ids(state):
    hidden = set(state['attributes']['off']['entry'])
    return {g['id'] for g in state['entries'] if g['id'] in hidden}


def entry_ids_and_switches(state):
    entries, markers = [], []
    for entry in state['entries']:
        ids = entries if marker_rows(entry) is None else markers
        ids.append(entry['id'])
    return {'entries': entries, 'markers': markers, 'off': sorted(hidden_entry_ids(state)),
            'activity': dict(state.get('context_activity', {}))}


def compare_entry_ids_and_switches(previous, current):
    old_entries, entries = set(previous['entries']), set(current['entries'])
    shared = (old_entries & entries) | (set(previous['markers']) & set(current['markers']))
    was_off, now_off = set(previous['off']), set(current['off'])
    return {'on': sorted(shared & (was_off - now_off)),
            'off': sorted(shared & (now_off - was_off)),
            'new': len(entries - old_entries), 'deleted': len(old_entries - entries)}


def record_switches_for_next_input(state, previous=None):
    last_input = state.get('previous_context')
    if last_input is not None:
        changes = compare_entry_ids_and_switches(last_input, entry_ids_and_switches(state))
        on, off = changes['on'], changes['off']
    else:
        # Before the first model input, use the switches before this edit.
        if previous is None and 'context_changes' not in state:
            return
        ids = {g['id'] for g in state['entries']}
        hidden = hidden_entry_ids(state)
        pending = state.get('context_changes', {})
        on = set(pending.get('on', [])) & (ids - hidden)
        off = set(pending.get('off', [])) & hidden
        if previous is not None:
            was_hidden = hidden_entry_ids(previous) & ids
            on |= was_hidden - hidden
            off |= hidden - was_hidden
    if on or off:
        state['context_changes'] = {'on': sorted(on), 'off': sorted(off)}
    else:
        state.pop('context_changes', None)


def apply_switch_edits(state, edits):
    """Build a new selection without changing the log. Keep the time of each whole-entry edit."""
    off = off_by_field(state)
    events = []
    for stamp, delta in edits:
        whole = delta.get('entry')
        if whole:
            events.append({'at': stamp, 'on': sorted(whole & off['entry']), 'off': sorted(whole - off['entry'])})
        for field, ids in delta.items():
            off[field] ^= ids
    updated = {field: sorted(ids) for field, ids in off.items()}
    result = dict(state, attributes=dict(state['attributes'], off=updated))
    if events:
        activity = dict(state.get('context_activity', {}))
        baseline = state.get('previous_context', {}).get('activity', {})
        if activity.get('actions', 0) == baseline.get('actions', 0):
            activity['first'] = events[0]['at']
        activity['actions'] = activity.get('actions', 0) + len(events)
        activity['switches'] = activity.get('switches', 0) + sum(len(e['on']) + len(e['off']) for e in events)
        activity['latest'] = events[-1]['at']
        result['context_activity'] = activity
        result['switch_edits'] = state.get('switch_edits', []) + events
        record_switches_for_next_input(result, state)
    return result


def recent_switch_notices(state):
    changes = state.get('context_changes', {})
    off = hidden_entry_ids(state)
    restored = set(changes.get('on', [])) - off
    notices = []
    entries, markers = [], []
    if restored:
        for entry in state['entries']:
            if entry['id'] in restored:
                target = markers if marker_rows(entry) else entries
                target.append(entry['id'])
    for ids, one, many in [(entries, 'Entry', 'Entries'), (markers, 'Deletion marker', 'Deletion markers')]:
        if ids:
            notices.append(f"[{one if len(ids) == 1 else many} switched ON:{compact_entry_ids(ids)}]")
    hidden = set(changes.get('off', [])) & off
    if hidden:
        notices.append(f"[Entries or deletion markers switched OFF:{len(hidden)}]")
    return notices


def make_off_markers(entries, hidden_ids):
    markers = {}
    for hidden, neighbours in groupby(entries, lambda entry: entry['id'] in hidden_ids):
        if hidden:
            ids = [g['id'] for g in neighbours]
            word = 'Entry' if len(ids) == 1 else 'Entries'
            markers[ids[0]] = make_text_message(f"{word} OFF:{compact_entry_ids(ids, ',')}", "developer")
    return markers


def compact_json(value):
    return json.dumps(value, ensure_ascii=False, separators=(",", ":"))


def compact_timestamp(stamp):
    """ISO 8601 basic format. Keep the sign of the UTC offset."""
    if not parse_timestamp(stamp) or "T" not in stamp:
        return stamp
    date, clock = stamp.split("T", 1)
    return date.replace("-", "") + "T" + clock.replace(":", "")


def compact_user_text(entry, text):
    kind = entry["kind"]
    heading = entry_heading(entry)
    if kind.startswith("human") and text.startswith("[Human message "):
        stamp, end, message = text.removeprefix("[Human message ").partition("]\n")
        short = compact_timestamp(stamp)
        if end and short != stamp:
            return f"[{heading}:{short}]\n{message}"
    if kind == "peer":
        try:
            records, opening, closing = parse_editable_json(text)
        except ValueError:
            pass
        else:
            if opening and isinstance(records, list):
                text = opening + compact_json(records) + closing
    return f"[{heading}]\n{text}"


def compact_bash_result(text):
    """Format Knight's metadata, not the command's stdout."""
    try:
        result = json.loads(text)
    except (TypeError, ValueError):
        return text
    if isinstance(result, dict) and "exit" in result and "output" in result and isinstance(result.get("seconds"), float):
        result["seconds"] = round(result["seconds"], 3)
        if "recorded_at" in result:
            result["recorded_at"] = compact_timestamp(result["recorded_at"])
        return compact_json(result)
    return text


def prepare_entry_for_model(entry, off):
    text = deletion_text(entry)
    if text is not None:
        return [make_text_message(text, "developer")]
    for field in ("command", "output"):
        if entry["id"] not in off[field]:
            continue
        for path, data in switchable_fields(entry, field):
            if data:
                masked = compact_json({**data, field: "[OFF]"})
                entry = replace_text_at_path(entry, path[:-1], masked)
            else:
                entry = replace_text_at_path(entry, path, "[Output off]")
    items = without_cache_markers(entry["items"])
    if entry.get("error") and not any(entry["error"] in visible_text(item) for item in items):
        items.append(make_text_message("Recorded error:\n" + entry["error"]))
    notice = manual_edit_notice(entry)
    if notice:
        items.insert(0, make_text_message(notice, "developer"))
    return items


def prepare_history_by_entry(state, *, audio=False):
    entries = state['entries']
    settings = state['settings']
    off = off_by_field(state)
    show_markers = settings.get('input_markers', True)
    markers = make_off_markers(entries, off['entry']) if show_markers else {}
    viewed_images = set(state.get('viewed_images', []))
    reasoning_context = settings.get('reasoning_context', 'current_turn')
    before_latest_user_message = False
    history = []
    for entry in reversed(entries):
        # A human message can arrive before Knight sends a new image for the first time.
        if not before_latest_user_message:
            viewed_images.difference_update(entry.get("new_image_call_ids", ()))
        if entry['id'] in off['entry']:
            marker = markers.get(entry['id'])
            history.append([marker] if marker else [])
            continue
        if not show_markers and marker_rows(entry):
            history.append([])
            continue
        items = prepare_entry_for_model(entry, off)
        for i in range(len(items) - 1, -1, -1):
            item = items[i]
            if item.get("role") == "user":
                if (audio and not before_latest_user_message and entry.get("voice_file")
                        and settings['model'] == VOICE_MODEL):
                    path = voice_path(entry['voice_file'])
                    if path.is_symlink() or not path.is_file():
                        raise ValueError(f"Recording missing for entry {entry['id']}. Remove audio or switch it OFF.")
                    item["content"].append(audio_part(*read_voice(path)))
                before_latest_user_message = True
                if entry['kind'] not in (MODEL_ENTRY, NO_RESPONSE):
                    parts = item.get('content')
                    if isinstance(parts, str):
                        item['content'] = compact_user_text(entry, parts)
                    elif parts and isinstance(parts[0].get('text'), str):
                        parts[0]['text'] = compact_user_text(entry, parts[0]['text'])
            elif before_latest_user_message and reasoning_context == "current_turn" and item.get("type") == "reasoning":
                del items[i]
            if item.get("type") != "function_call_output":
                continue
            output = item.get("output")
            if isinstance(output, str):
                item["output"] = compact_bash_result(output)
            elif isinstance(output, list):
                for index, part in enumerate(output):
                    if part.get("type") == "input_text" and "text" in part:
                        part["text"] = compact_bash_result(part["text"])
                    elif before_latest_user_message and part.get("type") == "input_image" and item.get("call_id") in viewed_images:
                        item["output"][index] = {"type": "input_text",
                            "text": f"[Image already viewed; stored in entry {entry['id']}]."}
        # Label the response AFTER its original items. Inserting text before them breaks reasoning carryover.
        if (items or entry.get('received_at')) and entry['kind'] in (MODEL_ENTRY, NO_RESPONSE):
            receipt = entry_heading(entry)
            if entry.get('received_at'):
                label = "Received" if entry['kind'] == MODEL_ENTRY else "OpenAI error received"
                receipt += f"|{label}:" + compact_timestamp(entry['received_at'])
            items.append(make_text_message(receipt, 'developer'))
        history.append(items)
    history.reverse()
    if settings['cache_mode'] == 'explicit':
        for items in history:
            add_cache_breakpoints(items)
    return history


def message_parts(entry, item):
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
        if text and entry.get("kind") == "peer" and item.get("role") == "user":
            try:
                records, opening, _ = parse_editable_json(text)
            except (ValueError, TypeError):
                opening = ""
            if opening and isinstance(records, list) and all(isinstance(r, dict) and isinstance(r.get("text"), str) for r in records):
                for index, record in enumerate(records):
                    yield record["text"], path + (index, "text"), record
                continue
        yield text, path, None


def read_command_or_output(item):
    """Return the command or its output, where to edit the text, and the decoded JSON."""
    command = item["type"] == "function_call"
    if command:
        value, path, key = item.get("arguments", ""), ("arguments",), "command"
    else:
        output = item.get("output", "")
        value, key = bash_result_text(output), "output"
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


def command_and_output_bytes(entry, switchable_only=False):
    fields = {}
    for item in entry['items']:
        kind = item.get('type')
        if kind not in ('function_call', 'function_call_output'):
            continue
        text, path, _ = read_command_or_output(item)
        if path or not switchable_only:
            field = 'Command' if kind == 'function_call' else 'Output'
            fields[field] = fields.get(field, 0) + len(text.encode('utf-8'))
    return fields


def count_entry_bytes(entry, off):
    """Count UTF-8 text bytes with field switches applied, even for OFF entries."""
    fields = command_and_output_bytes(entry)
    total = len((deletion_text(entry) or '').encode('utf-8'))
    error = entry.get('error') or ''
    for item in entry['items']:
        if item.get('type') != 'message':
            continue
        for text, _, _ in message_parts(entry, item):
            if text is not None:
                total += len(text.encode('utf-8'))
                if error and error in text:
                    error = ''
    total += len(error.encode("utf-8"))
    command_off = entry["id"] in off["command"]
    output_off = entry["id"] in off["output"]
    if not command_off:
        total += fields.get("Command", 0)
    if not output_off:
        total += fields.get("Output", 0)
    return dict(content_bytes=total, field_bytes=fields, command_off=command_off, output_off=output_off)


def entry_preview(entry, off, limit=110):
    items = prepare_entry_for_model(entry, off)
    if entry.get("kind") in (MODEL_ENTRY, NO_RESPONSE):
        for item in items:
            if item.get("type") == "message" and item.get("role") == "assistant":
                text = " ".join(visible_text(item).split())
                if text:
                    return text[:limit]
        for item in items:
            if item.get("type") == "function_call":
                command = read_command_or_output(item)[0]
                return ("$ " + " ".join(command.split()))[:limit]
        if entry.get("error"):
            return ("error: " + str(entry["error"]))[:limit]
        return "[no visible assistant text]"
    text = " ".join(visible_text(item) for item in items)
    if entry.get("kind") == "human" and text.startswith("[Human message "):
        text = text.partition("\n")[2] or text
    return " ".join(text.split())[:limit]


def entry_flags(entry):
    flags = []
    items = entry.get("items", [])
    if any(item.get("type") == "function_call" for item in items):
        flags.append("TOOL")
    if entry.get("raw_output") is not None:
        flags.append("RAW")
    for item in items:
        if item.get("type") != "function_call_output":
            continue
        try:
            outcome = json.loads(bash_result_text(item.get("output", "")))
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
    if entry.get("partial_output") is not None:
        flags.append("PART")
    if entry.get("error"):
        flags.append("ERR")
    return list(dict.fromkeys(flags))


def measure_entries(state, view, *, same_text=None):
    off = off_by_field(state)
    sizes = {}
    for entry, items in zip(state["entries"], view):
        n = entry["id"]
        old = same_text.get(n) if same_text else None
        if old and old['command_off'] == (n in off['command']) and old['output_off'] == (n in off['output']):
            row = old.copy()
        else:
            row = count_entry_bytes(entry, off)
        row["label"] = state["attributes"]["labels"].get(str(n), "")
        row["context_active"] = n not in off["entry"]
        reasoning = [item for item in items if item.get("type") == "reasoning"]
        row["reasoning_bytes"] = len(payload_bytes(reasoning)) if reasoning else 0
        sizes[n] = row
    return sizes


def entry_type(entry):
    kind = entry['kind']
    if kind == MODEL_ENTRY:
        return 'Partial response from model' if entry.get('partial_output') else 'Response from model'
    names = {NO_RESPONSE: 'No response recorded', 'human': 'Human', 'human-file': 'Human file',
             'peer': 'Wire', 'reference': 'Document', 'notice': 'Knight notice',
             'gap': 'Deletion marker', 'deletion': 'Deletion marker'}
    return names.get(kind, kind)


def entry_heading(entry):
    heading = f"Entry {entry['id']}|{entry_type(entry)}"
    number = entry.get('model_input_number')
    if number:
        relation = 'for' if entry['kind'] == NO_RESPONSE else 'to'
        heading += f" {relation} input #{number}"
    return heading


def display_flags(flags):
    return ['COMMAND' if flag == 'TOOL' else flag for flag in flags if flag != 'CTX:OFF']


def context_rows(state):
    off = off_by_field(state)
    sizes = measure_entries(state, prepare_history_by_entry(state))
    rows = []
    for entry in state["entries"]:
        flags = entry_flags(entry)
        if not sizes[entry["id"]]["context_active"]:
            flags.insert(0, "CTX:OFF")
        rows.append({
            "id": entry["id"],
            "kind": entry["kind"],
            "time": entry.get("time"),
            "model_input_number": entry.get("model_input_number"),
            **sizes[entry["id"]],
            "record_bytes": len(payload_bytes(entry)),
            "raw_output_bytes": len(entry.get("raw_output", "").encode("utf-8")),
            "flags": flags,
            "preview": entry_preview(entry, off),
        })
    return rows


def compact_entry_ids(ids, separator=", "):
    """Combine consecutive IDs without sorting them."""
    runs = []
    for number in ids:
        if runs and number == runs[-1][1] + 1:
            runs[-1][1] = number
        else:
            runs.append([number, number])
    return separator.join(str(a) if a == b else f"{a}-{b}" for a, b in runs)


def marker_rows(entry):
    key = 'gap_rows' if entry.get('kind') == 'gap' else 'deletion_rows'
    rows = entry.get(key)
    if not isinstance(rows, list) or not rows:
        return None
    for row in rows:
        ids = row.get('ids') if isinstance(row, dict) else None
        if not isinstance(ids, list) or not ids:
            return None
        if any(type(n) is not int or n < 1 for n in ids):
            return None
    return rows


def deletion_text(entry):
    rows = marker_rows(entry)
    if rows is None:
        return None
    ids = sorted({n for row in rows for n in row["ids"]})
    word = "entry" if len(ids) == 1 else "entries"
    label = f"Deleted {word}:{compact_entry_ids(ids, ',')}"
    if entry.get("kind") != "gap":
        return label
    detail = [label]
    starts = [parse_timestamp(row.get("activity_start")) for row in rows]
    ends = [parse_timestamp(row.get("activity_end")) for row in rows]
    if all(starts) and all(ends):
        start, end = min(starts).date().isoformat(), max(ends).date().isoformat()
        dates = start if start == end else f"{start}..{end}"
        detail.append("created:" + dates)
    if all(isinstance(row.get("model_input_numbers"), list) and
           all(type(n) is int and n > 0 for n in row["model_input_numbers"]) for row in rows):
        model_input_numbers = sorted({n for row in rows for n in row["model_input_numbers"]})
        if model_input_numbers:
            detail.append("inputs to model:" + compact_entry_ids(model_input_numbers, ","))
    return " ".join(detail)


def with_state_lock(method):
    @wraps(method)
    def locked(self, *args, **kwargs):
        with getattr(self, "session", self).state_lock:
            return method(self, *args, **kwargs)
    return locked


def parse_editable_json(text):
    for opening, closing in (("[Quoted Wire peer messages]", "[End quoted Wire peer messages]"),
                             ("[Wire peer messages]", "[End Wire peer messages]")):
        stripped = text.strip()
        if stripped.startswith(opening) and stripped.endswith(closing):
            return json.loads(stripped[len(opening):-len(closing)].strip()), opening + "\n", "\n" + closing
    return json.loads(text), "", ""


def replace_text_at_path(value, path, text):
    if not path:
        return text
    if isinstance(value, str):
        data, opening, closing = parse_editable_json(value)
        return opening + json.dumps(replace_text_at_path(data, path, text), ensure_ascii=False) + closing
    result = value.copy()
    key, *tail = path
    result[key] = replace_text_at_path(value[key], tail, text)
    return result


def switchable_fields(entry, field):
    """Yield the field path and its JSON object, or {} for plain-text output."""
    kind = {"command": "function_call", "output": "function_call_output"}[field]
    for index, item in enumerate(entry["items"]):
        if item.get("type") == kind:
            _, path, data = read_command_or_output(item)
            if path:
                yield ("items", index, *path), data


def manual_edit_notice(entry):
    edits = entry.get("human_edits", [])
    parts = [f"{row['label']} @ {row['at']}" for row in edits
             if isinstance(row, dict) and isinstance(row.get('label'), str)
             and isinstance(row.get('at'), str)]
    return "[Human-edited: " + "; ".join(parts) + "]" if parts else ""


def context_shape_rows(state, width=64):
    """Wrap the shape without splitting a entry marker across lines."""
    if not isinstance(width, int) or width < 1:
        raise ValueError("Shape width must be a positive integer")
    width = min(width, 64)
    off = set(state['attributes']['off']['entry'])
    rows, row, used = [], [], 0
    for entry in state.get('entries', []):
        removed = marker_rows(entry)
        if removed is not None or entry.get('kind') in {'gap', 'deletion'}:
            count = len({n for record in removed for n in record['ids']}) if removed else None
            token = '[' + ('.' * len(str(count)) if count else '?') + ']'
        else:
            active = entry['id'] not in off
            token = '|' if active else '-'
        if row and used + len(token) > width:
            rows.append(row); row, used = [], 0
        row.append((entry['id'], token)); used += len(token)
    if row:
        rows.append(row)
    return rows


def hud_time(stamp, prepared=None):
    when = parse_timestamp(stamp)
    if when is None:
        return stamp or "?"
    if prepared and when.date() == prepared.date() and when.utcoffset() == prepared.utcoffset():
        return when.strftime("%H:%M:%S")
    return when.isoformat(timespec="seconds")


def describe_log_for_model(state, stamp=None):
    number = state['last_model_input_number'] + 1
    previous = state.get('previous_context', {})
    prepared = parse_timestamp(stamp or now())
    if prepared:
        stamp = prepared.isoformat(timespec="seconds")
    lines = [f"Input to model #{number}|Prepared:{stamp}"]
    if previous.get('sent_at'):
        lines.append(f"Knight last sent input to the model at {hud_time(previous['sent_at'])}.")
    if not state['settings']['input_switch_stats']:
        return "\n".join(lines)

    selection = entry_ids_and_switches(state)
    off = set(selection['off'])
    lines += [
        f"Log created:{hud_time(state.get('created_at'))}",
        f"Whole entries ON:{len(set(selection['entries']) - off)}/{len(selection['entries'])}|"
        f"Deletion markers ON:{len(set(selection['markers']) - off)}/{len(selection['markers'])}",
        "One operation switches one or more whole entries or markers.",
    ]
    if not state['settings'].get('input_markers', True):
        lines.append("Knight omits whole-entry OFF markers and deletion markers from model input.")
    if previous:
        difference = compare_entry_ids_and_switches(previous, selection)
        lines += [
            f"Inputs to model:#{previous['model_input_number']}→#{number}",
            f"Entries added:{difference['new']}|deleted:{difference['deleted']}",
            f"Comparing the same entries and markers:ON→OFF:{len(difference['off'])}|OFF→ON:{len(difference['on'])}",
        ]
    activity = selection['activity']
    baseline = previous.get('activity', {})
    operations = activity.get('actions', 0) - baseline.get('actions', 0)
    switches = activity.get('switches', 0) - baseline.get('switches', 0)
    if 'activity' not in previous:
        lines.append("Since tracking began:")
    lines.append(f"Operations:{operations}|Individual changes including repeats:{switches}")
    if operations == 1:
        lines.append(f"Switch time:{hud_time(activity['latest'], prepared)}")
    elif operations:
        lines.append(f"First switch:{hud_time(activity['first'], prepared)}|Last switch:{hud_time(activity['latest'], prepared)}")
    lines.append(f"Total operations recorded:{activity.get('actions', 0)}")
    return "\n".join(lines)


def context_shape(state, width=64):
    return shape_display(context_shape_rows(state, width))


def shape_display(rows):
    lines = [
        "Oldest first, across then down. Each row starts with first entry ID..last entry ID.",
        "| ON - OFF [.] 1–9 deleted IDs [..] 10–99 [...] 100–999 … [?] unknown count",
    ]
    width = len(str(rows[-1][-1][0])) if rows else 0
    for row in rows:
        marks = ''.join(token for _, token in row)
        lines.append(f"{row[0][0]:>{width}}..{row[-1][0]:<{width}} {marks}")
    if not rows:
        lines.append("(empty log)")
    return '\n'.join(lines)


def append_context_edges(path, target, sources):
    """Record the entries in the input Knight prepared, not proof of delivery."""
    header = "source_entry\ttarget_entry\tECO\n"
    rows = "".join(f"{source}\t{target}\t{eco}\n" for source, eco in sources)
    with path.open("a+", encoding="ascii") as graph:
        start = graph.seek(0, os.SEEK_END)
        if start:
            graph.seek(start - 1)
            if graph.read(1) != "\n":
                raise ValueError("Unfinished last row in context_edges.tsv; no edges appended")
        graph.seek(0)
        first = graph.readline()
        if first == "source_entry\ttarget_entry\n":
            # Independent command/output switches since 2026-11-26. ? = ECO not recorded.
            with TemporaryDirectory(dir=path.parent) as folder:
                updated = Path(folder) / path.name
                with updated.open("w", encoding="ascii") as new:
                    new.write(header)
                    for line in graph:
                        new.write(line.rstrip("\n") + "\t?\n")
                    new.write(rows)
                    new.flush()
                    os.fsync(new.fileno())
                shutil.copymode(path, updated)
                updated.replace(path)
            return
        if first and first != header:
            raise ValueError("Unexpected context_edges.tsv header")
        # Write without a Python buffer so closing the file cannot retry a failed batch.
        fd = graph.fileno()
        batch = (rows if first else header + rows).encode("ascii")
        try:
            if os.write(fd, batch) != len(batch):
                raise OSError("Incomplete write to context_edges.tsv")
            os.fsync(fd)
        except BaseException:
            os.ftruncate(fd, start)
            raise


def upgrade_entry_names(state):
    """Rename format 3 keys on opening the log, never inside messages or API items."""
    def rename(record, old, new):
        if old in record:
            if new in record:
                raise ValueError(f"Conflicting {old} and {new} in log")
            record[new] = record.pop(old)

    rename(state, 'groups', 'entries')
    rename(state, 'next_group_id', 'next_entry_id')
    rename(state, 'calls', 'last_model_input_number')
    rename(state.get('previous_context', {}), 'call', 'model_input_number')
    if state.get('pending'):
        rename(state['pending'], 'group', 'entry_id')
    for entry in state['entries']:
        if entry['kind'] == 'request':
            answered = entry.get('status') == 'completed' or entry.get('partial_output')
            entry['kind'] = MODEL_ENTRY if answered else NO_RESPONSE
        rename(entry, 'call', 'model_input_number')
        rename(entry, 'input_counted', 'input_tokens_counted')
        for row in marker_rows(entry) or ():
            rename(row, 'calls', 'model_input_numbers')
            rename(row, 'call', 'last_model_input_number')
    state['format'] = 4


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
            raise RuntimeError(f"Knight already has {self.path} open.")
        self.state_path = self.path / "session.json"
        if self.state_path.exists():
            self.state = json.loads(self.state_path.read_text(encoding="utf-8"))
            if self.state.get("format") == 3:
                upgrade_entry_names(self.state)
            if self.state.get("format") != 4:
                raise ValueError("Expected log format 3 or 4. For formats 1–2, close Knight and run tools/convert_selection.py --write on this session.json.")
            attributes = self.state.get("attributes")
            if not isinstance(attributes, dict) or not isinstance(attributes.get("labels"), dict):
                raise ValueError("Missing entry attributes; no data changed")
            off = attributes.get("off")
            if not isinstance(off, dict) or not all(isinstance(off.get(key), list) for key in ("entry", "command", "output")):
                raise ValueError("Missing switch lists; no data changed")
            settings = self.state["settings"]
            settings.setdefault("input_switch_stats", settings.get("input_shape", False))
            self.state["settings"] = dict(DEFAULTS, **settings)
        else:
            self.state = {
                "format": 4, "id": uuid4().hex[:8], "created_at": now(),
                "cwd": str(Path.home()), "settings": dict(DEFAULTS),
                "attributes": {"off": {"entry": [], "command": [], "output": []}, "labels": {}},
                "entries": [], "last_model_input_number": 0, "pending": None,
                "cache_key": "knight-" + uuid4().hex,
            }
        validate_settings(self.config)
        entries = self.state["entries"]
        self.state.setdefault("next_entry_id", max((g["id"] for g in entries), default=0) + 1)
        self.state.setdefault("wire_outgoing_since", time.time())
        self.recover_pending()
        self.save()

    @property
    def config(self):
        return self.state["settings"]

    @with_state_lock
    def save(self, state=None):
        if state is None:
            state = self.state
        record_switches_for_next_input(state)
        atomic_json(self.state_path, state)
        self.state = state

    def reserve_entry(self, kind, items, note, *, state=None):
        """Reserve an ID without saving a row. The caller must hold state_lock."""
        if state is None:
            state = self.state
        number = state["next_entry_id"]
        state["next_entry_id"] += 1
        return {"id": number, "time": now(), "kind": kind, "note": note, "items": items}

    @with_state_lock
    def append_entry(self, kind, items, note="", *, error=None):
        state = dict(self.state)
        entry = self.reserve_entry(kind, items, note, state=state)
        if error is not None:
            entry["error"] = error
        state["entries"] = [*self.state["entries"], entry]
        self.save(state)
        return entry

    @with_state_lock
    def history_for_model(self):
        history = prepare_history_by_entry(self.state, audio=True)
        off = off_by_field(self.state)
        self.input_entries = {
            g["id"]: entry_eco(g, off) for g, items in zip(self.state["entries"], history)
            if items and g["id"] not in off["entry"]
        }
        return [item for items in history for item in items]

    @with_state_lock
    def recover_pending(self):
        """Record missing results after an interruption. Never repeat a command."""
        pending = self.state.get("pending")
        if not pending:
            return
        entry = next(g for g in self.state["entries"] if g["id"] == pending["entry_id"])
        if pending["stage"] == "api":
            entry["items"].append(make_text_message(
                "[Knight stopped waiting for OpenAI; result unknown. "
                "No returned command was executed by this wrapper.]"))
        else:
            outputs = {i.get("call_id") for i in entry["items"]
                       if i.get("type") == "function_call_output"}
            for item in list(entry["items"]):
                if item.get("type") == "function_call" and item["call_id"] not in outputs:
                    entry["items"].append({
                        "type": "function_call_output", "call_id": item["call_id"],
                        "output": "UNKNOWN: interrupted before outcome was saved. Inspect current state; do not replay blindly.",
                    })
        message = "Knight recorded the interruption without repeating any command."
        entry["items"].append(make_text_message(message))
        self.state["pending"] = None
        self.save()
        print(message)

    def close(self):
        self.lock.close()


class Knight:
    wrapper = "terminal_knight.py"

    def __init__(self, session):
        self.session = session
        self.api = API(session.config["api_timeout"])
        self.busy = self.pause = False
        self.pulse_total = 1
        self.last_reply = "No reply yet in this console."
        self.token_status = "Input tokens: waiting…"

    def interrupt(self, signum, frame):
        if not self.busy or self.pause:
            raise KeyboardInterrupt
        self.pause = True
        print("\nPausing after this step. Ctrl-C again interrupts it now.", flush=True)

    def _pulse_position(self, remaining):
        return f"{self.pulse_total - remaining + 1}/{self.pulse_total}"

    def status_text_for_model(self, mode, remaining, stamp=None):
        s = self.session
        pulse = mode == "PULSE"
        status = [describe_log_for_model(s.state, stamp)]
        if s.config["input_shape"]:
            status.append(context_shape(s.state))
        if s.config["input_switch_notices"]:
            status.extend(recent_switch_notices(s.state))
        status.append(HUD_TEMPLATE.format(
            agent_id=s.state["id"], wrapper=self.wrapper,
            mode="pulse" if pulse else "text",
            response="Bash command or text" if pulse else "text",
            task="execute a ∈ A_OBSERVE ∪ A_ACT" if pulse else "reply",
            action_number=self._pulse_position(remaining) if pulse else "-",
            actions_remaining_after_this=remaining - 1 if pulse else 0,
            model=s.config["model"], effort=s.config["effort"],
            host=platform.node(), os=platform.system(), arch=platform.machine(),
            cwd=s.state["cwd"], log_directory=str(s.path),
        ))
        status.append("To view an image, make Bash output only its absolute PNG, JPEG or WebP path. Knight resends the image until the next user-role message. A copy stays in session.json.")
        return "\n".join(status)

    @with_state_lock
    def body(self, mode="TEXT", remaining=1):
        """Build the dictionary for OpenAI without sending it."""
        c = self.session.config
        history = self.session.history_for_model()
        instructions = self.status_text_for_model(mode, remaining)
        if history and history[-1].get('role') == 'user' and has_voice(history[-1]):
            instructions += "\n" + VOICE_PROMPT
        return {
            "model": c["model"], "input": history, "tools": [BASH_TOOL],
            "instructions": instructions,
            "tool_choice": "auto" if mode == "PULSE" else "none",
            "parallel_tool_calls": False,
            "reasoning": {"effort": c["effort"], "context": c["reasoning_context"]},
            "store": False, "truncation": "disabled", "service_tier": c["service_tier"],
            "max_output_tokens": c["max_output_tokens"],
            "prompt_cache_key": self.session.state["cache_key"],
            **({"prompt_cache_options": {"mode": "explicit", "ttl": "30m"}}
               if c["cache_mode"] != "default" else {}),
        }

    def check_input_limits(self, body):
        config = self.session.config
        size = len(payload_bytes(dict(body, stream=True)))
        if size > config["active_input_bytes"]:
            raise ValueError(f"Input is {size:,} bytes; active_input_bytes limit is {config['active_input_bytes']:,} bytes (not tokens). Use context switches or agent.settings(...).")
        total = self.api.count_input_tokens(body)
        self.token_status = f"Input tokens: {total:,}"
        if total > config["active_input_tokens"] or total + config["max_output_tokens"] > config["context_window"]:
            raise ValueError(f"Input is {total:,} tokens; configured context limit reached. Use context switches or agent.settings(...).")
        if self.pause:
            return None
        print(terminal_style("94") + self.token_status + terminal_style("0"), flush=True)
        return total

    def run_bash(self, script, entry):
        s, c = self.session, self.session.config
        print(terminal_style("38;2;180;190;240") + f"\n[Entry {entry['id']}|Bash command]\n$ " + script + terminal_style("0"), flush=True)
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
                    if saved and saved != s.state["cwd"] and Path(saved).is_dir():
                        with s.state_lock:
                            s.state["cwd"] = saved
                            s.save()
        projected = re.sub(
            rb"data:image/[A-Za-z0-9.+-]+;base64,[A-Za-z0-9+/]+={0,2}",
            b"[inline image omitted; original in this entry's raw_output]", raw)
        limit = c["observation_bytes"]
        clipped = len(projected) > limit
        if clipped or projected != raw:
            with s.state_lock:
                entry["raw_output"] = raw.decode("utf-8", errors="replace")
        if clipped:
            head = limit // 2
            tail = limit - head
            text = projected[:head].decode("utf-8", errors="ignore")
            text += f"\n[Middle omitted. Full text: {s.state_path}, entry {entry['id']}, raw_output.]\n"
            text += projected[-tail:].decode("utf-8", errors="ignore")
        else:
            text = projected.decode("utf-8", errors="replace")
        result = {"recorded_at": now(), "exit": code, "timed_out": timed_out, "interrupted": interrupted,
                  "seconds": time.monotonic() - started, "output": text}
        print(terminal_style("38;2;150;170;190") + text + terminal_style("0"), end="" if text.endswith("\n") else "\n")
        print(terminal_style("94") + f"[Entry {entry['id']}|Bash result: exit {code}; {result['seconds']:.3f}s]" + terminal_style("0"), flush=True)
        return result

    def record_git(self, event, entry=None, push=False, required=False, force=False, *, already_saved=False):
        """Commit session.json and context_edges.tsv. A failed push leaves the local commit intact."""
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
                if not s.config["git_enabled"]:
                    if event == "manual":
                        print("Git is off. No commit or push.")
                    return None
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
                    detail = f"{event} | last input to model #{s.state['last_model_input_number']}"
                    if entry is not None:
                        flags = ",".join(display_flags(entry_flags(entry))) or "text"
                        detail = (f"{event} | {entry_heading(entry)}"
                                  f" | api={entry.get('status', 'unreturned')} {flags}")
                    subject = f"{s.path.name} {s.state['id']} | {detail}"
                    body = (f"Log: {relative}\nAgent-ID: {s.state['id']}\n"
                            f"Event: {event}\nLast input to model: {s.state['last_model_input_number']}\n"
                            f"Model: {s.config['model']}\nEffort: {s.config['effort']}\n")
                    if entry is not None:
                        body += f"Entry: {entry['id']}\n"
                    if expected != previous or force:
                        git(root, "add", "-f", "--", *paths)
                        git(root, "commit", "--only", "--allow-empty", "--cleanup=verbatim",
                            "-m", subject[:180], "-m", body, "--", *paths)
                    head = git(root, "rev-parse", "HEAD")
                    if any(git(root, "rev-parse", head + ":" + p) != value for p, value in expected.items()):
                        raise RuntimeError("The Git copy of session.json or context_edges.tsv differs from the file on disk.")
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
                    raise RuntimeError("No remote upstream for this branch; set its upstream, then agent.record_git('manual', push=True).")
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
                raise ValueError("Edit cancelled: Git checkpoint failed; entries unchanged.") from None
            if isinstance(error, KeyboardInterrupt):
                raise
            return False

    def _append_voice(self, voice, *, preview=False):
        """Build a local F6 preview or save a reference to a private copy of the clip."""
        s = self.session
        if s.config['model'] != VOICE_MODEL:
            raise ValueError(f"Voice needs {VOICE_MODEL}. For text-only models, use a transcript.")
        suffix, data = voice if isinstance(voice, tuple) else read_voice(voice)
        if suffix not in VOICE_TYPES or not isinstance(data, bytes) or not data:
            raise ValueError("Invalid recording")
        state = dict(s.state)
        item = make_text_message(f"[Human message {now()}]\n[Voice]")
        entry = s.reserve_entry('human', [item], '', state=state)
        state['entries'] = [*state['entries'], entry]
        if preview:
            item['content'].append(audio_part(suffix, data))
            return state
        path = voice_path(uuid4().hex + suffix)
        path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        entry['voice_file'] = path.name
        clip = path.open('xb')
        try:
            with clip:
                path.chmod(0o600)
                clip.write(data)
            s.save(state)
        except BaseException:
            path.unlink(missing_ok=True)
            raise
        print(f"[Entry {entry['id']}|Voice · {len(data):,} bytes]", flush=True)

    @with_state_lock
    def remove_voice(self, entry_id, *, expected=None, expected_attributes=None):
        entry = self._edit_targets([entry_id], expected, expected_attributes)[entry_id]
        if not entry.get('voice_file'):
            raise ValueError('No recording in this entry')
        replacement = entry.copy()
        path = voice_path(replacement.pop('voice_file'))
        state = self.session.state
        entries = [replacement if g is entry else g for g in state['entries']]
        self.session.save(dict(state, entries=entries))
        path.unlink(missing_ok=True)
        if self.record_git(f'remove audio {entry_id}', already_saved=True) is False:
            raise ValueError('Audio removed; Git recording is still due')
        return True

    def prepare_input_and_entry_ids(self, mode, remaining, voice=None):
        if voice is not None:
            self._append_voice(voice)
        body = self.body(mode, remaining)
        return body, tuple(self.session.input_entries.items()), entry_ids_and_switches(self.session.state)

    def reply(self, *, voice=None):
        """Ask for text. Optional voice is a recording path, e.g. agent.reply(voice='note.wav')."""
        return self.step("TEXT", voice=voice)

    def step(self, mode, remaining=1, *, voice=None):
        if mode not in ("TEXT", "PULSE"):
            raise ValueError("Use TEXT or PULSE")
        session = self.session
        self.busy, self.pause = True, False
        entry = None
        saved = False
        try:
            with session.state_lock:
                settings = dict(session.config)
                body, input_entries, selection = self.prepare_input_and_entry_ids(mode, remaining, voice)
                image_calls = {item["call_id"] for item in body["input"]
                               if item.get("type") == "function_call_output"
                               and isinstance(item.get("output"), list)
                               and any(part.get("type") == "input_image" for part in item["output"])}
                # Messages arriving during token counting belong after this response.
                response_position = len(session.state["entries"])
                reserved_entry = session.reserve_entry(NO_RESPONSE, [], mode)
            try:
                counted = self.check_input_limits(body)
                if counted is None or self.pause:
                    return False
                with session.state_lock:
                    session.state["entries"].insert(response_position, reserved_entry)
                    entry = reserved_entry
                    session.state["last_model_input_number"] += 1
                    number = session.state["last_model_input_number"]
                    entry.update(model_input_number=number, mode=mode, model=settings["model"],
                                 effort=settings["effort"], input_tokens_counted=counted,
                                 requested_service_tier=body["service_tier"])
                    session.state["pending"] = {"stage": "api", "entry_id": entry["id"]}
                    session.save()
            finally:
                if entry is None:
                    with session.state_lock:
                        # A later message may already have a saved ID. Never renumber it.
                        if session.state["next_entry_id"] == reserved_entry["id"] + 1:
                            session.state["next_entry_id"] = reserved_entry["id"]
            label = f"Pulse {self._pulse_position(remaining)}" if mode == "PULSE" else "text"
            print(terminal_style("94") + f"\n[{session.state['id']} · Input to model #{number} prepared; entry {entry['id']} reserved; {label}; {settings['model']}; {settings['effort']}]" + terminal_style("0"), flush=True)
            started = time.monotonic()
            with session.state_lock:
                previous = session.state
                session.state = dict(previous, previous_context=dict(selection, model_input_number=number))
                try:
                    session.save()
                    append_context_edges(session.path / "context_edges.tsv", entry["id"], input_entries)
                except BaseException:
                    session.state = previous
                    raise
            response = self.api.send_input_and_read_response(body)
            with session.state_lock:
                received_at = now()
                session.state["previous_context"]["sent_at"] = self.api.sent_at
                elapsed = time.monotonic() - started
                entry.update(response_id=response.get("id"), status=response.get("status"),
                             usage=response.get("usage"), api_seconds=elapsed, service_tier=response.get("service_tier"))
                if "input_transformations" in response:
                    entry["input_transformations"] = response["input_transformations"]
                output = response.get("output", [])
                complete = response.get("status") == "completed"
                commands = [i for i in output if i.get("type") == "function_call"] if complete else []
                tier_receipt = (f"tier selected={body['service_tier']} "
                                f"served={response.get('service_tier') or '?'}")
                entry["received_at"] = received_at
                if complete or output:
                    entry["kind"] = MODEL_ENTRY
                if complete:
                    entry["items"].extend(output)
                    if image_calls:
                        seen = set(session.state.get("viewed_images", []))
                        new = image_calls - seen
                        if new:
                            entry["new_image_call_ids"] = sorted(new)
                            session.state["viewed_images"] = sorted(seen | new)
                else:
                    entry["partial_output"] = without_reasoning(output)
                    message = "[OpenAI returned incomplete output or an error. Knight ran no command.]\n"
                    message += json.dumps({key: response.get(key) for key in ("status", "error", "incomplete_details")}, ensure_ascii=False)
                    entry["items"].append(make_text_message(message))
                    print(message, flush=True)
                session.state["pending"] = {"stage": "response", "entry_id": entry["id"]}
                session.save()
            text = "\n".join(visible_text(item) for item in output if item.get("type") == "message")
            if voice is not None and not text.lstrip().startswith('[Transcript]'):
                print("No [Transcript] heading in model text. Original audio kept locally.", flush=True)
            if text:
                heading = entry_heading(entry)
                self.last_reply = f"[{heading}]\n{text}"
                separator = f"─ {heading} ".ljust(shutil.get_terminal_size().columns, "─")
                print(terminal_style("90") + f"\n{separator}\n" + terminal_style("97") + text + terminal_style("0"), flush=True)
            usage = response.get("usage") or {}
            details = usage.get("input_tokens_details") or {}
            speeds = []
            for key in ("input_tokens", "output_tokens"):
                tokens = usage.get(key)
                speeds.append(f"{tokens / elapsed:,.1f}" if type(tokens) is int and tokens >= 0 and elapsed > 0 else "?")
            print(terminal_style("94") + f"[input={usage.get('input_tokens', '?')} output={usage.get('output_tokens', '?')}; "
                  f"cached={details.get('cached_tokens', '?')} cache_write={details.get('cache_write_tokens', '?')}; "
                  f"{elapsed:.1f}s; avg input={speeds[0]} output={speeds[1]} tokens/s; {tier_receipt}]" + terminal_style("0"))
            print(terminal_style("94") + reasoning_report(body, response) + terminal_style("0"), flush=True)
            permitted = complete and mode == "PULSE" and len(commands) == 1 and commands[0].get("name") == "bash"
            keep_going = complete
            for command in commands:
                result = "NOT EXECUTED: Knight requires one Bash command in a completed PULSE response."
                if permitted and not self.pause:
                    try:
                        arguments = json.loads(command["arguments"])
                        script = arguments["command"]
                        if set(arguments) != {"command"} or not isinstance(script, str) or not script.strip():
                            raise ValueError("Expected one nonempty command string")
                    except (ValueError, KeyError, TypeError) as error:
                        result = f"NOT EXECUTED: invalid command arguments: {error}"
                        keep_going = False
                    else:
                        with session.state_lock:
                            session.state["pending"] = {"stage": "command", "entry_id": entry["id"]}
                            session.save()
                        outcome = self.run_bash(script, entry)
                        result = format_bash_result(outcome)
                        keep_going = not outcome["interrupted"] and not outcome["timed_out"]
                else:
                    keep_going = False
                    if self.pause:
                        result = "NOT EXECUTED: human paused the run."
                with session.state_lock:
                    entry["items"].append({"type": "function_call_output",
                                           "call_id": command["call_id"], "output": result})
                    session.save()
            with session.state_lock:
                session.state["pending"] = None
                session.save()
                saved = True
            # A text reply does not end a run.
            return keep_going and not self.pause
        except (APIError, ValueError, OSError, EOFError, KeyboardInterrupt) as error:
            message = "Interrupted locally" if isinstance(error, KeyboardInterrupt) else str(error)
            text = f"{message}\nback in text; no automatic retry."
            with session.state_lock:
                item = make_text_message(text)
                if entry is None:
                    entry = session.append_entry("notice", [item], error=message)
                else:
                    entry["error"] = message
                    entry["items"].append(item)
                    session.recover_pending()
                    session.save()
                saved = True
            print(f"\n[{entry_heading(entry)}]\n{text}")
            return False
        finally:
            self.busy = self.pause = False
            self.record_git(mode.lower(), entry=entry, push=mode == "TEXT", already_saved=saved)

    @with_state_lock
    def save_message(self, text, kind="human"):
        if not text.strip():
            return
        content = f"[Human message {now()}]\n{text}" if kind.startswith("human") else text
        entry = self.session.append_entry(kind, [make_text_message(content)])
        colour = "38;2;230;196;120" if kind.startswith("human") else "38;2;110;195;180"
        return terminal_style(colour) + f"\n[{entry_heading(entry)}]\n{text}" + terminal_style("0")

    def record(self, text, kind="human"):
        display = self.save_message(text, kind)
        if display:
            print(display, flush=True)

    def load(self, path, human=False):
        path = path.expanduser().resolve(strict=True)
        text = path.read_text(encoding="utf-8")
        if "\x00" in text:
            raise ValueError("Text files only")
        if human:
            self.record(text, "human-file")
        else:
            entry = self.session.append_entry("reference", [make_text_message(f"[Reference loaded {now()}: {path}]\n{text}")], str(path))
            print(f"[{entry_heading(entry)}]")
        print(f"Added {len(text):,} characters to the log. Knight has not sent them to the model.")

    @with_state_lock
    def show_context(self, json_output=False):
        rows = context_rows(self.session.state)
        if json_output:
            print(json.dumps(rows, ensure_ascii=False, indent=2))
            return
        print("ECO = Entry, Command, Output: 1 ON, 0 OFF, - absent. Sizes in bytes.")
        columns = "{:<5} {:3} {:20} {:16} {:>14} {:>8} {:>7} {:>7} {:>9} {:>9} {:>8} {:12} {}"
        print("  " + columns.format("Entry", "ECO", "Entry type", "Entry created", "Input to model", "text", "cmd", "out",
                                    "reasoning", "record", "raw", "flags", "preview"))
        off = off_by_field(self.session.state)
        for entry, row in zip(self.session.state["entries"], rows):
            kind = entry_type(entry)
            flags = display_flags(row["flags"])
            fields = row["field_bytes"]
            eco = entry_eco(entry, off)
            timestamp = (row["time"] or "?")[:16].replace("T", " ")
            label = f"[{row['label']}] " if row["label"] else ""
            line = columns.format(row["id"], eco, kind, timestamp, row["model_input_number"] or "-",
                                  row["content_bytes"], fields.get("Command", "-"), fields.get("Output", "-"),
                                  row["reasoning_bytes"], row["record_bytes"], row["raw_output_bytes"],
                                  ",".join(flags) or "-", label + row["preview"])
            print("[[" + line + "]]")
        print("text=UTF-8 if entry ON, excluding OFF fields; cmd/out=field sizes in the log. "
              "reasoning=outgoing reasoning JSON; record=entry JSON in the log; raw=archived output. Bytes, not tokens.")

    def _edit_targets(self, ids, expected=None, expected_attributes=None):
        s = self.session
        if self.busy or s.state.get('pending'):
            raise ValueError("Wait for Knight to finish this step")
        selected = set(ids)
        entries = {g['id']: g for g in s.state['entries'] if g['id'] in selected}
        if not entries or len(entries) != len(selected):
            raise ValueError("Choose existing entries")
        if expected_attributes is not None and expected_attributes != s.state['attributes']:
            raise ValueError("Names or switches changed; refresh")
        if expected is not None:
            for n, entry in entries.items():
                if expected.get(n) != payload_bytes(entry):
                    raise ValueError("Context changed; refresh")
        return entries

    # Change which entry contents Knight includes in model input.
    @with_state_lock
    def set_context_active(self, ids, active, expected=None, expected_attributes=None, push=False,
                           field="Whole entry", *, action=None, visibility_rule=None):
        entries = self._edit_targets(ids, expected, expected_attributes)
        off = off_by_field(self.session.state)
        delta, label, targets = self._switch_delta(entries, off, active, field, visibility_rule)
        count = self._save_switches([(now(), delta)], action or label, push, targets=targets)
        return bool(count) if type(active) is bool else count

    def _switch_delta(self, entries, off, active, field="Whole entry", visibility_rule=None):
        """Only IDs whose switch changes. Applying the same change twice undoes it."""
        delta = {}
        targets = None
        selected = set(entries)
        if visibility_rule is not None:
            selected, changes = self._choose_commands_and_outputs(entries, off, visibility_rule)
            if not selected:
                return {}, "", None
            changes.update(active)
            label = {'Smaller': 'keep smaller of command and output', 'Swap': 'swap command and output switches',
                     'Command': 'command on, output off', 'Output': 'command off, output on'}[visibility_rule]
            if 'entry' in changes:
                label += ' and turn entries on'
        elif isinstance(active, dict):
            if field != 'Whole entry' or not active.keys() <= {'entry', 'command', 'output'}:
                raise ValueError("Use entry, command or output keys instead of field")
            changes = active
            label = 'set switches: ' + ', '.join(changes)
        else:
            if field not in ('Whole entry', 'Command', 'Output'):
                raise ValueError("Choose Whole entry, Command or Output")
            key = 'entry' if field == 'Whole entry' else field.lower()
            changes = {key: active}
            label = 'set switch: ' + key
            if type(active) is bool:
                label = key + (' on' if active else ' off')

        for key, value in changes.items():
            hidden = off[key]
            eligible = selected
            if key != 'entry' and visibility_rule is None:
                eligible = selected & hidden
                if value is not True:
                    for n in selected - hidden:
                        if any(switchable_fields(entries[n], key)):
                            eligible.add(n)
            if type(value) is bool:
                on = eligible if value else set()
            elif isinstance(value, set):
                on = eligible & value
            else:
                raise ValueError("Use True, False or a set of IDs")
            changed = (on & hidden) | (eligible - on - hidden)
            if changed:
                delta[key] = changed
            if not isinstance(active, dict):
                targets = eligible
        return delta, label, targets

    def set_command_and_output_visibility(self, ids, choice, *, enable=False,
                                          expected=None, expected_attributes=None, push=False):
        if choice not in ("Command", "Output", "Swap", "Smaller") or type(enable) is not bool:
            raise ValueError("Choose Command, Output, Swap or Smaller and a boolean enable")
        desired = {'entry': True} if enable else {}
        return self.set_context_active(ids, desired, expected, expected_attributes, push, visibility_rule=choice)

    def _choose_commands_and_outputs(self, entries, off, choice):
        pairs = set()
        desired = {'command': set(), 'output': set()}
        for n, entry in entries.items():
            if entry['kind'] != MODEL_ENTRY:
                continue
            sizes = command_and_output_bytes(entry, switchable_only=True)
            if len(sizes) != 2:
                continue
            if choice == 'Smaller':
                command, output = sizes['Command'], sizes['Output']
                if not command or not output or command == output:
                    continue
                keep = 'command' if command < output else 'output'
                desired[keep].add(n)
            pairs.add(n)
        if choice == 'Swap':
            desired['command'] = pairs - off['output']
            desired['output'] = pairs - off['command']
        elif choice in ('Command', 'Output'):
            desired[choice.lower()] = pairs
        return pairs, desired

    def _edited_switches(self, edits, expected, expected_attributes):
        changed = set()
        for _, delta in edits:
            for ids in delta.values():
                changed.update(ids)
        if not changed:
            return self.session.state, changed
        if expected is not None:
            self._edit_targets(changed, expected, expected_attributes)
        return apply_switch_edits(self.session.state, edits), changed

    @with_state_lock
    def _save_switches(self, edits, action, push=False, *, targets=None, expected=None, expected_attributes=None):
        state, changed = self._edited_switches(edits, expected, expected_attributes)
        if not changed:
            return 0
        ids = changed if targets is None else targets
        event = action + ' ' + compact_entry_ids(sorted(ids))
        if any('entry' in delta for _, delta in edits):
            self.record_git('before ' + event, required=True, already_saved=True)
        self._save_context_change(state, event, push)
        return len(changed)

    # Name entries for lookup without changing model input.
    @with_state_lock
    def name_entries(self, ids, name, *, expected=None, expected_attributes=None):
        selected = self._edit_targets(ids, expected, expected_attributes)
        previous = self.session.state
        attributes = previous['attributes']
        labels = attributes['labels'].copy()
        name = name.strip()
        for n in selected:
            if name:
                labels[str(n)] = name
            else:
                labels.pop(str(n), None)
        if labels == attributes['labels']:
            return False
        state = dict(previous, attributes=dict(attributes, labels=labels))
        self._save_context_change(state, 'name entries')
        return True

    def _save_context_change(self, state, event, push=False):
        self.session.save(state)
        if self.record_git(event, push=push, already_saved=True) is False:
            raise ValueError("Memory change saved; Git recording/sync is still due")

    def status(self):
        s, c = self.session, self.session.config
        print(f"{s.path.name} | {s.state['id']} | {c['model']} | {c['effort']} | last input to model #{s.state['last_model_input_number']} | tier:{c['service_tier']}\n"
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
        self.session.save(dict(self.session.state, settings=config))
        self.api.timeout = config["api_timeout"]
        print(f"{key} = {value}")

    def run(self, pulses, suffix="", *, voice=None):
        if type(pulses) is not int or pulses <= 0:
            raise ValueError("Use a positive number of pulses")
        self.pulse_total = pulses
        completed = False
        try:
            self.record_git(f"start run {pulses}" + suffix, push=True, force=True)
            for left in range(pulses, 0, -1):
                if not self.step("PULSE", left, voice=voice if left == pulses else None):
                    break
            else:
                completed = True
        finally:
            self.finish_run(pulses, suffix, completed)
        return completed

    def finish_run(self, pulses, suffix, completed):
        self.record_git(f"end run {pulses}" + suffix, push=True)
        print("\nRun finished." if completed else "\nRun stopped.")

    def close(self):
        try:
            self.record_git("quit", push=True)
        finally:
            self.session.close()

    def repl(self):
        from code import interact
        self.status()
        interact(banner='agent.record("hello")  |  agent.reply()  |  agent.run(pulses=5)  |  agent.show_context()',
                 local=dict(globals(), agent=self, session=self.session))


def main(session_class=Session, agent_class=Knight):
    parser = argparse.ArgumentParser(description="Saved conversations and Bash commands on Linux.")
    parser.add_argument("--session", default=None, help="Saved name; omit for a new random name")
    parser.add_argument("--list", action="store_true", help="List log names")
    args = parser.parse_args()
    root = Path(os.environ.get("KNIGHT_HOME", str(Path.home() / ".local/share/knight"))).expanduser() / "sessions"
    if args.list:
        for path in sorted(root.glob("*/session.json")):
            print(path.parent.name)
        return
    name = args.session if args.session is not None else uuid4().hex[:8]
    if not re.fullmatch(r"[A-Za-z0-9_-]+", name):
        parser.error("Use letters, digits, underscores or hyphens for the log name")
    os.umask(0o077)
    try:
        session = session_class(root / name)
        agent = agent_class(session)
        previous = signal.signal(signal.SIGINT, agent.interrupt)
        try:
            agent.repl()
        finally:
            signal.signal(signal.SIGINT, previous)
            agent.close()
    except (ValueError, RuntimeError, OSError) as error:
        parser.exit(1, f"{parser.prog}: {error}\n")


if __name__ == "__main__":
    main()
