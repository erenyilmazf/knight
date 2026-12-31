#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-3.0-only
"""Rename Knight log fields (formats 1–3 to 4). Preview unless --write is given."""
import argparse
import fcntl
import json
import os
from pathlib import Path
from tempfile import NamedTemporaryFile


def convert_v1(state):
    if state.get('format') != 1 or 'off' in state or state.get('memories'):
        raise ValueError('Expected a format 1 Knight log with independent entry switches')
    groups = state['groups']
    ids = {g['id'] for g in groups}
    if len(ids) != len(groups) or any(type(n) is not int or n < 1 for n in ids):
        raise ValueError('Expected unique positive entry IDs')
    hidden = state.get('off_groups', [])
    if not isinstance(hidden, list) or any(type(n) is not int for n in hidden):
        raise ValueError('Invalid off_groups list')
    off = {'entry': sorted(ids.intersection(hidden))}
    for field in ('command', 'output'):
        key = field + '_off'
        if any(type(g.get(key, False)) is not bool for g in groups):
            raise ValueError(f'Invalid {key} switch')
        off[field] = sorted(g['id'] for g in groups if g.get(key))
    result = dict(state, format=2, off=off)
    result.pop('off_groups', None)
    result['groups'] = [{k: v for k, v in g.items() if k not in ('command_off', 'output_off')}
                        for g in groups]
    return result


def convert_v2(state):
    if state.get('format') == 1:
        state = convert_v1(state)
    if state.get('format') != 2 or 'attributes' in state:
        raise ValueError('Expected a format 1 or 2 Knight log without attributes')
    groups, off = state['groups'], state['off']
    ids = {g['id'] for g in groups}
    if len(ids) != len(groups) or any(type(n) is not int or n < 1 for n in ids):
        raise ValueError('Expected unique positive entry IDs')
    for field in ('entry', 'command', 'output'):
        if not isinstance(off[field], list) or any(type(n) is not int or n not in ids for n in off[field]):
            raise ValueError(f'Invalid {field} switch list')
    labels = {str(g['id']): g['label'] for g in groups if 'label' in g}
    if not all(isinstance(text, str) for text in labels.values()):
        raise ValueError('Expected text labels')
    result = dict(state, format=3)
    result['attributes'] = {'off': result.pop('off'), 'labels': labels}
    result['groups'] = [{k: v for k, v in g.items() if k != 'label'} for g in groups]
    return result


def renamed(record, **names):
    result = {names.get(k, k): v for k, v in record.items()}
    if len(result) != len(record):
        raise ValueError('Conflicting old and new field names; nothing changed')
    return result


def convert_entry(old):
    entry = renamed(old, call='model_input_number', input_counted='input_tokens_counted')
    if entry['kind'] == 'request':
        answered = entry.get('status') == 'completed' or entry.get('partial_output')
        entry['kind'] = 'model_response' if answered else 'no_response_recorded'
    for key in ('gap_rows', 'deletion_rows'):
        if key in entry:
            entry[key] = [renamed(row, call='last_model_input_number', calls='model_input_numbers')
                          for row in entry[key]]
    return entry


def convert(state):
    if state.get('format') in (1, 2):
        state = convert_v2(state)
    if state.get('format') != 3 or 'attributes' not in state:
        raise ValueError('Expected Knight log format 1, 2 or 3')
    result = renamed(state, groups='entries', next_group_id='next_entry_id', calls='last_model_input_number')
    if type(result.get('last_model_input_number')) is not int:
        raise ValueError('Missing model input counter; nothing changed')
    result['entries'] = [convert_entry(entry) for entry in state['groups']]
    if 'previous_context' in state:
        result['previous_context'] = renamed(state['previous_context'], call='model_input_number')
    if state.get('pending'):
        result['pending'] = renamed(state['pending'], group='entry_id')
    result['format'] = 4
    return result


def rewrite(path, state):
    with NamedTemporaryFile('w', encoding='utf-8', dir=path.parent, delete=False) as file:
        temp = Path(file.name)
        try:
            json.dump(state, file, ensure_ascii=False, indent=2, allow_nan=False)
            file.write('\n')
            file.flush()
            os.fsync(file.fileno())
            temp.replace(path)
        finally:
            temp.unlink(missing_ok=True)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('session', type=Path, help='path to session.json')
    parser.add_argument('--write', action='store_true', help='replace the file after closing Knight')
    args = parser.parse_args()
    try:
        path = args.session.expanduser().resolve(strict=True)
        if args.write:
            with path.with_name('.lock').open('a') as lock:
                fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
                old = json.loads(path.read_bytes())
                new = convert(old)
                rewrite(path, new)
        else:
            old = json.loads(path.read_bytes())
            new = convert(old)
    except BlockingIOError:
        parser.error('Log open in Knight. Close it first; nothing changed.')
    except (OSError, ValueError, KeyError, TypeError) as error:
        parser.error(str(error))
    attributes = new['attributes']
    missing = set(old.get('off_groups', [])) - set(attributes['off']['entry'])
    print('Converted' if args.write else 'Preview only:', path)
    print('OFF counts:', {key: len(value) for key, value in attributes['off'].items()})
    print('Named entries:', len(attributes['labels']))
    if missing:
        print('Ignored IDs without a saved row:', sorted(missing))


if __name__ == '__main__':
    main()
