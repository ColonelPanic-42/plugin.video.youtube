# SPDX-License-Identifier: GPL-3.0-only
# Copyright (C) 2026 plugin.video.youtube
"""HLS master playlist reading and cutting.

YouTube's demuxed variants are video only: each names a separate audio rendition (#EXT-X-MEDIA), so a
variant's own playlist can't be played on its own. Playing one quality means a master playlist that
keeps an audio rendition and only that variant."""
import re
import urllib.parse

_ATTRIBUTE = re.compile(r'([A-Z0-9-]+)=("[^"]*"|[^,]*)')
_STREAM = '#EXT-X-STREAM-INF:'


def _attributes(line):
    return {key: value.strip('"') for key, value in _ATTRIBUTE.findall(line.split(':', 1)[1])}


def _streams(lines):
    """(index of the #EXT-X-STREAM-INF line, index of its URI line) for each variant."""
    for index, line in enumerate(lines):
        if line.startswith(_STREAM):
            uri = next((i for i in range(index + 1, len(lines)) if lines[i] and not lines[i].startswith('#')), None)
            if uri is not None:
                yield index, uri


def variants(playlist, base_url):
    """[(height, fps, url, bits per second)] of the playlist's video variants, best first and one per height
    and frame rate (the one with the most bandwidth). Height is the picture's short side, as for DASH
    formats. The rate is the average one where the playlist gives it, the peak otherwise."""
    lines = [line.strip() for line in playlist.splitlines()]
    best = {}
    for info, uri in _streams(lines):
        attrs = _attributes(lines[info])
        width, _, height = attrs.get('RESOLUTION', '').partition('x')
        if not (width.isdigit() and height.isdigit()):
            continue  # audio-only variants have no resolution
        key = (min(int(width), int(height)), round(float(attrs.get('FRAME-RATE') or 0)))
        bandwidth = int(attrs.get('BANDWIDTH') or 0)
        if key not in best or bandwidth > best[key][0]:
            rate = int(attrs.get('AVERAGE-BANDWIDTH') or bandwidth)
            best[key] = (bandwidth, urllib.parse.urljoin(base_url, lines[uri]), rate)
    return [(height, fps, best[(height, fps)][1], best[(height, fps)][2]) for height, fps in sorted(best, reverse=True)]


def first_audio(playlist, base_url):
    """The absolute URL of the master playlist's first separate audio rendition, or None when the sound
    is in the video variants' own segments."""
    for line in (line.strip() for line in playlist.splitlines()):
        if not line.startswith('#EXT-X-MEDIA:'):
            continue
        attrs = _attributes(line)
        if attrs.get('TYPE') == 'AUDIO' and attrs.get('URI'):
            return urllib.parse.urljoin(base_url, attrs['URI'])
    return None


def preferred_audio(playlist, base_url, audio_pref='original', ui_lang='en'):
    """The master playlist with one audio rendition per group and every address absolute. YouTube can list
    dozens of machine-dubbed renditions; ffmpeg opens every one before playback, so keeping them all is slow
    and can start on a dub. The choice follows the audio_track setting: Kodi's language when asked and
    offered, else the original track."""
    lines = [line.strip() for line in playlist.splitlines()]
    groups = {}
    for index, line in enumerate(lines):
        if not line.startswith('#EXT-X-MEDIA:'):
            continue
        attrs = _attributes(line)
        if attrs.get('TYPE') == 'AUDIO' and attrs.get('URI'):
            groups.setdefault(attrs.get('GROUP-ID', ''), []).append((index, attrs))
    kept_audio = {_choose_audio(entries, audio_pref, ui_lang) for entries in groups.values()}
    stream_uris = {uri for _, uri in _streams(lines)}
    kept = []
    for index, line in enumerate(lines):
        if line.startswith('#EXT-X-MEDIA:'):
            attrs = _attributes(line)
            if attrs.get('TYPE') == 'AUDIO' and attrs.get('URI') and index not in kept_audio:
                continue
            line = _absolute_media_uri(line, base_url)
        elif index in stream_uris:
            line = urllib.parse.urljoin(base_url, line)
        kept.append(line)
    return '\n'.join(kept) + '\n'


def _choose_audio(entries, audio_pref, ui_lang):
    def original(entry):
        return 'original' in entry[1].get('NAME', '').lower()

    def kodi_language(entry):
        return entry[1].get('LANGUAGE', '').split('-')[0] == ui_lang

    candidates = entries
    if audio_pref == 'kodi' and any(kodi_language(entry) for entry in entries):
        candidates = [entry for entry in entries if kodi_language(entry)]
    elif any(original(entry) for entry in entries):
        candidates = [entry for entry in entries if original(entry)]
    default = [index for index, attrs in candidates if attrs.get('DEFAULT') == 'YES']
    return default[0] if default else candidates[0][0]


def probe_segment(playlist, base_url):
    """The absolute URL of a media segment about half way through the playlist, or None when it names
    none. Enforcement that lets the opening minute play and refuses what follows is caught there; tags
    between #EXTINF and the URI (a byte range, for instance) are part of that segment's description."""
    lines = [line.strip() for line in playlist.splitlines()]
    segments = []
    for index, line in enumerate(lines):
        if not line.startswith('#EXTINF:'):
            continue
        uri = next((lines[i] for i in range(index + 1, len(lines)) if lines[i] and not lines[i].startswith('#')), None)
        if uri:
            segments.append(urllib.parse.urljoin(base_url, uri))
    return segments[len(segments) // 2] if segments else None


def keep_variant(playlist, base_url, url):
    """The master playlist with `url` (a variants() url) as its only variant, every other line (the audio
    renditions above all) kept. URIs are made absolute, since the copy is served from elsewhere."""
    lines = [line.strip() for line in playlist.splitlines()]
    dropped = set()
    for info, uri in _streams(lines):
        absolute = urllib.parse.urljoin(base_url, lines[uri])
        if absolute == url:
            lines[uri] = absolute
        else:
            dropped.update((info, uri))
    kept = (line for index, line in enumerate(lines) if index not in dropped)
    return '\n'.join(_absolute_media_uri(line, base_url) for line in kept) + '\n'


def cap_variants(playlist, base_url, max_height):
    """The master playlist without variants taller than `max_height` (or without all but the lowest height
    when none fits). Variants without a resolution are kept: the cap can't judge them. URIs are made
    absolute, since the copy is served from elsewhere."""
    lines = [line.strip() for line in playlist.splitlines()]
    streams = []
    heights = []
    for info, uri in _streams(lines):
        attrs = _attributes(lines[info])
        width, _, height = attrs.get('RESOLUTION', '').partition('x')
        short = min(int(width), int(height)) if width.isdigit() and height.isdigit() else 0
        streams.append((info, uri, short))
        if short:
            heights.append(short)
    limit = 0
    if max_height and heights:
        fitting = [height for height in heights if height <= max_height]
        limit = max_height if fitting else min(heights)
    dropped = set()
    for info, uri, height in streams:
        if not height or not limit or height <= limit:
            lines[uri] = urllib.parse.urljoin(base_url, lines[uri])
        else:
            dropped.update((info, uri))
    kept = (line for index, line in enumerate(lines) if index not in dropped)
    return '\n'.join(_absolute_media_uri(line, base_url) for line in kept) + '\n'


def _absolute_media_uri(line, base_url):
    if not line.startswith('#EXT-X-MEDIA:'):
        return line

    def replace(match):
        key, value = match.groups()
        if key != 'URI':
            return match.group(0)
        return 'URI="%s"' % urllib.parse.urljoin(base_url, value.strip('"'))

    return _ATTRIBUTE.sub(replace, line)
