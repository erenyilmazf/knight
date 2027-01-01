#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-3.0-only
# Copyright (C) 2026 Eren Yilmaz
"""Knight: saved conversations and Bash commands on Linux.

Use --session NAME to open or create a log.
Default log directory: ~/.local/share/knight/sessions (override with KNIGHT_HOME).
The terminal needs Python 3.10+ and prompt_toolkit. The F6 editor uses PyQt6."""

import argparse
import copy
from datetime import datetime
import importlib.util
import json
import math
import os
import queue
from functools import partial
import hashlib
import select
import socket
import stat
import subprocess
import struct
import threading
from pathlib import Path
import re
import signal

import terminal_knight as core

WIRE_BATCH_MESSAGES = 20
WIRE_BATCH_BYTES = 16384  # Includes the JSON and sender details.


def wire_module():
    path = core.install_path("LAB_OE", ".") / "tools/wire.py"
    spec = importlib.util.spec_from_file_location("station_wire", path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


IMAGE_REMOVED = "[Image removed]"


def deletion_details(entry):
    rows = core.marker_rows(entry)
    if rows is None:
        return ""
    keys = list(dict.fromkeys(key for row in rows for key in row))
    labels = {"last_model_input_number": "last input to model # at deletion",
              "model_input_numbers": "input numbers for deleted entries", "ids": "entry IDs",
              "before": "entries before deletion", "bytes": "item bytes"}
    lines = [" | ".join(labels.get(key, key) for key in keys)]
    for row in rows:
        lines.append(" | ".join(
            core.compact_entry_ids(row[key]) if key in {"ids", "model_input_numbers"} and key in row
            else str(row.get(key, "?")) for key in keys))
    return "\n".join(lines)


def deletion_marker(anchor, kind, rows):
    key = "gap_rows" if kind == "gap" else "deletion_rows"
    return {"id": anchor["id"], "time": anchor["time"], "kind": kind, "note": "",
            "items": [], key: rows}


def merge_deletion_markers(entries, separate=()):
    """Hidden and named markers keep their own IDs."""
    result = []
    separate = set(separate)
    for entry in entries:
        rows = core.marker_rows(entry)
        if rows is None:
            result.append(entry)
            continue
        kind = "gap" if entry.get("kind") == "gap" else "deletion"
        key = "gap_rows" if kind == "gap" else "deletion_rows"
        if (result and result[-1].get("kind") == kind and core.marker_rows(result[-1]) is not None
                and entry['id'] not in separate and result[-1]['id'] not in separate):
            anchor = result.pop()
            rows = anchor[key] + rows
        else:
            anchor = entry
        result.append(deletion_marker(anchor, kind, rows))
    return result


def delete_in_place(entries, selected, stamp, last_model_input_number, separate=()):
    result = []
    i = 0
    while i < len(entries):
        entry = entries[i]
        if entry["id"] not in selected:
            result.append(entry)
            i += 1
        elif entry.get("kind") in {"gap", "deletion"}:
            # Deleting a marker must not create another marker.
            i += 1
        else:
            removed = []
            while (i < len(entries) and entries[i]["id"] in selected
                   and entries[i].get("kind") not in {"gap", "deletion"}):
                removed.append(entries[i])
                i += 1
            row = {"deleted_at": stamp, "last_model_input_number": last_model_input_number,
                   "ids": [g["id"] for g in removed], "before": len(entries),
                   "bytes": sum(len(core.payload_bytes(g["items"])) for g in removed)}
            dates = [(core.parse_timestamp(g.get("time")), g.get("time")) for g in removed]
            if all(date is not None for date, _ in dates):
                row["activity_start"] = min(dates, key=lambda pair: pair[0])[1]
                row["activity_end"] = max(dates, key=lambda pair: pair[0])[1]
            numbers = [g.get('model_input_number') for g in removed if g['kind'] in (core.MODEL_ENTRY, core.NO_RESPONSE)]
            if all(numbers):
                row["model_input_numbers"] = numbers
            result.append(deletion_marker(removed[0], "gap", [row]))
    return merge_deletion_markers(result, set(separate) - set(selected))


class Session(core.Session):
    def wire_handles(self):
        # The ID stays the same when the log directory is renamed.
        handles = {self.state["id"], f"{self.path.name}-{self.state['id']}"}
        if os.environ.get("LAB_WIRE_HANDLE"):
            handles.add(os.environ["LAB_WIRE_HANDLE"])
        return handles

    @core.with_state_lock
    def receive_wire(self):
        """Append unread Wire messages to the log."""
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
        human = os.environ.get("LAB_WIRE_HUMAN", core.LOCAL.get("LAB_WIRE_HUMAN", "human"))
        for row in result["messages"]:
            incoming = row["to"] in handles and row["sender"] not in handles
            outgoing = row["sender"] in handles and row["to"] == human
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
                candidate = [core.make_text_message(
                    "[Quoted Wire peer messages]\n" + json.dumps(batch, ensure_ascii=False) +
                    "\n[End quoted Wire peer messages]")]
                size = len(core.payload_bytes(candidate))
            except (ValueError, UnicodeError, argparse.ArgumentTypeError):
                invalid += 1
                continue
            if size > WIRE_BATCH_BYTES:
                if selected:
                    break  # Leave the rest for the next input to the model.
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
        self.state = dict(previous, entries=list(previous["entries"]),
                          wire_seen_ids=[*previous.get("wire_seen_ids", []),
                                         *(r["id"] for r in selected)])
        try:
            entry = self.append_entry("peer", items, str(path))
        except BaseException:
            self.state = previous
            raise
        print(f"[Wire imported {len(selected)} message(s) into entry {entry['id']} "
              f"from {', '.join(sorted({r['sender'] for r in selected}))}; "
              "stored locally, not an acknowledgement]", flush=True)
        return len(selected)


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
        print('Use agent.load(Path("file")) for reference text; add human=True for your own message.')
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


def editable_text(entry, path):
    value = entry
    for key in path:
        if isinstance(value, str):
            value = core.parse_editable_json(value)[0]
        value = value[key]
    if not isinstance(value, str):
        raise ValueError("This section is not editable text")
    return value


def context_sections(entry):
    """F6 sections: (title, text, folded, path or None)."""
    marker = core.deletion_text(entry)
    if marker is not None:
        title = "Removed content" if entry.get("kind") == "gap" else "Deletion record"
        return [(title, marker, False, None), ("Deletion details", deletion_details(entry), True, None)]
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
                reasoning += len(core.payload_bytes(item))
            elif typ == "message":
                role = item.get("role", "message")
                title = {"user": core.entry_type(entry) if entry["kind"] not in (core.MODEL_ENTRY, core.NO_RESPONSE) else "Knight notice",
                         "assistant": "Response from model", "developer": "Developer message"}.get(role, role)
                for text, tail, record in core.message_parts(entry, item):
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
                text, tail, result = core.read_command_or_output(item)
                target = base + tail if tail else None
                if typ == "function_call":
                    add(label + "Command · " + item.get("name", "unknown"), text, True, target)
                    continue
                output = item.get("output", "")
                if isinstance(output, list):
                    for part_index, part in enumerate(output):
                        if part.get("type") == "input_image" and "image_url" in part:
                            add(label + f"Image stored · call_id: {item.get('call_id', '?')}", "", False,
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
    if entry.get("kind") in (core.MODEL_ENTRY, core.NO_RESPONSE) and core.parse_timestamp(entry.get("received_at")) is not None:
        info = entry["received_at"]
        for key, label in (("requested_service_tier", "Tier selected"), ("service_tier", "Tier served")):
            if entry.get(key) is not None:
                info += f"\n{label}: {entry[key]}"
        title = "Knight received model response" if entry["kind"] == core.MODEL_ENTRY else "Knight received an OpenAI error"
        add(title, info, False)
    notice = core.manual_edit_notice(entry)
    if notice:
        add("Human edits", notice, False)
    if entry.get('voice_file'):
        add('Local recording · ' + entry['voice_file'], '', False, ('voice_file',))
    collect(entry.get("items", []), ("items",))
    if isinstance(entry.get("raw_output"), str):
        add("raw_output · complete copy in log", entry["raw_output"], True, ("raw_output",))
    partial = entry.get("partial_output")
    if partial is not None:
        label = "Partial response from model · omitted from history sent to model"
        if isinstance(partial, list):
            collect(partial, ("partial_output",), label + " · ")
        elif isinstance(partial, str):
            add(label, partial, True, ("partial_output",))
        else:
            add(f"{label} · {len(core.payload_bytes(partial))/1024:,.1f} KiB stored (opaque)", "", True)
    if entry.get("error"):
        add("Recorded error", str(entry['error']), False)
    return sections


def context_reading_preview(sections):
    def first(text):
        lines = [s.strip() for s in text.splitlines() if s.strip()]
        lines = [s for s in lines if not s.startswith(("[Human message ", "[Reference loaded "))]
        return " ".join(lines)[:150]
    for title, text, folded, _ in sections:
        if text and not folded and title not in {"Knight received model response", "Knight received an OpenAI error", "Human edits"}:
            return first(text)
    for title, text, _, _ in sections:
        if title.startswith("Command"):
            lines = []
            for line in text.splitlines():
                line = line.strip()
                if line and not line.startswith(("set -", "cd ", "export ", "#")):
                    lines.append(line)
            return "$ " + " ".join(lines)[:145]
    for _, text, _, _ in sections:
        if text:
            return first(text)
    return "[no readable text]"


def make_context_window(owner):
    import html
    from PyQt6.QtCore import Qt, QTimer, QEventLoop, QSignalBlocker, QSaveFile, QIODevice
    from PyQt6.QtGui import QKeySequence, QShortcut, QColor, QBrush, QPalette, QTextCursor
    from PyQt6.QtWidgets import (QApplication, QDialog, QVBoxLayout, QHBoxLayout, QGridLayout,
        QLabel, QLineEdit, QComboBox, QSplitter, QTreeWidget, QTreeWidgetItem,
        QTextBrowser, QPushButton, QAbstractItemView, QMessageBox, QPlainTextEdit, QInputDialog,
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

        def highlight_entry(self, ident, reveal=False):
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

        def entry_at(self, point):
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
                ident = self.entry_at(point)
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
                                     or self.entry_at(point) not in (None, self.check_anchor))
                event.accept()
                return
            super().mouseMoveEvent(event)

        def mouseReleaseEvent(self, event):
            if event.button() == Qt.MouseButton.LeftButton and self.check_anchor is not None:
                point = event.position().toPoint()
                anchor, ident = self.check_anchor, self.entry_at(point)
                moved = self.check_moved or ((point - self.check_origin).manhattanLength()
                                             >= QApplication.startDragDistance())
                self.cancel_check_drag()
                # Drag in log order, regardless of how the list is sorted or filtered.
                order = list(self.window.entries)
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
                ident = self.entry_at(event.position().toPoint())
                if ident is not None:
                    self.window.select_shape_entry(ident)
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
            if not sizes and (value <= 0 or core.marker_rows(self.window.entries[n])):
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
            self.owner = owner
            self.ident = owner.session.state['id']
            self.checked = set()
            previous = getattr(owner, '_context_place', {})
            self.shape_height = previous.get('shape_height', 200)
            self.expanded = {n: set(parts) for n, parts in previous.get('expanded', {}).items()}
            self.changed = self._changing = False
            self.name = owner.session.path.name
            self.setWindowTitle(f"{self.name} · context")
            screen = QApplication.primaryScreen().availableGeometry()
            self.resize(min(1400, int(screen.width()*.94)), min(880, int(screen.height()*.9)))
            layout = QVBoxLayout(self)
            shape_bar = QHBoxLayout()
            self.shape_toggle = QPushButton(); self.shape_toggle.setCheckable(True)
            self.shape_toggle.setChecked(previous.get('shape_open', True))
            self.shape_summary = QLabel(); self.shape_summary.setWordWrap(True)
            shape_bar.addWidget(self.shape_toggle); shape_bar.addWidget(self.shape_summary, 1)
            self.save_shape_button = QPushButton('Save text…')
            self.save_shape_button.clicked.connect(self.save_shape_text)
            shape_bar.addWidget(self.save_shape_button)
            layout.addLayout(shape_bar)
            self.shape_view = ShapeView(self); self.shape_view.setReadOnly(True)
            self.shape_view.setLineWrapMode(QPlainTextEdit.LineWrapMode.NoWrap)
            self.shape_view.setStyleSheet("font-family: monospace;")
            self.shape_view.setMinimumHeight(48)
            self.shape_view.setToolTip("Ctrl+click toggles a check. Ctrl+drag checks a range in log order. "
                                       "Double-click opens an entry. Drag normally to copy text.")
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
            self.search = QLineEdit(); self.search.setPlaceholderText("Search text (Ctrl+F) or enter an entry ID and press Enter")
            self.search.setClearButtonEnabled(True); bar.addWidget(self.search, 1)
            self.kind = QComboBox(); self.kind.addItems(["All entries", "Human", "Responses from model / errors", "Wire", "Loaded text", "Deletion markers", "Named"])
            bar.addWidget(self.kind)
            self.order = QComboBox(); self.order.addItems(["Chronological", "Newest first", "Largest first", "Older + larger", "Newer + larger"])
            self.order.setCurrentText("Newest first")
            self.order.setToolTip("Largest first: ON rows first, then OFF, each largest to smallest. Combined orders add time and size ranks equally. OFF sizes show content if restored.")
            bar.addWidget(self.order)
            refresh = QPushButton("Refresh"); refresh.clicked.connect(self.refresh)
            bar.addWidget(refresh); lower_layout.addLayout(bar)
            self.splitter = QSplitter(Qt.Orientation.Horizontal)
            self.tree = QTreeWidget(); self.tree.setColumnCount(7)
            self.tree.setHeaderLabels(["Entry ID", "Entry created", "Input to\nmodel #", "Entry type", "Text KiB\nC ← | → O", "Reasoning KiB", "Preview"])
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
            for i, width in enumerate((80, 120, 80, 204, 108, 82, 202)):
                self.tree.setColumnWidth(i, width)
            self.tree.header().setStretchLastSection(True)
            self.tree.headerItem().setToolTip(4, "UTF-8 text if ON, excluding reasoning. Command left, output right. "
                "Bar length compares text sizes in the log. Filled = field ON, outline = field OFF, even on grey OFF rows.")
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
            self.undo_button = key_button('G', 'Undo', partial(self.undo, False))
            self.redo_button = key_button('Shift+G', 'Redo', partial(self.undo, True))
            self.save_button = key_button('Ctrl+S', 'Save switches', self.save_switches)
            switches.addWidget(self.apply_button, 0, 4)
            switches.addWidget(self.reset_button, 1, 4)
            switches.addWidget(self.smaller_button, 0, 5)
            switches.addWidget(key_button(None, 'Preview F3 input', self.preview_input), 1, 5)
            switches.addWidget(self.undo_button, 0, 6)
            switches.addWidget(self.redo_button, 1, 6)
            switches.addWidget(self.save_button, 0, 7, 2, 1)
            layout.addLayout(switches)

            bottom = QHBoxLayout()
            bottom.addWidget(key_button("Space", "Check selection", partial(self.mark_selected, True)))
            bottom.addWidget(key_button("Shift+Space", "Uncheck selection", partial(self.mark_selected, False)))
            bottom.addWidget(key_button("Ctrl+Space", "Clear all checks", self.clear_checks))
            self.name_button = QPushButton("Name checked…")
            self.name_button.clicked.connect(self.name_checked)
            bottom.addWidget(self.name_button)
            self.footer = QLabel(); self.footer.setWordWrap(True)
            self.delete_button = QPushButton("Delete checked"); self.delete_button.clicked.connect(self.delete_checked)
            bottom.addWidget(self.delete_button)
            close = QPushButton("Close"); close.clicked.connect(self.close); bottom.addWidget(close)
            layout.addLayout(bottom)
            layout.addWidget(self.footer)
            self.tree.currentItemChanged.connect(lambda current, previous: self.show_entry(current))
            self.tree.itemClicked.connect(lambda item, column: self.shape_view.highlight_entry(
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

        def jump_to_id(self):
            value = self.search.text().strip()
            if not value.isdecimal():
                return
            ident = next((n for n in self.nodes if str(n) == value), None)
            if ident is None:
                self.footer.setText(f"No entry with ID {value}.")
                return
            self.search.clear()
            self.kind.setCurrentIndex(0)
            self.select_shape_entry(ident)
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
                    raise ValueError('Choose an export file, not session.json.')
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
            rows = core.context_shape_rows(self.shape_snapshot)
            scroll = self.shape_view.verticalScrollBar().value()
            self.shape_view.setPlainText(core.shape_display(rows))
            enabled = sum(row['context_active'] for row in self.rows.values())
            self.shape_summary.setText(f"ON: {enabled:,}/{len(self.rows):,} including deletion markers")
            targets = {}
            block = self.shape_view.document().lastBlock()
            for row in reversed(rows):
                end = block.position() + block.length() - 1
                for ident, token in reversed(row):
                    for pos in range(end - len(token), end):
                        targets[pos] = ident
                    end -= len(token)
                block = block.previous()
            self.shape_view.targets = targets
            self.shape_view.verticalScrollBar().setValue(scroll)
            self.shape_view.highlight_entry(getattr(self, 'current_id', None), reveal=True)

        def select_shape_entry(self, ident):
            state = self.owner.session.state
            if state['id'] != self.ident:
                self.footer.setText('Different log open; reopen the editor.')
                return
            current = next((g for g in state['entries'] if g['id'] == ident), None)
            if not self.edits and (list(self.entries) != [g['id'] for g in state['entries']]
                    or current is None or core.payload_bytes(current) != self.fingerprints.get(ident)
                    or state['attributes'] != self.shape_snapshot['attributes']):
                self.reload()
            if ident not in self.nodes:
                self.footer.setText('Entry missing from the log. Redrew the shape.')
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
            allowed = not self._changing and not self.owner.busy
            ready = allowed and bool(self.checked)
            for button in self.digit_buttons:
                button.setEnabled(allowed)
            self.name_button.setEnabled(ready)
            self.delete_button.setEnabled(ready)
            self.smaller_button.setEnabled(ready and not self.draft)
            self.undo_button.setEnabled(allowed and bool(self.edits))
            self.redo_button.setEnabled(allowed and bool(self.undone))
            self.save_button.setEnabled(allowed and bool(self.edits))
            self.save_button.setText(f'Ctrl+S: Save ({len(self.edits)})')
            self.reset_button.setEnabled(allowed and bool(self.draft))
            self.apply_button.setEnabled(ready and bool(self.draft))
            self.apply_button.setText(f'R: Apply to {len(self.checked)} checked')
            digits = ''.join(str(int(self.draft[k])) if k in self.draft else '-' for k in ('entry', 'command', 'output'))
            self.draft_label.setText(f'Draft: {digits}\n- = unchanged')

        def switch_checked(self, choice):
            entries = {n: self.entries[n] for n in self.checked}
            off = core.off_by_field(self.shape_snapshot)
            delta, _, _ = self.owner._switch_delta(entries, off, self.draft, visibility_rule=choice)
            self.clear_draft()
            if not delta:
                self.update_footer()
                self.footer.setText("No switches changed. " + self.footer.text())
                return
            self.edits.append((core.now(), delta))
            self.undone.clear()
            self.redraw(delta)

        def undo(self, redo):
            source, destination = (self.undone, self.edits) if redo else (self.edits, self.undone)
            edit = source.pop()
            destination.append(edit)
            self.redraw(edit[1])

        def preview_input(self):
            # Use the live log, including messages added while editing. Never publish the draft.
            try:
                with self.owner.session.state_lock:
                    if self.owner.session.state['id'] != self.ident:
                        raise ValueError('Different log open; reopen the editor.')
                    agent = copy.copy(self.owner)
                    agent.session = copy.copy(agent.session)
                    agent.session.state, _ = agent._edited_switches(
                        self.edits, self.fingerprints, self.original['attributes'])
                    if agent.voice_draft is not None:
                        agent.session.state = agent._append_voice(agent.voice_draft, preview=True)
                    body = dict(agent.body(), stream=True)
            except (OSError, ValueError, KeyboardInterrupt) as error:
                self.footer.setText(str(error) or 'Preview interrupted.')
                return
            dialog = QDialog(self)
            dialog.setWindowTitle(f"F3 preview · {len(core.payload_bytes(body)):,} bytes · not sent")
            view = QPlainTextEdit(dialog)
            view.setReadOnly(True)
            view.setLineWrapMode(QPlainTextEdit.LineWrapMode.NoWrap)
            view.setPlainText(json.dumps(body, ensure_ascii=False, indent=2))
            QVBoxLayout(dialog).addWidget(view)
            dialog.resize(self.size() * .9)
            dialog.exec()
            dialog.deleteLater()
            self.activateWindow()
            self.tree.setFocus()

        def save_switches(self):
            if not self.edits:
                return True
            action = partial(self.owner._save_switches, self.edits, f'F6 switch edits: {len(self.edits)} | entries')
            return self.change_context(action, saving=True) is not False

        def finish_switches(self):
            if self._changing:
                return False
            if not self.edits:
                return True
            buttons = QMessageBox.StandardButton
            choice = QMessageBox.question(self, 'Unsaved switches',
                f'Save switch edits to session.json? ({len(self.edits)} pending)',
                buttons.Save | buttons.Discard | buttons.Cancel, buttons.Cancel)
            self.activateWindow()
            if choice == buttons.Save:
                return self.save_switches()
            if choice == buttons.Discard:
                self.edits.clear()
                self.undone.clear()
                self.redraw()
                return True
            return False

        def refresh(self):
            if self.finish_switches():
                self.reload()

        def name_checked(self):
            names = {self.rows[n]['label'] for n in self.checked}
            name, ok = QInputDialog.getText(self, "Name checked entries", "Name (leave blank to clear):",
                                            text=names.pop() if len(names) == 1 else '')
            if ok:
                self.change_context(partial(self.owner.name_entries, self.checked, name))

        def change_context(self, action, *, saving=False, deleting=False):
            expected = self.fingerprints
            if self._changing or (not saving and not self.finish_switches()):
                return False
            focus = self.focusWidget()
            self._changing = True
            self.setEnabled(False)
            session = self.owner.session
            wrote = False
            message = ''
            try:
                QApplication.processEvents(QEventLoop.ProcessEventsFlag.ExcludeUserInputEvents)
                with session.state_lock:
                    previous = session.state
                    if previous['id'] != self.ident:
                        raise ValueError('Different log open; reopen the editor.')
                    try:
                        return action(expected=expected, expected_attributes=self.original['attributes'])
                    finally:
                        wrote = session.state is not previous
            except (Exception, KeyboardInterrupt) as error:
                message = str(error) or 'Context change interrupted.'
                return False
            finally:
                self._changing = False
                self.setEnabled(True)
                if wrote:
                    self.changed = True
                    if deleting:
                        self.checked.clear()  # A marker can reuse the deleted ID.
                    self.reload()
                self.update_controls()
                if message:
                    self.footer.setText(message)
                if focus is not None:
                    focus.setFocus()

        def reload(self):
            with self.owner.session.state_lock:
                self.original = copy.deepcopy(self.owner.session.state)
            self.edits, self.undone = [], []
            self.entries = {g['id']: g for g in self.original['entries']}
            self.fingerprints = {n: core.payload_bytes(g) for n, g in self.entries.items()}
            self.checked.intersection_update(self.entries)
            self.rows = {}
            self.parts = {}
            self.terms = {}
            self.redraw()

        def redraw(self, delta=None):
            current = self.tree.currentItem()
            anchor = current.data(0, Qt.ItemDataRole.UserRole) if current else None
            scroll = self.tree.verticalScrollBar().value()
            reading_scroll = self.reader.verticalScrollBar().value()
            snapshot = core.apply_switch_edits(self.original, self.edits) if self.edits else self.original
            self.shape_snapshot = snapshot
            previous = self.rows
            if delta and 'entry' not in delta:
                # Changing command/output text visibility cannot move a turn boundary.
                off = core.off_by_field(snapshot)
                changed = set().union(*delta.values())
                for n in changed:
                    self.rows[n].update(core.count_entry_bytes(self.entries[n], off))
            else:
                history = core.prepare_history_by_entry(snapshot)
                self.rows = core.measure_entries(snapshot, history, same_text=previous)
                changed = {n for n in self.rows if self.rows[n] != previous.get(n)}
                self.last_switch = {}
                for edit in snapshot.get('switch_edits', []):
                    for direction in ('on', 'off'):
                        for n in edit[direction]:
                            self.last_switch[n] = direction.upper() + ' at ' + edit['at']
                self.render_shape()
            self.item_delegate.maximum = max((r['content_bytes'] for r in self.rows.values()), default=0)
            if not self.parts:
                largest_field = 1
                for n, entry in self.entries.items():
                    sizes = self.rows[n]['field_bytes']
                    self.parts[n] = context_sections(entry)
                    text = "\n".join(part[1] for part in self.parts[n])
                    self.terms[n] = (self.rows[n]['label'] + "\n" + text).casefold()
                    largest_field = max(largest_field, max(sizes.values(), default=0))
                self.item_delegate.field_scale = math.log2(1 + largest_field / 128)
            if previous and self.order.currentText() in ('Newest first', 'Chronological'):
                # No rows move in these orders. Keep the highlight and scrollbar in place.
                with QSignalBlocker(self.tree):
                    self.draw_rows(changed)
                self.show_entry(current)
                self.update_footer()
                return
            self.populate(anchor, scroll)
            if anchor is not None and getattr(self, "current_id", None) == anchor:
                self.reader.verticalScrollBar().setValue(reading_scroll)

        def populate(self, anchor=None, scroll=None):
            current = self.tree.currentItem()
            highlighted = {item.data(0, Qt.ItemDataRole.UserRole) for item in self.tree.selectedItems()}
            first_load = not self.tree.topLevelItemCount()
            if anchor is None and current:
                anchor = current.data(0, Qt.ItemDataRole.UserRole)
            if scroll is None:
                scroll = self.tree.verticalScrollBar().value()
            ids = list(self.entries)
            order = self.order.currentText()
            if order in ("Newest first", "Newer + larger"):
                ids.reverse()
            if order == "Largest first":
                ids.sort(key=lambda n: self.rows[n]['content_bytes'], reverse=True)
                ids.sort(key=lambda n: self.rows[n]['context_active'], reverse=True)
            elif order in ("Newer + larger", "Older + larger"):
                time_rank = {n: rank for rank, n in enumerate(ids)}
                ids.sort(key=lambda n: self.rows[n]['content_bytes'], reverse=True)
                size_rank = {n: rank for rank, n in enumerate(ids)}
                ids.sort(key=lambda n: time_rank[n] + size_rank[n])
            self.tree.blockSignals(True)
            self.tree.clear(); self.nodes = {}
            for n in ids:
                g = self.entries[n]
                stamp = (g.get('time') or '?')[:16].replace('T', ' ')
                item = QTreeWidgetItem([str(n), stamp, str(g.get("model_input_number") or ""), "", "", "", ""])
                item.setData(0, Qt.ItemDataRole.UserRole, n)
                item.setFlags(item.flags() | Qt.ItemFlag.ItemIsUserCheckable)
                item.setCheckState(0, Qt.CheckState.Checked if n in self.checked else Qt.CheckState.Unchecked)
                self.tree.addTopLevelItem(item); self.nodes[n] = item
            self.draw_rows(set(ids))
            self.tree.blockSignals(False)
            if anchor in self.nodes:
                self.tree.setCurrentItem(self.nodes[anchor])
            self.apply_filter()
            if not first_load:
                for n, item in self.nodes.items():
                    item.setSelected(n in highlighted)
            self.tree.verticalScrollBar().setValue(scroll)

        def draw_rows(self, ids):
            label_counts = {}
            for n, row in self.rows.items():
                label = row['label']
                if label:
                    on, total = label_counts.get(label, (0, 0))
                    label_counts[label] = (on + int(row['context_active']), total + 1)
                    ids.add(n)  # Other rows sharing this label display its count too.
            for n in ids:
                g, r, item = self.entries[n], self.rows[n], self.nodes[n]
                kind = core.entry_type(g)
                preview = context_reading_preview(self.parts[n])
                for field, badge in (('output_off', 'O:off'), ('command_off', 'C:off')):
                    if r[field]:
                        preview = badge + ' ' + preview
                label = r['label']
                if label:
                    on, total = label_counts[label]
                    kind = '* ' + kind
                    preview = f'[{label}: {on}/{total} ON] {preview}'
                if not r['context_active']:
                    kind += ' OFF'
                item.setText(3, kind)
                item.setText(4, f"{r['content_bytes']/1024:,.1f}")
                item.setText(5, f"{r['reasoning_bytes']/1024:,.1f}")
                item.setText(6, preview)
                brush = QBrush() if r['context_active'] else QBrush(QColor('#888888'))
                for column in range(7):
                    item.setForeground(column, brush)

        def matches_kind(self, n):
            entry = self.entries[n]
            kind = self.kind.currentText()
            if kind == 'All entries':
                return True
            if kind == 'Named':
                return bool(self.rows[n]['label'])
            kinds = {'Human': ('human', 'human-file'), 'Responses from model / errors': (core.MODEL_ENTRY, core.NO_RESPONSE), 'Wire': ('peer',),
                     'Loaded text': ('reference',), 'Deletion markers': ('gap', 'deletion')}
            return entry['kind'] in kinds[kind]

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
            if item is None:
                self.current_id = None
                self.reader_key = None
                self.shape_view.highlight_entry(None)
                self.reader.setPlainText("No matching entry.")
                self.reader.setExtraSelections([])
                return
            n = item.data(0, Qt.ItemDataRole.UserRole)
            same_entry = getattr(self, 'current_id', None) == n
            previous_cursor = self.reader.textCursor()
            anchor, position = previous_cursor.anchor(), previous_cursor.position()
            scroll = self.reader.verticalScrollBar().value(), self.reader.horizontalScrollBar().value()
            self.current_id = n
            self.shape_view.highlight_entry(n, reveal=True)
            g, r = self.entries[n], self.rows[n]
            esc = lambda t: html.escape(str(t).encode('utf-8', 'replace').decode('utf-8'))
            query = self.search.text().strip().casefold()
            if n not in self.expanded:
                self.expanded[n] = set()
                for i, (_, text, folded, path) in enumerate(self.parts[n]):
                    if text and folded:
                        self.expanded[n].add(path or i)
            expanded = self.expanded[n]
            chunks = ["<style>body{font-family:sans-serif;font-size:11pt;} pre, .body{white-space:pre-wrap;font-family:monospace;} h3{margin-bottom:6px;} a{text-decoration:none;}</style>"]
            heading = core.entry_heading(g)
            label = "Text" if r['context_active'] else "Text if ON"
            heading += f" · {label}: {r['content_bytes']:,} B ({r['content_bytes']/1024:,.1f} KiB) · Reasoning: {r['reasoning_bytes']/1024:,.1f} KiB"
            if not r['context_active']:
                heading += " · WHOLE ENTRY OFF"
            if n in self.last_switch:
                heading += " · Last switch for this ID: " + self.last_switch[n]
            for field, size in r['field_bytes'].items():
                switch = 'OFF' if r[field.lower() + '_off'] else 'ON'
                heading += f" · {field} {switch} ({size:,} B in log)"
            if r['label']:
                heading += " · " + r['label']
            chunks.append(f"<p>{esc(heading)}</p>")
            for index, (title, text, folded, path) in enumerate(self.parts[n]):
                editable = path is not None
                actions = {'image_url': 'Remove image', 'voice_file': 'Detach audio'}
                action = actions.get(path[-1], 'Edit') if editable else None
                edit_link = f' <a href="edit:{index}">{action}</a>' if editable else ''
                field = title.partition(' · ')[0]
                if field in r['field_bytes'] and (not r['context_active'] or r[field.lower() + '_off']):
                    title = 'OFF for model · ' + title
                if not text and action != 'Edit':
                    chunks.append(f"<p><i>{esc(title)}</i>{edit_link}</p>"); continue
                opened = not folded or (path or index) in expanded or (query and query in text.casefold())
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
            n = self.current_id
            if n not in self.parts or not 0 <= index < len(self.parts[n]):
                return False
            title, _, _, path = self.parts[n][index]
            if path is None:
                return False
            if path == ('voice_file',):
                answer = QMessageBox.question(self, "Detach audio", f"Detach audio from entry {n} in this log? "
                    "The file stays on disk. Other copies and the model's text stay intact.",
                    QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.Cancel, QMessageBox.StandardButton.Cancel)
                if answer == QMessageBox.StandardButton.Yes:
                    return self.change_context(partial(self.owner.remove_voice, n))
                return False
            if path[-1] == 'image_url':
                answer = QMessageBox.question(self, "Remove image", f"Remove this image from entry {n}?\n"
                    "The entry, result text and original file stay. " + self.checkpoint_message(),
                    QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.Cancel, QMessageBox.StandardButton.Cancel)
                if answer != QMessageBox.StandardButton.Yes:
                    return False
                text = None
            else:
                dialog = QInputDialog(self)
                dialog.setWindowTitle(f"Edit entry {n} · {title}")
                dialog.setLabelText("Edit text in the log. Knight will not run the command.")
                dialog.setOption(QInputDialog.InputDialogOption.UsePlainTextEditForTextInput)
                dialog.setStyleSheet("QPlainTextEdit { font-family: monospace; }")
                dialog.setTextValue(editable_text(self.entries[n], path))
                dialog.setOkButtonText("Save")
                dialog.resize(min(1000, self.width()), min(700, self.height()))
                accepted = dialog.exec()
                text = dialog.textValue()
                dialog.deleteLater()
                if not accepted:
                    return False
            return self.change_context(partial(self.owner.edit_context, n, path, text))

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
            key = self.parts[n][index][3] or index
            if key in opened: opened.remove(key)
            else: opened.add(key)
            scroll = self.reader.verticalScrollBar().value()
            self.show_entry(self.tree.currentItem())
            self.reader.verticalScrollBar().setValue(scroll)

        def check_changed(self, item, column):
            if column != 0:
                return
            n = item.data(0, Qt.ItemDataRole.UserRole)
            if item.checkState(0) == Qt.CheckState.Checked: self.checked.add(n)
            else: self.checked.discard(n)
            self.update_footer()

        def set_checks(self, ids, checked):
            ids = set(ids) & self.nodes.keys()
            if checked: self.checked.update(ids)
            else: self.checked.difference_update(ids)
            with QSignalBlocker(self.tree):
                for n in ids:
                    self.nodes[n].setCheckState(0, Qt.CheckState.Checked if checked else Qt.CheckState.Unchecked)
            self.update_footer()

        def mark_selected(self, checked):
            ids = [item.data(0, Qt.ItemDataRole.UserRole) for item in self.tree.selectedItems()]
            self.set_checks(ids, checked)

        def clear_checks(self):
            self.set_checks(self.checked, False)

        def update_footer(self):
            self.shape_view.highlight_entry(getattr(self, 'current_id', None))
            self.tree.viewport().update()
            hidden = sum(self.nodes[n].isHidden() for n in self.checked)
            size = sum(self.rows[n]['content_bytes'] for n in self.checked)
            message = f"{len(self.checked)} checked · Text if ON: {size:,} B ({size/1024:,.1f} KiB)"
            if hidden: message += f" · {hidden} outside this filter"
            pending = self.shape_snapshot.get('context_changes', {})
            if pending.get('on') or pending.get('off'):
                message += f" · entry switches for next input to model: {len(pending.get('on', []))} ON / {len(pending.get('off', []))} OFF"
            if self.edits: message = f"Unsaved switch edits: {len(self.edits)} · " + message
            elif self.changed: message += " · wrote session.json"
            self.footer.setText(message)
            self.delete_button.setText(f"Delete checked ({len(self.checked)})")
            self.update_controls()

        def checkpoint_message(self):
            if self.owner.session.config["git_enabled"]:
                return "Knight makes a local Git checkpoint first."
            return "Git is off. Knight will not back up this edit."

        def confirm_delete(self, ids):
            box = QMessageBox(self); box.setWindowTitle("Delete context entries")
            box.setTextFormat(Qt.TextFormat.PlainText)
            box.setText(f"Delete {len(ids)} checked entries from {self.name}?")
            kinds = {}
            for n in ids:
                k = core.entry_type(self.entries[n]); kinds[k] = kinds.get(k, 0) + 1
            audio = sum('voice_file' in self.entries[n] for n in ids)
            warning = f"Detach {audio} recording(s) from this log. Files stay on disk.\n" if audio else ""
            box.setInformativeText(", ".join(f"{k}: {v}" for k, v in kinds.items()) +
                "\nWhole entries are removed, including their commands and results.\n" + warning + self.checkpoint_message())
            box.setDetailedText("\n".join(f"Entry {n}: {context_reading_preview(self.parts[n])}" for n in ids))
            box.setStandardButtons(QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.Cancel)
            box.button(QMessageBox.StandardButton.Yes).setText("Delete")
            box.setDefaultButton(QMessageBox.StandardButton.Cancel)
            return box.exec() == QMessageBox.StandardButton.Yes

        def delete_checked(self):
            ids = [n for n in self.entries if n in self.checked]
            if ids and self.confirm_delete(ids):
                self.change_context(partial(self.owner.delete, ids, push=False), deleting=True)

        def done(self, result):
            if not self.finish_switches():
                return
            self.owner._context_place = {'shape_open': self.shape_toggle.isChecked(),
                                         'shape_height': self.vertical_splitter.sizes()[0] if self.shape_toggle.isChecked() else self.shape_height,
                                         'expanded': {n: set(parts) for n, parts in self.expanded.items()
                                                      if n in self.entries}}
            super().done(result)
    return ContextWindow()


def open_context_window(owner):
    """Switches stay in F6 until saved. Push committed edits when the window closes."""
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
    """Queue messages and one run. The console writes session.json."""
    def __init__(self, session):
        self.session = session
        self.path = pulse_socket_path(session.state_path)
        self.info = dict(session_id=session.state['id'], session_path=str(session.state_path.resolve()),
                         name=session.path.name, pid=os.getpid(), model=session.config['model'],
                         effort=session.config['effort'], tier=session.config.get('service_tier', 'default'),
                         calls=session.state['last_model_input_number'], cwd=session.state['cwd'])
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
                    self.path.unlink()  # The socket refused the connection and we hold the log file lock.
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

    def handle(self, message):
        if not isinstance(message, dict) or message.get('session_id') != self.info['session_id']:
            return {'ok': False, 'error': 'Wrong agent ID'}
        with self.lock:
            op = message.get('op')
            if op == 'status':
                self.info.update(calls=self.session.state['last_model_input_number'], cwd=self.session.state['cwd'],
                                 model=self.session.config['model'], effort=self.session.config['effort'],
                                 tier=self.session.config.get('service_tier', 'default'))
                state = 'running' if self.running else 'ready'
                if self.pausing:
                    state = 'pausing'
                elif self.holding:
                    state = 'holding' if self.running and not self.waiting else 'held'
                return dict(self.info, ok=True, state=state, running=self.running, queued=self.pending,
                            last=self.last, guarded_pulse_version=1, hold_version=1,
                            accepts_pulses=True, idle_guard=self.idle_guard())
            if self.closed:
                return {'ok': False, 'error': 'Remote control is closing'}
            if op == 'text':
                kind, text = message.get('kind'), message.get('text')
                if kind not in ('human', 'peer') or not isinstance(text, str) or not text.strip():
                    return {'ok': False, 'error': 'Expected human/peer kind and nonempty text'}
                self.messages.append((kind, text))
                self.generation += 1
                self.signal()
                return {'ok': True, 'state': 'queued in memory'}
            if op in ('hold', 'resume'):
                if self.pausing:
                    return {'ok': False, 'error': 'Run is ending; start another run first'}
                holding = op == 'hold'
                if self.holding != holding:
                    self.holding = holding
                    self.generation += 1
                self.signal()
                return {'ok': True, 'holding': holding,
                        'note': 'hold before the next pulse; current work finishes' if holding else
                                'continue remaining pulses; no new allocation'}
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
                        'pause': 'after Knight receives the model response and finishes any command'}
            if op not in ('pulse', 'pulse_if_idle'):
                return {'ok': False, 'error': 'Use text, status, pulse, pulse_if_idle, hold, resume, cancel or pause'}
            count, ident = message.get('count'), message.get('request_id')
            if type(count) is not int or count <= 0 or not isinstance(ident, str) or not re.fullmatch(r'[0-9a-f]{32}', ident):
                return {'ok': False, 'error': 'Expected a positive pulse count and a control ID'}
            guard = message.get('guard') if op == 'pulse_if_idle' else None
            if op == 'pulse_if_idle' and (
                    not isinstance(guard, dict) or set(guard) != {'instance', 'generation', 'calls'}
                    or not isinstance(guard['instance'], str)
                    or not re.fullmatch(r'[0-9a-f]{32}', guard['instance'])
                    or any(type(guard[k]) is not int or guard[k] < 0 for k in ('generation', 'calls'))):
                return {'ok': False, 'error': 'Expected the idle guard from status'}
            if ident in self.seen:
                prior = self.seen[ident]
                if prior['count'] != count or prior.get('guard') != guard:
                    return {'ok': False, 'error': 'Control ID reused with different count or guard'}
                return dict(ok=True, duplicate=True, request=prior)
            # Keep the lock between checking for idle and queuing the run.
            if op == 'pulse_if_idle' and (
                    self.pausing or self.holding or self.running is not None or self.pending is not None
                    or guard != self.idle_guard()):
                return {'ok': False, 'error': 'Idle guard changed or console is busy; no run accepted'}
            if self.pausing:
                return {'ok': False, 'error': 'Current run is ending; wait for it to finish'}
            if self.pending is not None:
                return {'ok': False, 'error': 'One run is already queued; cancel it first', 'queued': self.pending}
            job = {'request_id': ident, 'count': count, 'received_at': core.now()}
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

    def before_pulse(self, receive=None):
        """Wait without sending input to the model."""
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
                            print('RESUMED — remaining pulses continue.', flush=True)
                        return True
                if not announced:
                    print('HELD — no input sent to model. Send your message, then resume the run.', flush=True)
                    announced = True
                select.select([self.reader], [], [], .1)
                try:
                    self.reader.recv(4096)
                except BlockingIOError:
                    pass
        finally:
            with self.lock:
                self.waiting = False

    def progress(self, pulse, input_number):
        with self.lock:
            self.info['calls'] = input_number
            if self.running:
                self.running = dict(self.running, pulse=pulse)

    def finish(self, input_number, attempted, outcome):
        with self.lock:
            self.info['calls'] = input_number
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
            print(f"Cancelled queued run {pending['request_id']}; console control closed.", flush=True)


class Microphone:
    def __init__(self):
        if not core.shutil.which('ffmpeg'):
            raise OSError('Install ffmpeg before using F2')
        self.folder = core.TemporaryDirectory()
        self.path = Path(self.folder.name) / 'voice.wav'
        self.process = subprocess.Popen(
            ['pw-record', '--rate', '16000', '--channels', '1', '--format', 's16',
             '--sample-count', str(120 * 16000), str(self.path)],
            stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.PIPE,
            start_new_session=True)

    def stop(self, keep=False):
        import wave
        try:
            if self.process.poll() is None:
                self.process.send_signal(signal.SIGINT)
            try:
                _, errors = self.process.communicate(timeout=4)
            except subprocess.TimeoutExpired:
                self.process.kill()
                self.process.communicate()
                if keep:
                    raise ValueError('Recorder did not stop cleanly')
            if keep:
                if self.process.returncode not in (0, -signal.SIGINT) or not self.path.is_file():
                    raise ValueError(errors.decode(errors="replace").strip() or "No recording from pw-record")
                with wave.open(str(self.path), 'rb') as wav:
                    if not wav.getnframes():
                        raise ValueError('Empty recording')
                clip = self.path.with_suffix('.ogg')
                subprocess.run(['ffmpeg', '-nostdin', '-v', 'error', '-i', str(self.path),
                                '-c:a', 'libopus', '-b:a', '24k', '-application', 'voip', str(clip)],
                               stderr=subprocess.PIPE, check=True, timeout=10)
                return core.read_voice(clip)
        except (wave.Error, EOFError) as error:
            raise ValueError('No usable audio from pw-record') from error
        finally:
            self.folder.cleanup()


class Knight(core.Knight):
    wrapper = "knight.py"

    def __init__(self, session):
        super().__init__(session)
        self.endpoint = PulseControl(session)
        self.voice_draft = None
        self.saving_voice = False

    def _append_voice(self, voice, *, preview=False):
        result = super()._append_voice(voice, preview=preview)
        if not preview and voice is self.voice_draft:
            self.voice_draft = None
            self.saving_voice = False
        return result

    def prepare_input_and_entry_ids(self, mode, remaining, voice=None):
        self.session.receive_wire()
        return super().prepare_input_and_entry_ids(mode, remaining, voice)

    def step(self, mode, remaining=1, *, voice=None):
        if mode == "PULSE" and self.endpoint.running:
            done = self.pulse_total - remaining
            self.endpoint.progress(done, self.session.state['last_model_input_number'])
            if not self.endpoint.before_pulse(self.save_queued_messages):
                return False
            self.endpoint.progress(done + 1, self.session.state['last_model_input_number'])
        self.save_queued_messages()
        try:
            return super().step(mode, remaining, voice=voice)
        finally:
            self.save_queued_messages()

    def watch_input_tokens(self, closed):
        counter = core.API(timeout=20)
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
                try:
                    body = self.body()
                except (ValueError, OSError) as error:
                    self.token_status = str(error)
                    counted = saved
                    continue
                if any(core.has_voice(item) for item in reversed(body['input']) if item.get('role') == 'user'):
                    last = next((g for g in reversed(self.session.state['entries'])
                                 if isinstance(g.get('input_tokens_counted'), int)), None)
                    self.token_status = "Audio in history · F3/F4 recount"
                    if last:
                        self.token_status = f"Last input to model #{last['model_input_number']}: {last['input_tokens_counted']:,} tokens · " + self.token_status
                    counted = saved
                    continue
            self.token_status = "Input tokens: counting…"
            try:
                counter.key = self.api.key
                total = counter.count_input_tokens(body)
                text = f"Input tokens: {total:,}"
            except (core.APIError, OSError, ValueError) as error:
                text = f"Input tokens: unavailable — {str(error).splitlines()[0][:80]}"
            with self.session.state_lock:
                counted = saved
                if (not closed.is_set() and not self.busy and self.endpoint.running is None
                        and self.session.state_path.stat().st_mtime_ns == saved):
                    self.token_status = text

    @core.with_state_lock
    def save_queued_messages(self):
        endpoint = self.endpoint
        while True:
            with endpoint.lock:
                if not endpoint.messages:
                    return
                kind, text = endpoint.messages[0]
            display = self.save_message(text, kind)
            with endpoint.lock:
                del endpoint.messages[0]
            if display:
                print(display, flush=True)

    @core.with_state_lock
    def edit_context(self, entry_id, path, text, expected=None, push=False, *, expected_attributes=None):
        """With Git enabled, checkpoint the original before editing text or removing an image."""
        s = self.session
        if isinstance(expected, bytes):
            expected = {entry_id: expected}
        entries = self._edit_targets([entry_id], expected, expected_attributes)
        entry = entries[entry_id]
        path = tuple(path)
        targets = {p: title for title, _, _, p in context_sections(entry) if p is not None}
        if path not in targets or path == ('voice_file',):
            raise ValueError("Choose an editable text section")
        if path[-1] == 'image_url':
            if text is not None:
                raise ValueError("Use Remove image for this section")
            replacement = core.replace_text_at_path(entry, path[:-1], {"type": "input_text", "text": IMAGE_REMOVED})
            label = "Image removed"
        else:
            if not isinstance(text, str) or "\x00" in text:
                raise ValueError("Choose editable text")
            if editable_text(entry, path) == text:
                return False
            replacement = core.replace_text_at_path(entry, path, text)
            label = targets[path].split(" · ")[0]
        self.record_git(f"before edit entry {entry_id}", required=True)
        stamp = core.now()
        replacement['human_edits'] = [row for row in replacement.get('human_edits', [])
                                      if row.get('path') != list(path)]
        replacement['human_edits'].append({'path': list(path), 'at': stamp, 'label': label})
        updated = [replacement if g is entry else g for g in s.state['entries']]
        self._save_context_change(dict(s.state, entries=updated), f"after edit entry {entry_id}", push)
        return True

    @core.with_state_lock
    def delete(self, ids, *, push=True, expected=None, expected_attributes=None):
        selected = self._edit_targets(ids, expected, expected_attributes)
        previous = self.session.state
        event = 'delete ' + ' '.join(map(str, selected))
        self.record_git('before ' + event, required=True)
        attributes = previous['attributes']
        labels = {n: name for n, name in attributes['labels'].items() if int(n) not in selected}
        off = {field: [n for n in ids if n not in selected] for field, ids in attributes['off'].items()}
        separate = set(off['entry']) | set(map(int, labels))
        remaining = delete_in_place(previous['entries'], set(selected), core.now(), previous['last_model_input_number'], separate)
        state = dict(previous, entries=remaining, attributes=dict(attributes, off=off, labels=labels))
        if 'context_changes' in previous:
            state['context_changes'] = {k: [n for n in ids if n not in selected]
                                        for k, ids in previous['context_changes'].items()}
        self._save_context_change(state, 'after ' + event, push)
        print('Deleted selection:', ', '.join(map(str, sorted(selected))))

    def run(self, pulses, job=None, *, voice=None):
        if type(pulses) is not int or pulses <= 0:
            raise ValueError("Use a positive number of pulses")
        self.starting_input_number = self.session.state['last_model_input_number']
        if job is None:
            with self.endpoint.lock:
                self.endpoint.running = dict(count=pulses, pulse=0, request_id='local')
        suffix = '' if job is None else f" | human-control {job['request_id']}"
        return super().run(pulses, suffix, voice=voice)

    def finish_run(self, pulses, suffix, completed):
        number = self.session.state['last_model_input_number']
        self.endpoint.finish(number, number - self.starting_input_number, 'finished' if completed else 'paused/error')
        super().finish_run(pulses, suffix, completed)

    def service(self):
        self.save_queued_messages()
        job = self.endpoint.take()
        if job is None:
            return
        try:
            self.run(job['count'], job=job)
        except (ValueError, OSError, core.APIError) as error:
            print("Error:", error)

    def close(self):
        try:
            self.endpoint.close()
            self.save_queued_messages()
        finally:
            super().close()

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
        self.api.require_key()
        actions = queue.Queue()
        closed, working = threading.Event(), threading.Event()
        python = InteractiveConsole(dict(vars(core) | globals(), agent=self, session=self.session))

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
            pulse_count = Buffer(document=Document('10'), multiline=False)
            mic = None
            recording_failed = False
            @bindings.add('f2')
            def record_voice(event):
                nonlocal mic, recording_failed
                if mic or self.voice_draft:
                    return
                recording_failed = True
                if self.session.config['model'] != core.VOICE_MODEL:
                    print(f'F2 needs {core.VOICE_MODEL}. No recording started.', flush=True)
                    return
                try:
                    mic = Microphone()
                except OSError as error:
                    print('Microphone:', error, flush=True)

            @bindings.add('enter', filter=Condition(lambda: mic is not None), eager=True)
            def finish_recording(event):
                nonlocal mic, recording_failed
                try:
                    self.voice_draft = mic.stop(keep=True)
                    recording_failed = False
                except (OSError, ValueError, subprocess.SubprocessError) as error:
                    print('Voice:', error, flush=True)
                finally:
                    mic = None

            @bindings.add('escape', filter=Condition(lambda: bool(mic or self.voice_draft or recording_failed)), eager=True)
            def discard_recording(event):
                nonlocal mic, recording_failed
                if self.saving_voice:
                    return
                recording_failed = False
                if mic:
                    mic.stop()
                    mic = None
                self.voice_draft = None
                print('Voice discarded.', flush=True)

            def send_voice(action, voice):
                try:
                    action(voice=voice)
                finally:
                    if self.voice_draft is voice:  # Not written yet. Keep it for another try.
                        self.saving_voice = False

            def submit(action):
                if mic or recording_failed or self.saving_voice:
                    return
                if self.voice_draft:
                    self.saving_voice = True
                    actions.put(partial(send_voice, action, self.voice_draft))
                else:
                    actions.put(action)

            @bindings.add('f3')
            def reply(event):
                submit(self.reply)
            @bindings.add('f5')
            def show_last_reply(event):
                heading, newline, text = self.last_reply.partition("\n")
                print(core.terminal_style("38;2;255;112;112") + "\n" + heading + core.terminal_style("97") + newline + text + core.terminal_style("0"), flush=True)
            @bindings.add('pageup')
            @bindings.add('pagedown')
            def scroll_reply(event):
                direction = -1 if event.key_sequence[0].key == 'pageup' else 1
                reply_pane.vertical_scroll = max(0, reply_pane.vertical_scroll + direction)
            @bindings.add('f4')
            def run(event):
                try:
                    count = int(pulse_count.text)
                    if count <= 0:
                        raise ValueError
                except ValueError:
                    print('Pulses must be a positive integer.', flush=True)
                    event.app.layout.focus(pulse_count)
                    return
                submit(partial(self.run, pulses=count))
            @bindings.add('tab')
            def switch_field(event):
                event.app.layout.focus(prompt.default_buffer if event.app.layout.has_focus(pulse_count) else pulse_count)
            @bindings.add('enter', filter=has_focus(pulse_count))
            def finish_count(event):
                event.app.layout.focus(prompt.default_buffer)

            prompt = PromptSession(key_bindings=bindings)
            prompt.layout.current_window.style = "fg:#e6c478"
            count_control = BufferControl(pulse_count, input_processors=[BeforeInput('Pulses: ')])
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

            reply_window = Window(FormattedTextControl(reply_text), height=lambda: reply_pane.max_available_height,
                                  wrap_lines=True, style="fg:ansiwhite")

            def reply_height():
                size = prompt.app.output.get_size()
                return min(max(1, size.rows // 3), reply_pane.max_available_height)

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
                below = "More below · PgDn" if reply_pane.vertical_scroll + reply_height() < reply_pane.max_available_height else ""
                return " | ".join(part for part in (above, below) if part)

            hint = ConditionalContainer(Window(FormattedTextControl(reply_hint), height=1,
                                              style="fg:#ff7070"), filter=Condition(lambda: bool(reply_hint())))
            pinned_reply = ConditionalContainer(HSplit([reply_pane, hint]), filter=~is_done)
            def token_line_text():
                return self.token_status + (" · excludes voice draft" if mic or self.voice_draft else "")
            token_line = Window(FormattedTextControl(token_line_text), height=1, style="fg:#e6c478")
            prompt.layout.container = HSplit([pinned_reply, token_line, Window(count_control, height=1, style="fg:#ff7070"), prompt.layout.container])

            def toolbar():
                if mic:
                    status = 'Mic ON' if mic.process.poll() is None else 'Mic stopped'
                    return f'{status} | Enter: finish | Esc: discard | 2 min max'
                if self.saving_voice:
                    return 'Waiting to save recording…'
                if recording_failed:
                    return 'Recording failed | F3/F4 blocked | F2: retry | Esc: resume history (may include previous audio)'
                if self.voice_draft:
                    return 'Voice ready locally | F3: send for reply | F4: send and run | Esc: discard'
                state = 'working' if working.is_set() else 'ready'
                with self.endpoint.lock:
                    run = self.endpoint.running
                    progress = f"Pulse {run['pulse']}/{run['count']}" if run else state
                mode = "Python" if python_mode else "Text"
                return f"{self.session.path.name} / {self.session.state['id']} | {mode} | {progress} | waiting: {actions.qsize()} | Tab pulses | F2 mic | F3 reply | F4 run | F5 Show last reply | F6 context | F7 Add files | F8 Python"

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
                            prefix = "text:"
                            if python_mode:
                                prefix = "... " if python.buffer else ">>> "
                            line = prompt.prompt("\n" + prefix, inputhook=wake, default=draft,
                                                 bottom_toolbar=toolbar, refresh_interval=.2, handle_sigint=False)
                            if line is None:
                                draft = prompt.default_buffer.text
                                self.save_queued_messages()
                                continue
                            draft = ""
                            if python_mode:
                                actions.put(partial(python.push, line))
                            elif line.strip():
                                self.record(line)
                        except EOFError:
                            break
                        except KeyboardInterrupt:
                            if mic or self.voice_draft or recording_failed:
                                discard_recording(None)
                            elif working.is_set():
                                os.kill(os.getpid(), signal.SIGINT)
                            else:
                                if python_mode:
                                    actions.put(python.resetbuffer)
                                print("Input cancelled.", flush=True)
                        except (ValueError, OSError, core.APIError) as error:
                            print("Error:", error, flush=True)
                finally:
                    if mic:
                        mic.stop()
                    self.voice_draft = None
                    closed.set()
                    self.pause = True
                    self.endpoint.handle({'session_id': self.session.state['id'], 'op': 'pause'})

        self.status()
        print("F2 mic: Enter finishes, Esc discards. F3 replies. Tab edits Pulses; F4 starts a run. F5 Show last reply; PgUp/PgDn scroll the pinned reply. F6 context; F7 Add files; F8 Python (agent/session); Ctrl-D closes.", flush=True)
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
                except (ValueError, OSError, core.APIError) as error:
                    print("Error:", error, flush=True)
                finally:
                    working.clear()
        finally:
            closed.set()
            self.endpoint.signal()
            reader.join()


def main():
    core.main(Session, Knight)


if __name__ == "__main__":
    main()
