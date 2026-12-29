"""Results that can be opened again and the saved session of a project. No Qt.

Both keep copies of real result files with their SHA-256, so that what is opened again is what the engine wrote. They
live below the work folder of the project in the home folder of the Studio, never in the project. Only what was never
written counts as empty: what cannot be read is reported and left as it is.
"""
import hashlib
import json
import os
from pathlib import Path
import shutil
import time
from uuid import uuid4

from studio.session import replace_file


# The most recorded results of a project, and the room that they may take. The newest one is always kept.
KEPT, KEPT_BYTES = 10, 200_000_000
SESSION_VERSION = 1
INDEX, SESSION = 'index.json', 'session.json'


def digest(path):
    result = hashlib.sha256()
    with Path(path).open('rb') as stream:
        for block in iter(lambda: stream.read(1 << 20), b''):
            result.update(block)
    return result.hexdigest()


def now():
    return time.strftime('%Y-%m-%d %H:%M:%S')


def remove(path):
    """Delete a copy that nothing needs; one that stays costs only room."""
    try:
        Path(path).unlink(missing_ok=True)
    except OSError:
        pass


def write_json(path, value):
    replace_file(path, lambda target: target.write_text(json.dumps(value, indent=1), encoding='utf-8'))


def read_json(path):
    try:
        return json.loads(Path(path).read_text(encoding='utf-8'))
    except (OSError, ValueError) as exc:
        raise ValueError(f'{Path(path).name} cannot be read: {exc}') from exc


def settings_value(value):
    """The run settings of a stored result in the form that the window compares them in."""
    if (not isinstance(value, list) or len(value) != 5 or not all(isinstance(value[at], str) for at in (0, 1, 4))
            or not all(isinstance(value[at], list) and all(isinstance(item, str) for item in value[at])
                       for at in (2, 3))):
        raise ValueError('its run settings are damaged')
    return value[0], value[1], tuple(value[2]), tuple(value[3]), value[4]


def valid_record(entry):
    if not (isinstance(entry, dict)
            and all(isinstance(entry.get(key), str) for key in ('file', 'sha256', 'time', 'scenario', 'verdict'))
            and isinstance(entry.get('baseline'), (str, type(None)))
            # Only a name of this folder, never a path that leads out of it.
            and Path(entry['file']).name == entry['file'] and entry['file'].startswith('record-')):
        return False
    try:
        settings_value(entry.get('settings'))
    except ValueError:
        return False
    return True


class History:
    """The last results of a project, newest first."""

    def __init__(self, folder):
        self.folder = Path(folder)

    def _items(self):
        """What the list holds, checked or not. ValueError for a list that is there and cannot be read."""
        index = self.folder / INDEX
        try:
            found = json.loads(index.read_text(encoding='utf-8'))
        except FileNotFoundError:
            return []
        except (OSError, ValueError) as exc:
            raise ValueError(f'{index} cannot be read and is left as it is: {exc}') from exc
        if not isinstance(found, list):
            raise ValueError(f'{index} is not a list of results and is left as it is')
        return found

    def _sorted(self, items):
        """(usable entries, items that cannot be used, why they cannot)."""
        usable, unusable, problems = [], [], []
        for number, item in enumerate(items, 1):
            if not valid_record(item):
                problems.append(f'Entry {number} of {self.folder / INDEX} is damaged')
            elif not (self.folder / item['file']).is_file():
                problems.append(f'The result recorded {item["time"]} is gone: {self.folder / item["file"]}')
            else:
                usable.append(item)
                continue
            unusable.append(item)
        return usable, unusable, problems

    def read(self):
        """(entries that can be opened, what is wrong with the others); ValueError if the list cannot be read."""
        usable, _, problems = self._sorted(self._items())
        return usable, problems

    def entries(self):
        return self.read()[0]

    def add(self, result, scenario, verdict, settings, baseline, sha=None):
        """Keep a copy of a result file; return its entry. sha is that of the result as it was read."""
        # First, so that nothing is written beside a list that cannot be read.
        usable, unusable, _ = self._sorted(self._items())
        self.folder.mkdir(parents=True, exist_ok=True)
        name = f'record-{os.getpid()}-{uuid4().hex}.silrun'
        replace_file(self.folder / name, lambda target: shutil.copyfile(result, target))
        try:
            stored = digest(self.folder / name)
            if sha is not None and stored != sha:
                raise ValueError('the result file was changed after it was read')
            entry = {'file': name, 'sha256': stored, 'time': now(), 'scenario': str(scenario), 'verdict': verdict,
                     'settings': json.loads(json.dumps(settings)),
                     'baseline': None if baseline is None else str(baseline)}
            kept, size, dropped = [], 0, []
            for item in [entry, *usable]:
                size += (self.folder / item['file']).stat().st_size
                (dropped if kept and (len(kept) >= KEPT or size > KEPT_BYTES) else kept).append(item)
            # What cannot be used stays in the list, where it can still be looked into.
            write_json(self.folder / INDEX, kept + unusable)
        except (OSError, ValueError):
            remove(self.folder / name)
            raise
        for item in dropped:
            remove(self.folder / item['file'])
        return entry

    def path(self, entry):
        """The result file of an entry, checked against what was recorded."""
        path = self.folder / entry['file']
        try:
            same = digest(path) == entry['sha256']
        except OSError as exc:
            raise ValueError(f'the recorded result is gone: {exc}') from exc
        if not same:
            raise ValueError('the recorded result was changed after it was recorded')
        return path


