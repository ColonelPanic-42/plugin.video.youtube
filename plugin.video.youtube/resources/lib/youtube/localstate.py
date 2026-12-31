# SPDX-License-Identifier: GPL-3.0-only
# Copyright (C) 2026 plugin.video.youtube
"""Kodi's own watch state for the add-on's videos, synchronized ahead of YouTube's.

YouTube's progress seeds Kodi's video database. While Kodi's state is still that seeded state, YouTube may
update it; once the viewer marks, resets or plays the video locally, Kodi's state has diverged and wins.
YouTube offers no general way to remove one video's progress, so the local divergence is not pushed back."""
import json
import os
import re
import sqlite3
import urllib.parse
import xml.etree.ElementTree
from typing import NamedTuple

import xbmc
import xbmcvfs

from . import kodi

RESUME_BOOKMARK = 1  # CBookmark::RESUME in Kodi's video database
SEEDS_FILE = 'play-state-seeds.json'
_DATABASE = re.compile(r'^MyVideos(\d+)\.db$', re.IGNORECASE)
_STATE_KEYS = ('v', 'video_id')
_TOLERANCE = 0.01  # seconds: the seeds store the same SQLite floats Kodi later reads back


class PlayState(NamedTuple):
    """The watch state Kodi's video database holds for one play URL."""

    playcount: int
    resume: float
    total: float

    def percent(self):
        """The state as YouTube's watched percentage: watched is full, an empty row is unwatched."""
        if self.playcount > 0:
            return 100
        if self.resume > 0 and self.total > 0:
            return max(1, min(100, int(self.resume * 100.0 / self.total)))
        return 0

    def empty(self):
        """Whether nothing is watched or resumed."""
        return self.playcount <= 0 and self.resume <= 0


class RemoteProgress(NamedTuple):
    """YouTube's progress for one video, with the play URL whose Kodi database row mirrors it."""

    video_id: str
    url: str
    watched_pct: int
    duration: int


def play_url(video_id):
    """The canonical play URL whose Kodi database row carries this video's watch state."""
    return 'plugin://%s/play/?%s' % (kodi.ADDON_ID, urllib.parse.urlencode({'v': video_id}))


def candidate(item, video_id):
    """YouTube's progress in this listing item, keyed by the video's canonical play URL."""
    return RemoteProgress(video_id, play_url(video_id), item['watched_pct'], item['duration'])


def candidates(items, video_id_of):
    """YouTube's progress for the videos listed, keyed by their canonical play URLs."""
    found = []
    for item in items:
        if item['kind'] != 'video':
            continue
        video_id = video_id_of(item)
        if video_id:
            found.append(candidate(item, video_id))
    return found


class PlayStates:
    """The local states of a page's videos, keyed by video id."""

    __slots__ = ('_states',)

    def __init__(self, states):
        self._states = dict(states)

    def apply(self, item, video_id):
        """Use this video's local state for its watched percentage when it has one."""
        if video_id in self._states:
            item['local_state'] = self._states[video_id]
            item['watched_pct'] = self._states[video_id].percent()


def watched(item, threshold):
    """Whether this item counts as watched: Kodi's play count locally, YouTube's threshold otherwise."""
    local = item.get('local_state')
    return local.playcount > 0 if local is not None else item['watched_pct'] >= threshold


def resume_position(item, threshold):
    """Where this item can resume, in seconds, or 0 when it is unwatched or watched."""
    local = item.get('local_state')
    if local is not None:
        return int(local.resume) if local.playcount <= 0 and local.resume > 0 else 0
    if item['duration'] and 0 < item['watched_pct'] < threshold:
        return item['duration'] * item['watched_pct'] // 100
    return 0


def set_tag_state(tag, item, threshold):
    """Apply an item's effective play count or exact resume point to its video info tag."""
    local = item.get('local_state')
    if local is not None:
        if local.playcount > 0:
            tag.setPlaycount(1)
        elif local.resume > 0:
            total = local.total or item['duration']
            if total:
                tag.setResumePoint(local.resume, total)
    else:
        if item['duration'] and 0 < item['watched_pct'] < threshold:
            tag.setResumePoint(item['duration'] * item['watched_pct'] / 100.0, item['duration'])
        if item['watched_pct'] >= threshold:
            tag.setPlaycount(1)


