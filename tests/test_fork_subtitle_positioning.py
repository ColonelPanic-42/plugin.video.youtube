"""Fork-only integration tests for WebVTT positioning normalization in the subtitle proxy."""
import json
import os

import xbmcaddon

from resources.lib.youtube import http, kodi, router, service

VIDEO = 'abcdefghijk'
POSITIONED = (b'WEBVTT\n\n'
              b'00:00.000 --> 00:02.000 align:start position:0%\n'
              b'text\n')
CENTERED = b'WEBVTT\n\n00:00.000 --> 00:02.000\ntext\n'


def test_proxy_subtitles_keep_which_tracks_are_generated():
    subs = [
        {'url': 'https://www.youtube.com/api/timedtext?v=x&lang=en', 'lang': 'en', 'kind': '', 'format': 'vtt'},
        {'url': 'https://www.youtube.com/api/timedtext?v=x&lang=en&kind=asr', 'lang': 'en', 'kind': 'asr',
         'format': 'vtt'},
        {'url': 'https://www.youtube.com/api/timedtext?v=x&lang=en&kind=asr&tlang=de', 'lang': 'de',
         'kind': 'translated', 'source_kind': 'asr', 'format': 'vtt'},
        {'url': 'https://www.youtube.com/api/timedtext?v=x&lang=fr&tlang=de', 'lang': 'de',
         'kind': 'translated', 'source_kind': '', 'format': 'vtt'},
    ]
    originals = [sub['url'] for sub in subs]
    router._proxy_subtitles(VIDEO, subs, 'ua', '61152')
    with open(os.path.join(kodi.TEMP_DIR, '%s.subs.json' % VIDEO), encoding='utf-8') as handle:
        info = json.load(handle)
    assert info == {'ua': 'ua', 'urls': originals, 'generated': [False, True, True, False]}


def subtitle_response(monkeypatch, generated=True, fmt='vtt', body=POSITIONED):
    os.makedirs(kodi.TEMP_DIR, exist_ok=True)
    with open(os.path.join(kodi.TEMP_DIR, '%s.subs.json' % VIDEO), 'w', encoding='utf-8') as handle:
        json.dump({'ua': 'ua', 'urls': ['https://www.youtube.com/api/timedtext?v=x'],
                   'generated': [generated]}, handle)
    monkeypatch.setattr(http, 'request', lambda url, **kwargs: (200, body))
    xbmcaddon.SETTINGS['subs_strip_positioning'] = 'youtube'
    return service._subtitle(VIDEO, 0, fmt)


def test_asr_positioning_is_stripped_when_configured(monkeypatch):
    xbmcaddon.SETTINGS['subs_strip_positioning_tracks'] = 'asr'
    assert subtitle_response(monkeypatch, generated=True) == CENTERED


def test_uploaded_positioning_survives_asr_only_stripping(monkeypatch):
    xbmcaddon.SETTINGS['subs_strip_positioning_tracks'] = 'asr'
    assert subtitle_response(monkeypatch, generated=False) == POSITIONED


def test_all_tracks_strips_uploaded_positioning(monkeypatch):
    xbmcaddon.SETTINGS['subs_strip_positioning_tracks'] = 'all'
    assert subtitle_response(monkeypatch, generated=False) == CENTERED


def test_missing_track_selection_disables_stripping(monkeypatch):
    assert subtitle_response(monkeypatch, generated=True) == POSITIONED


def test_positioning_settings_use_fork_owned_strings_and_asr_default():
    import xml.etree.ElementTree as ET

    path = os.path.join(xbmcaddon.ADDON_PATH, 'resources', 'settings.xml')
    settings = {setting.get('id'): setting for setting in ET.parse(path).getroot().iter('setting')}
    positioning = settings['subs_strip_positioning']
    tracks = settings['subs_strip_positioning_tracks']

    assert (positioning.get('label'), positioning.get('help'), positioning.findtext('default')) == \
        ('30900', '30901', 'none')
    assert [option.text for option in positioning.iter('option')] == ['none', 'youtube', 'all']
    assert (tracks.get('label'), tracks.get('help'), tracks.findtext('default')) == \
        ('30904', '30905', 'asr')
    assert [option.text for option in tracks.iter('option')] == ['asr', 'all']
    assert [option.get('label') for option in positioning.iter('option')] == ['30234', '30902', '30903']
    assert [option.get('label') for option in tracks.iter('option')] == ['30906', '30907']

    strings = os.path.join(xbmcaddon.ADDON_PATH, 'resources', 'language', 'resource.language.en_gb', 'strings.po')
    with open(strings, encoding='utf-8') as handle:
        catalog = handle.read()
    assert all('msgctxt "#3090%d"' % number in catalog for number in range(8))


def test_ttml_is_never_rewritten(monkeypatch):
    xbmcaddon.SETTINGS['subs_strip_positioning_tracks'] = 'all'
    body = b'<?xml version="1.0"?><tt><body/></tt>'
    assert subtitle_response(monkeypatch, generated=True, fmt='ttml', body=body) == body


def test_translation_source_kind_is_kept_for_generated_track_detection():
    from resources.lib.youtube import mpd

    player = {'captions': {'playerCaptionsTracklistRenderer': {
        'captionTracks': [{'baseUrl': 'https://www.youtube.com/api/timedtext?v=x&lang=en&kind=asr',
                           'languageCode': 'en', 'kind': 'asr', 'name': {'simpleText': 'English'}}],
        'translationLanguages': [{'languageCode': 'de', 'languageName': {'simpleText': 'German'}}]}}}
    subs = mpd.subtitle_tracks(player, include_asr=True, translate_to=['de'])
    assert subs[1]['kind'] == 'translated' and subs[1]['source_kind'] == 'asr'
