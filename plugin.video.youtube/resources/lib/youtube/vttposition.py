# SPDX-License-Identifier: GPL-3.0-only
# Copyright (C) 2026 plugin.video.youtube
"""Fork-specific WebVTT positioning normalization.

YouTube's auto-generated captions often carry the cue settings ``align:start position:0%``. Kodi
honors them literally, so the captions sit at the left edge. These helpers can remove positioning
settings while leaving the rest of a WebVTT file byte-for-byte alone."""
import re

STRIP_NONE = 'none'
STRIP_YOUTUBE = 'youtube'
STRIP_ALL = 'all'
TRACK_NONE = 'none'
TRACK_ASR = 'asr'
TRACK_ALL = 'all'

_POSITIONAL = frozenset((b'align', b'position'))
_YOUTUBE_ALIGN = b'align:start'
_YOUTUBE_POSITION = b'position:0%'
_TIMESTAMP = rb'(?:\d+:)?\d{2}:\d{2}\.\d{3}'
_TIMING = re.compile(rb'^(?P<timing>' + _TIMESTAMP + rb'[ \t]+-->[ \t]+' + _TIMESTAMP +
                     rb')(?P<settings>[^\r\n]*)(?=\r?$)', re.MULTILINE)


def generated_track(sub):
    """Whether a caption-track dictionary is auto-generated, or translated from one that is."""
    return sub.get('kind') == 'asr' or sub.get('source_kind') == 'asr'


def normalize_track(body, fmt, info, index, cue_mode, track_mode):
    """Apply the positioning policy to one proxied subtitle track. `info` is the metadata the router
    writes beside the track URLs; anything missing means an uploaded track, the safe choice."""
    if fmt != 'vtt':
        return body
    generated = info.get('generated', [])
    return strip_positioning(body, cue_mode, track_mode, index < len(generated) and bool(generated[index]))


def strip_positioning(body, cue_mode=STRIP_NONE, track_mode=TRACK_NONE, generated=False):
    """`body` without the WebVTT positioning settings the modes ask to strip. `generated` marks an
    auto-generated track, or a machine translation of one. Unknown or disabled modes return `body`
    unchanged."""
    if not _track_applies(track_mode, generated):
        return body
    if cue_mode not in (STRIP_YOUTUBE, STRIP_ALL):
        return body
    return _TIMING.sub(lambda match: _strip_line(match, cue_mode), body)


def _track_applies(track_mode, generated):
    if track_mode == TRACK_ALL:
        return True
    return track_mode == TRACK_ASR and bool(generated)


def _strip_line(match, cue_mode):
    settings = match.group('settings').split()
    youtube_pair = _YOUTUBE_ALIGN in settings and _YOUTUBE_POSITION in settings
    kept = [setting for setting in settings if not _drops(setting, cue_mode, youtube_pair)]
    if len(kept) == len(settings):
        return match.group(0)
    return match.group('timing') + (b' ' + b' '.join(kept) if kept else b'')


def _drops(setting, cue_mode, youtube_pair):
    key, separator, _value = setting.partition(b':')
    if not separator or key not in _POSITIONAL:
        return False
    if cue_mode == STRIP_ALL:
        return True
    return youtube_pair and setting in (_YOUTUBE_ALIGN, _YOUTUBE_POSITION)