def session_file(name):
    """Whether a name is that of a result of a session: only a file of its folder."""
    return isinstance(name, str) and Path(name).name == name and name.startswith('session-') \
        and name.endswith('.silrun')


def save_session(folder, project, state, result, sha=None):
    """state holds what the window shows; result is the file of the shown result, or None, and sha that of the result
    as it was read. Return the copy of the result.

    The copy gets a name of its own and the description is switched to it in one step, so that a save that fails leaves
    the earlier session as it was.
    """
    folder = Path(folder)
    folder.mkdir(parents=True, exist_ok=True)
    try:
        previous = read_json(folder / SESSION).get('file')
    except (ValueError, AttributeError):
        previous = None
    name = copy = None
    if result is not None:
        if not sha:
            raise ValueError('the shown result cannot be verified')
        name = f'session-{uuid4().hex}.silrun'
        copy = folder / name
    try:
        if copy is not None:
            replace_file(copy, lambda target: shutil.copyfile(result, target))
            if digest(copy) != sha:
                raise ValueError('the file of the shown result was changed after it was read')
        write_json(folder / SESSION, {'version': SESSION_VERSION, 'project': str(Path(project).resolve()),
                                      'saved': now(), 'file': name, 'result': sha if copy else None, 'state': state})
    except (OSError, ValueError):
        if copy is not None:
            remove(copy)
        raise
    if session_file(previous):
        remove(folder / previous)
    return copy


def load_session(folder, project):
    """(time of saving, state, result file or None, its SHA-256); ValueError says why it cannot be restored."""
    folder = Path(folder)
    if not (folder / SESSION).is_file():
        raise ValueError('no session was saved for this project')
    data = read_json(folder / SESSION)
    if not isinstance(data, dict) or data.get('version') != SESSION_VERSION:
        raise ValueError('it was saved by another version of the Studio')
    if data.get('project') != str(Path(project).resolve()):
        raise ValueError('it belongs to another project')
    state, stored, name = data.get('state'), data.get('result'), data.get('file')
    if not isinstance(state, dict) or not isinstance(data.get('saved'), str):
        raise ValueError('it is damaged')
    result = None
    if stored is not None or name is not None:
        if not session_file(name) or not isinstance(stored, str):
            raise ValueError('it is damaged')
        result = folder / name
        try:
            same = digest(result) == stored
        except OSError as exc:
            raise ValueError(f'its recorded result is gone: {exc}') from exc
        if not same:
            raise ValueError('its recorded result was changed after it was saved')
    return data['saved'], state, result, stored
