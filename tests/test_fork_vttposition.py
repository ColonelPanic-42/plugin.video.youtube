"""Fork-only tests for WebVTT positioning normalization (see vttposition.py)."""
import pytest

from resources.lib.youtube import vttposition

VTT = (b'WEBVTT\n'
       b'Kind: captions\n'
       b'Language: en\n'
       b'\n'
       b'00:00:00.640 --> 00:00:03.830 align:start position:0%\n'
       b'caf\xc3\xa9\n'
       b'\n'
       b'00:00:04.000 --> 00:00:06.000 line:80% align:start position:0% size:90%\n'
       b'second cue\n')


def test_disabled_and_unknown_modes_leave_everything_alone():
    assert vttposition.strip_positioning(VTT) == VTT
    assert vttposition.strip_positioning(VTT, vttposition.STRIP_ALL, 'bogus') == VTT
    assert vttposition.strip_positioning(VTT, 'bogus', vttposition.TRACK_ALL) == VTT


@pytest.mark.parametrize('track_mode,generated,changed', [
    (vttposition.TRACK_NONE, True, False),
    (vttposition.TRACK_ASR, False, False),
    (vttposition.TRACK_ASR, True, True),
    (vttposition.TRACK_ALL, False, True),
])
def test_track_selection(track_mode, generated, changed):
    stripped = vttposition.strip_positioning(VTT, vttposition.STRIP_YOUTUBE, track_mode, generated)
    assert (stripped != VTT) is changed


def test_youtube_mode_strips_only_the_exact_pair_together():
    stripped = vttposition.strip_positioning(VTT, vttposition.STRIP_YOUTUBE, vttposition.TRACK_ALL)
    assert b'00:00:00.640 --> 00:00:03.830\n' in stripped
    assert b'00:00:04.000 --> 00:00:06.000 line:80% size:90%\n' in stripped
    assert b'align:start' not in stripped and b'position:0%' not in stripped
    assert b'caf\xc3\xa9\n' in stripped


@pytest.mark.parametrize('settings', [
    b'align:start',
    b'position:0%',
    b'align:start position:10%',
    b'align:center position:0%',
    b'align:end position:0%',
    b'align:start position:0%,line-left',
])
def test_youtube_mode_preserves_explicit_or_partial_positioning(settings):
    body = b'WEBVTT\n\n00:00.000 --> 00:02.000 ' + settings + b'\ntext\n'
    assert vttposition.strip_positioning(body, vttposition.STRIP_YOUTUBE, vttposition.TRACK_ALL) == body


def test_all_mode_strips_align_and_position_whatever_their_values():
    body = (b'WEBVTT\n\n'
            b'00:00.000 --> 00:02.000 align:end position:25% line:10% vertical:rl\n'
            b'text\n')
    stripped = vttposition.strip_positioning(body, vttposition.STRIP_ALL, vttposition.TRACK_ALL)
    assert stripped == (b'WEBVTT\n\n'
                        b'00:00.000 --> 00:02.000 line:10% vertical:rl\n'
                        b'text\n')


def test_crlf_and_missing_final_newline_are_preserved():
    body = (b'WEBVTT\r\n\r\n'
            b'1\r\n'
            b'00:00.000 --> 00:02.000 align:start position:0%\r\n'
            b'text')
    stripped = vttposition.strip_positioning(body, vttposition.STRIP_YOUTUBE, vttposition.TRACK_ALL)
    assert stripped == b'WEBVTT\r\n\r\n1\r\n00:00.000 --> 00:02.000\r\ntext'


def test_settings_order_does_not_matter_and_unrelated_settings_survive():
    body = (b'WEBVTT\n\n'
            b'00:00.000 --> 00:02.000 size:90% position:0% align:start line:80%\n'
            b'text\n')
    stripped = vttposition.strip_positioning(body, vttposition.STRIP_YOUTUBE, vttposition.TRACK_ALL)
    assert stripped == b'WEBVTT\n\n00:00.000 --> 00:02.000 size:90% line:80%\ntext\n'


@pytest.mark.parametrize('line', [
    b'00:00.000-->00:02.000 align:start position:0%',
    b'00:00.000 -> 00:02.000 align:start position:0%',
    b'0:00.000 --> 00:02.000 align:start position:0%',
    b'00:00:00.0000 --> 00:02.000 align:start position:0%',
    b'text --> not-a-time align:start position:0%',
])
def test_malformed_timing_lines_are_untouched(line):
    body = b'WEBVTT\n\n' + line + b'\ntext\n'
    assert vttposition.strip_positioning(body, vttposition.STRIP_ALL, vttposition.TRACK_ALL) == body


def test_long_hours_and_tabs_in_a_valid_timing_line_are_supported():
    body = (b'WEBVTT\n\n'
            b'123:45:67.890\t-->\t123:45:68.000\talign:start\tposition:0%\n'
            b'text\n')
    stripped = vttposition.strip_positioning(body, vttposition.STRIP_YOUTUBE, vttposition.TRACK_ALL)
    assert stripped == b'WEBVTT\n\n123:45:67.890\t-->\t123:45:68.000\ntext\n'


def test_malformed_settings_and_payload_are_untouched():
    body = (b'WEBVTT\n\n'
            b'00:00.000 --> 00:02.000 align:start position:0% broken alignless :orphan\n'
            b'text with align:start position:0% in it\n')
    stripped = vttposition.strip_positioning(body, vttposition.STRIP_ALL, vttposition.TRACK_ALL)
    assert stripped == (b'WEBVTT\n\n'
                        b'00:00.000 --> 00:02.000 broken alignless :orphan\n'
                        b'text with align:start position:0% in it\n')


@pytest.mark.parametrize('sub,generated', [
    ({'kind': 'asr'}, True),
    ({'kind': 'translated', 'source_kind': 'asr'}, True),
    ({'kind': 'translated', 'source_kind': ''}, False),
    ({'kind': ''}, False),
    ({}, False),
])
def test_generated_track_marks_asr_and_asr_translations(sub, generated):
    assert vttposition.generated_track(sub) is generated


def test_normalize_track_defaults_missing_metadata_to_an_uploaded_track():
    assert vttposition.normalize_track(VTT, 'vtt', {}, 0, vttposition.STRIP_ALL,
                                       vttposition.TRACK_ASR) == VTT
    assert vttposition.normalize_track(VTT, 'vtt', {'generated': [True]}, 3, vttposition.STRIP_ALL,
                                       vttposition.TRACK_ASR) == VTT
    assert vttposition.normalize_track(VTT, 'ttml', {'generated': [True]}, 0, vttposition.STRIP_ALL,
                                       vttposition.TRACK_ALL) == VTT
    assert vttposition.normalize_track(VTT, 'vtt', {'generated': [True]}, 0, vttposition.STRIP_ALL,
                                       vttposition.TRACK_ASR) != VTT