def playback_state(percent, duration, position=0, total=0, previous=None):
    """The local state represented by observed playback progress."""
    playcount = 1 if percent >= 100 or previous is not None and previous.playcount > 0 else 0
    if percent >= 100:
        return PlayState(playcount, 0.0, 0.0)
    if position > 0 and total > 0:
        return PlayState(playcount, float(position), float(total))
    if percent > 0 and duration > 0:
        total = float(duration)
        return PlayState(playcount, total * percent / 100.0, total)
    return PlayState(playcount, 0.0, 0.0)


def apply_playback_state(item, state):
    """Replace an item's local state with observed playback progress, or clear it when there is none."""
    if state.empty():
        item.pop('local_state', None)
    else:
        item['local_state'] = state


def database_file(folder=None):
    """The newest MyVideos database in Kodi's database folder, or None before Kodi has made one."""
    folder = folder or xbmcvfs.translatePath('special://database/')
    try:
        names = os.listdir(folder)
    except OSError:
        return None
    versioned = []
    for name in names:
        match = _DATABASE.match(name)
        if match:
            versioned.append((int(match.group(1)), os.path.join(folder, name)))
    if not versioned:
        return None
    return max(versioned)[1]


def _play_video(url):
    """(video id, extra query parameters) when `url` is one of the add-on's play URLs."""
    try:
        parts = urllib.parse.urlsplit(url)
    except ValueError:
        return None
    if parts.scheme != 'plugin' or parts.netloc != kodi.ADDON_ID or parts.path.strip('/') != 'play':
        return None
    params = dict(urllib.parse.parse_qsl(parts.query, keep_blank_values=True))
    video_id = params.get('v') or params.get('video_id')
    if not video_id:
        return None
    extras = sum(1 for key in params if key not in _STATE_KEYS)
    return video_id, extras


def _prefer(states, video_id, specificity, state):
    """Keep the state of the plainest play URL; progress wins between URLs equal in that."""
    existing = states.get(video_id)
    if existing is None or specificity > existing[0] or \
            (specificity == existing[0] and state.percent() > existing[1].percent()):
        states[video_id] = (specificity, state)


def _mysql_video_database():
    """Whether advancedsettings points Kodi's video database at MySQL rather than local SQLite."""
    mysql = False
    for special in ('special://xbmc/system/advancedsettings.xml', 'special://profile/advancedsettings.xml'):
        path = xbmcvfs.translatePath(special)
        try:
            root = xml.etree.ElementTree.parse(path).getroot()
        except (OSError, xml.etree.ElementTree.ParseError):
            continue
        database = root.find('videodatabase')
        database_type = database.findtext('type') if database is not None else None
        if database_type is not None:
            mysql = database_type.strip().lower() == 'mysql'
    return mysql


def _read_states(path):
    base = 'plugin://%s/play' % kodi.ADDON_ID
    query = """
        SELECT files.strFileName, files.playCount, bookmark.timeInSeconds, bookmark.totalTimeInSeconds
        FROM files
        INNER JOIN path ON files.idPath = path.idPath
        LEFT JOIN bookmark ON files.idFile = bookmark.idFile AND bookmark.type = ?
        WHERE path.strPath IN (?, ?)
    """
    states = {}
    uri = 'file:%s?mode=ro' % urllib.parse.quote(os.path.abspath(path))
    with sqlite3.connect(uri, uri=True) as connection:
        rows = connection.execute(query, (RESUME_BOOKMARK, base + '/', base)).fetchall()
    for filename, playcount, resume, total in rows:
        found = _play_video(filename)
        if not found:
            continue
        video_id, extras = found
        state = PlayState(int(playcount or 0), float(resume or 0.0), float(total or 0.0))
        _prefer(states, video_id, -extras, state)
    return {video_id: state for video_id, (_specificity, state) in states.items()}


def _database_states():
    """The states in the local SQLite database, letting SQLite errors reach the caller."""
    path = database_file()
    return _read_states(path) if path else {}


def load():
    """The local states in Kodi's video database; empty when it is absent or cannot be read."""
    try:
        return PlayStates(_database_states())
    except sqlite3.Error as exc:
        kodi.log('local play states unavailable: %s' % exc)
        return PlayStates({})


def remote_state(progress, threshold):
    """YouTube's progress as a Kodi play state: at or above the watched threshold, watched."""
    if progress.watched_pct >= threshold:
        return PlayState(1, 0.0, 0.0)
    if progress.watched_pct > 0 and progress.duration > 0:
        total = float(progress.duration)
        return PlayState(0, total * progress.watched_pct / 100.0, total)
    return PlayState(0, 0.0, 0.0)


def write_state(url, state):
    """Write a play state through Kodi's JSON-RPC API, which creates the file row it needs."""
    params = {'file': url, 'media': 'video', 'playcount': state.playcount,
              'resume': {'position': state.resume, 'total': state.total}}
    request = {'jsonrpc': '2.0', 'id': 'youtube-play-state', 'method': 'Files.SetFileDetails', 'params': params}
    try:
        reply = json.loads(xbmc.executeJSONRPC(json.dumps(request)))
    except ValueError as exc:
        kodi.log('local play state not written: invalid JSON-RPC reply: %s' % exc)
        return False
    if 'error' in reply:
        kodi.log('local play state not written: %s' % reply['error'].get('message', reply['error']))
        return False
    return 'result' in reply


def _same(first, second):
    return first.playcount == second.playcount and \
        abs(first.resume - second.resume) <= _TOLERANCE and abs(first.total - second.total) <= _TOLERANCE


def _seed_state(value):
    """A seed file entry as a PlayState, or None when it is missing or malformed."""
    try:
        return PlayState(int(value['playcount']), float(value['resume']), float(value['total']))
    except (KeyError, TypeError, ValueError):
        return None


def _seed_progress(value):
    """A seed entry's original YouTube percentage, or None when absent or malformed."""
    try:
        percent = int(value.get('watched_pct'))
    except (AttributeError, TypeError, ValueError):
        return None
    return percent if 0 <= percent <= 100 else None


def _seeds():
    raw = kodi.load_json(SEEDS_FILE, {})
    if not isinstance(raw, dict):
        return {}, {}
    seeds = {}
    percentages = {}
    for video_id, value in raw.items():
        state = _seed_state(value)
        if isinstance(video_id, str) and state is not None:
            seeds[video_id] = state
            percent = _seed_progress(value)
            if percent is not None:
                percentages[video_id] = percent
    return seeds, percentages


def _seed_data(seeds, percentages):
    data = {}
    for video_id, state in seeds.items():
        entry = state._asdict()
        if video_id in percentages:
            entry['watched_pct'] = percentages[video_id]
        data[video_id] = entry
    return data


def sync(candidates, threshold, write=None):
    """Reconcile YouTube's progress with Kodi's database and return the effective local states.

    A video without a Kodi row, or whose Kodi row still equals the state this add-on seeded, follows
    YouTube. Any other Kodi row is the viewer's own divergence and is left alone."""
    if _mysql_video_database():
        return PlayStates({})  # shared databases cannot be read here; never write them from stale SQLite state
    try:
        states = dict(_database_states())
    except sqlite3.Error as exc:
        kodi.log('local play state synchronization skipped: %s' % exc)
        return PlayStates({})  # an unreadable database is not an empty one: writing could erase divergence
    seeds, percentages = _seeds()
    write = write or write_state
    changed = False
    seen = set()
    for progress in candidates:
        if not progress.video_id or progress.video_id in seen:
            continue
        seen.add(progress.video_id)
        wanted = remote_state(progress, threshold)
        if wanted.empty():
            continue  # absent or lengthless progress is not an unwatched marker: it mustn't clear local state
        current = states.get(progress.video_id)
        seeded = seeds.get(progress.video_id)
        follows_youtube = current is None or (seeded is not None and _same(current, seeded))
        seeded_pct = percentages.get(progress.video_id)
        if current is not None and _same(current, wanted):
            if progress.video_id in seeds and (seeded_pct is None or progress.watched_pct > seeded_pct):
                percentages[progress.video_id] = progress.watched_pct
                changed = True  # the Kodi write is unchanged, but YouTube's fresher percentage is not
            continue
        if not follows_youtube:
            continue
        if current is not None:
            if seeded_pct is not None and progress.watched_pct < seeded_pct:
                continue  # a cached page can be older than one already reconciled: progress only moves forward
            if seeded_pct is None and wanted.percent() < current.percent():
                continue  # seeds written before they carried YouTube's percentage only know this ordering
        if write(progress.url, wanted):
            states[progress.video_id] = wanted
            seeds[progress.video_id] = wanted
            percentages[progress.video_id] = progress.watched_pct
            changed = True
    if changed:
        kodi.save_json(SEEDS_FILE, _seed_data(seeds, percentages))
    return PlayStates(states)
