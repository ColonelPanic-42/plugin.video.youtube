"""Fork-only router playback, playlist-paging and menu regression tests."""
import json

import pytest
import xbmcaddon
import xbmcgui
import xbmcplugin
from test_router import PlayerApi as UpstreamPlayerApi
from test_router import choose_play, guide_entries, play, published, queued, run, video

from resources.lib.youtube import mediaprobe, overlay, parser, router


class PlayerApi(UpstreamPlayerApi):
    """The upstream play API double, plus a way to return router-annotated client state."""

    def __init__(self, resp=None, error=None, client=None):
        super().__init__(resp, error)
        self.client = client or {'ua': 'Test UA/1.0'}

    def player(self, video_id):
        if self.error:
            raise self.error
        return self.resp, self.client


def test_a_main_menu_channels_pin_entry_follows_the_channel_menu_setting():
    entry = guide_entries()[3]
    xbmcaddon.SETTINGS[router.CHANNEL_MENU_SETTING] = 'pin'
    xbmcplugin.ITEMS[:] = []
    run('')._add_menu_entry(entry)
    menu = xbmcplugin.ITEMS[-1][1].context_menu
    assert not any('pin/?' in action for _, action in menu)
    assert any('menu/customise' in action for _, action in menu)
    xbmcaddon.SETTINGS[router.CHANNEL_MENU_SETTING] = ''
    xbmcplugin.ITEMS[:] = []
    run('')._add_menu_entry(entry)
    assert any('pin/?' in action for _, action in xbmcplugin.ITEMS[-1][1].context_menu)


def paged_playlist_items(monkeypatch, last_token=None):
    """A playlist whose three videos arrive one to a page; returns the continuation tokens requested."""
    calls = []
    pages_by_token = {
        None: {'shelves': [{'items': [video('a')], 'continuation': 'P2'}], 'continuation': None},
        'P2': {'shelves': [{'items': [video('b')], 'continuation': 'P3'}], 'continuation': None},
        'P3': {'shelves': [{'items': [video('c')], 'continuation': last_token}], 'continuation': None},
    }

    def fetch(self, desc, use_cache=True):
        calls.append(desc.get('ctoken'))
        return desc.get('ctoken')
    monkeypatch.setattr(router.Plugin, 'fetch', fetch)
    monkeypatch.setattr(parser, 'parse_page', lambda resp: pages_by_token[resp])
    return calls


@pytest.mark.parametrize('order, expected', [('shuffle', ['a', 'b', 'c']), ('random', ['c'])])
def test_shuffle_and_play_random_choose_from_every_playlist_page(monkeypatch, order, expected):
    calls = paged_playlist_items(monkeypatch)
    monkeypatch.setattr(router.random, 'shuffle', lambda videos: None)
    monkeypatch.setattr(router.random, 'choice', lambda videos: videos[-1])
    assert queued('?list=PLx&order=' + order) == (expected, 0)
    assert calls == [None, 'P2', 'P3']


def test_a_shuffled_playlist_stops_paging_when_its_token_repeats(monkeypatch):
    calls = paged_playlist_items(monkeypatch, last_token='P3')
    monkeypatch.setattr(router.random, 'shuffle', lambda videos: None)
    assert queued('?list=PLx&order=shuffle') == (['a', 'b', 'c'], 0)
    assert calls == [None, 'P2', 'P3']


def test_a_shuffled_playlist_stops_paging_when_its_tokens_loop(monkeypatch):
    calls = paged_playlist_items(monkeypatch, last_token='P2')
    monkeypatch.setattr(router.random, 'shuffle', lambda videos: None)
    assert queued('?list=PLx&order=shuffle') == (['a', 'b', 'c'], 0)
    assert calls == [None, 'P2', 'P3']


def test_play_marks_a_dash_manifest_for_inputstream_adaptive(monkeypatch):
    from test_mpd import FORMATS
    resp = {'streamingData': {'adaptiveFormats': FORMATS}, 'videoDetails': {'videoId': 'abcdefghijk', 'title': 'T'}}
    ok, li = play(PlayerApi(resp), monkeypatch)
    assert ok and li.properties['inputstream.adaptive.manifest_type'] == 'mpd'


@pytest.mark.parametrize('query', ['', '&audio=1'])
def test_play_prefers_hls_when_direct_media_is_untrusted(monkeypatch, query):
    """Even audio-only playback must not build a DASH manifest from direct URLs already found unusable."""
    from test_mpd import FORMATS
    hls_url = 'https://manifest.googlevideo.com/x.m3u8'
    resp = {'streamingData': {'adaptiveFormats': FORMATS, 'hlsManifestUrl': hls_url},
            'videoDetails': {'videoId': 'abcdefghijk', 'title': 'T'}}
    client = dict({'ua': 'Test UA/1.0'}, **{mediaprobe.PREFER_HLS: True})
    monkeypatch.setitem(xbmcaddon.SETTINGS, router.STREAM_SELECTION, 2)
    ok, li = play(PlayerApi(resp, client=client), monkeypatch, query=query)
    assert ok and li.path == hls_url and li.mime == 'application/vnd.apple.mpegurl'
    assert li.properties['inputstream'] == 'inputstream.ffmpegdirect'
    assert li.properties['inputstream.ffmpegdirect.manifest_type'] == 'hls'
    assert 'inputstream.adaptive.stream_headers' not in li.properties
    assert 'inputstream.adaptive.stream_selection_type' not in li.properties  # ISA isn't the inputstream here


def test_play_hls_fallback_serves_only_the_preferred_audio(monkeypatch):
    from test_mpd import FORMATS

    from resources.lib.youtube import kodi
    url = 'https://manifest.googlevideo.com/api/manifest/hls_variant/id/x/file/index.m3u8'
    master = '\n'.join([
        '#EXTM3U',
        '#EXT-X-MEDIA:URI="ar.m3u8",TYPE=AUDIO,GROUP-ID="a",LANGUAGE="ar",NAME="Arabic - dubbed-auto"',
        '#EXT-X-MEDIA:URI="en.m3u8",TYPE=AUDIO,GROUP-ID="a",LANGUAGE="en-US",NAME="English - original"',
        '#EXT-X-STREAM-INF:BANDWIDTH=100000,RESOLUTION=256x144,AUDIO="a"',
        'video.m3u8',
    ])

    def reads(u, headers=None, **kw):
        return 200, master.encode()

    resp = {'streamingData': {'adaptiveFormats': FORMATS, 'hlsManifestUrl': url},
            'videoDetails': {'videoId': 'abcdefghijk', 'title': 'T'}}
    client = dict({'ua': 'Test UA/1.0'}, **{mediaprobe.PREFER_HLS: True})
    ok, li = play(PlayerApi(resp, client=client), monkeypatch, reads=reads)
    assert ok and li.path == 'http://127.0.0.1:50152/hls/abcdefghijk.m3u8'
    with open(kodi.temp_file('abcdefghijk.m3u8'), encoding='utf-8') as handle:
        served = handle.read()
    assert 'ar.m3u8' not in served
    assert 'URI="https://manifest.googlevideo.com/api/manifest/hls_variant/id/x/file/en.m3u8"' in served


def test_play_hls_fallback_caps_the_master_at_maximum_quality(monkeypatch):
    from test_hls import MASTER
    from test_mpd import FORMATS

    from resources.lib.youtube import kodi
    url = 'https://manifest.googlevideo.com/api/manifest/hls_variant/id/x/file/index.m3u8'
    monkeypatch.setitem(xbmcaddon.SETTINGS, 'max_quality', 720)

    def reads(u, headers=None, **kw):
        return 200, MASTER.encode()

    resp = {'streamingData': {'adaptiveFormats': FORMATS, 'hlsManifestUrl': url},
            'videoDetails': {'videoId': 'abcdefghijk', 'title': 'T'}}
    client = dict({'ua': 'Test UA/1.0'}, **{mediaprobe.PREFER_HLS: True})
    ok, li = play(PlayerApi(resp, client=client), monkeypatch, reads=reads)
    assert ok and li.properties['inputstream'] == 'inputstream.ffmpegdirect'
    assert 'inputstream.adaptive.chooser_resolution_max' not in li.properties
    with open(kodi.temp_file('abcdefghijk.m3u8'), encoding='utf-8') as handle:
        served = handle.read()
    assert 'itag/301' not in served  # 1080p is above the cap
    assert 'itag/300' in served and 'itag/91' in served  # 720p and 144p remain adaptive


def test_live_hls_fallback_keeps_preferred_audio_and_low_resolution_cap(monkeypatch):
    """Live fallback HLS still uses ISA, but its playlist copy keeps the same fork filtering as videos."""
    from resources.lib.youtube import kodi
    url = 'https://manifest.googlevideo.com/api/manifest/hls_variant/id/x/file/index.m3u8'
    master = '\n'.join([
        '#EXTM3U',
        '#EXT-X-MEDIA:URI="ar.m3u8",TYPE=AUDIO,GROUP-ID="a",LANGUAGE="ar",NAME="Arabic - dubbed-auto"',
        '#EXT-X-MEDIA:URI="en.m3u8",TYPE=AUDIO,GROUP-ID="a",LANGUAGE="en-US",NAME="English - original"',
        '#EXT-X-STREAM-INF:BANDWIDTH=100000,RESOLUTION=1920x1080,AUDIO="a"',
        'high.m3u8',
        '#EXT-X-STREAM-INF:BANDWIDTH=100000,RESOLUTION=256x144,AUDIO="a"',
        'low.m3u8',
    ])
    monkeypatch.setitem(xbmcaddon.SETTINGS, 'max_quality', 240)
    resp = {'streamingData': {'hlsManifestUrl': url},
            'videoDetails': {'videoId': 'abcdefghijk', 'isLive': True}}
    client = dict({'ua': 'Test UA/1.0'}, **{mediaprobe.PREFER_HLS: True})
    ok, li = play(PlayerApi(resp, client=client), monkeypatch,
                  reads=lambda u, headers=None, **kw: (200, master.encode()))
    assert ok and li.path == 'http://127.0.0.1:50152/hls/abcdefghijk.m3u8'
    assert li.properties['inputstream'] == 'inputstream.adaptive'
    assert li.properties['inputstream.adaptive.manifest_type'] == 'hls'
    assert li.properties['inputstream.adaptive.stream_selection_type'] == 'fixed-res'
    with open(kodi.temp_file('abcdefghijk.m3u8'), encoding='utf-8') as handle:
        served = handle.read()
    assert 'ar.m3u8' not in served and 'high.m3u8' not in served
    assert 'URI="https://manifest.googlevideo.com/api/manifest/hls_variant/id/x/file/en.m3u8"' in served
    assert 'https://manifest.googlevideo.com/api/manifest/hls_variant/id/x/file/low.m3u8' in served


def test_hls_fallback_reads_the_playlist_directly_when_video_is_not_relayed(monkeypatch):
    """The player route is direct with a configured network proxy unless Send video through the proxy is on."""
    from resources.lib.youtube import http, kodi, proxy
    url = 'https://manifest.googlevideo.com/api/manifest/hls_variant/id/x/file/index.m3u8'
    master = '\n'.join([
        '#EXTM3U',
        '#EXT-X-STREAM-INF:BANDWIDTH=100000,RESOLUTION=1920x1080',
        'high.m3u8',
        '#EXT-X-STREAM-INF:BANDWIDTH=100000,RESOLUTION=256x144',
        'low.m3u8',
    ])
    monkeypatch.setitem(xbmcaddon.SETTINGS, 'proxy_type', proxy.HTTP)
    monkeypatch.setitem(xbmcaddon.SETTINGS, 'proxy_host', 'proxy.invalid')
    monkeypatch.setitem(xbmcaddon.SETTINGS, 'proxy_port', 1)
    monkeypatch.setitem(xbmcaddon.SETTINGS, 'proxy_video', False)
    monkeypatch.setitem(xbmcaddon.SETTINGS, 'max_quality', 240)

    def direct_read(u, *args, **kwargs):
        assert u == url
        return 200, master.encode()

    def proxied_read(u, *args, **kwargs):
        raise AssertionError('the fallback playlist took the proxied metadata route')

    monkeypatch.setattr(http, 'request_direct', direct_read)
    resp = {'streamingData': {'hlsManifestUrl': url},
            'videoDetails': {'videoId': 'abcdefghijk', 'title': 'T'}}
    client = dict({'ua': 'Test UA/1.0'}, **{mediaprobe.PREFER_HLS: True})
    ok, li = play(PlayerApi(resp, client=client), monkeypatch, reads=proxied_read)
    assert ok and li.path == 'http://127.0.0.1:50152/hls/abcdefghijk.m3u8'
    with open(kodi.temp_file('abcdefghijk.m3u8'), encoding='utf-8') as handle:
        served = handle.read()
    assert 'high.m3u8' not in served
    assert 'https://manifest.googlevideo.com/api/manifest/hls_variant/id/x/file/low.m3u8' in served


def test_hls_fallback_reads_and_rewrites_through_the_relay_when_video_is_relayed(monkeypatch):
    from resources.lib.youtube import http, kodi, proxy
    url = 'https://manifest.googlevideo.com/api/manifest/hls_variant/id/x/file/index.m3u8'
    master = '\n'.join([
        '#EXTM3U',
        '#EXT-X-STREAM-INF:BANDWIDTH=100000,RESOLUTION=1920x1080',
        'high.m3u8',
        '#EXT-X-STREAM-INF:BANDWIDTH=100000,RESOLUTION=256x144',
        'low.m3u8',
    ])
    monkeypatch.setitem(xbmcaddon.SETTINGS, 'proxy_type', proxy.HTTP)
    monkeypatch.setitem(xbmcaddon.SETTINGS, 'proxy_host', 'proxy.invalid')
    monkeypatch.setitem(xbmcaddon.SETTINGS, 'proxy_port', 1)
    monkeypatch.setitem(xbmcaddon.SETTINGS, 'proxy_video', True)
    monkeypatch.setitem(xbmcaddon.SETTINGS, 'max_quality', 240)

    def direct_read(u, *args, **kwargs):
        raise AssertionError('the relayed fallback playlist bypassed the proxy')

    monkeypatch.setattr(http, 'request_direct', direct_read)
    resp = {'streamingData': {'hlsManifestUrl': url},
            'videoDetails': {'videoId': 'abcdefghijk', 'title': 'T'}}
    client = dict({'ua': 'Test UA/1.0'}, **{mediaprobe.PREFER_HLS: True})
    ok, li = play(PlayerApi(resp, client=client), monkeypatch,
                  reads=lambda u, headers=None, **kw: (200, master.encode()))
    assert ok and li.path == 'http://127.0.0.1:50152/hls/abcdefghijk.m3u8'
    with open(kodi.temp_file('abcdefghijk.m3u8'), encoding='utf-8') as handle:
        served = handle.read()
    assert served.count('http://127.0.0.1:50152/relay/') == 1  # only the capped 144p variant remains


def test_play_choose_quality_uses_hls_variants_when_direct_media_is_untrusted(monkeypatch):
    from test_hls import MASTER
    from test_mpd import FORMATS

    from resources.lib.youtube import http, kodi
    url = 'https://manifest.googlevideo.com/api/manifest/hls_variant/id/x/file/index.m3u8'
    master = MASTER.replace('URI="https://manifest.googlevideo.com/hls_playlist/itag/233/index.m3u8"',
                            'URI="audio/index.m3u8"')
    monkeypatch.setattr(http, 'request', lambda u, headers=None, **kw: (200, master.encode()))
    resp = {'streamingData': {'adaptiveFormats': FORMATS, 'hlsManifestUrl': url},
            'videoDetails': {'videoId': 'abcdefghijk', 'title': 'T'}}
    client = dict({'ua': 'Test UA/1.0'}, **{mediaprobe.PREFER_HLS: True})
    ok, li, offered = choose_play(PlayerApi(resp, client=client), monkeypatch, 1)
    assert offered == ['1080p • 6.8 Mbps', '720p60 • 4.5 Mbps', '144p • 290 kbps']
    assert ok and li.path == 'http://127.0.0.1:50152/hls/abcdefghijk.m3u8'
    with open(kodi.temp_file('abcdefghijk.m3u8'), encoding='utf-8') as handle:
        served = handle.read()
    assert 'itag/300' in served and 'itag/301' not in served
    assert 'URI="https://manifest.googlevideo.com/api/manifest/hls_variant/id/x/file/audio/index.m3u8"' in served


def test_incognito_play_marks_the_pending_overlay_state(monkeypatch):
    assert published(monkeypatch, '&wl=1&incognito=true') == []
    pending = json.loads(xbmcgui.Window(10000).getProperty(overlay.PENDING_PROPERTY))
    assert pending.get('incognito') is True


def test_live_hls_is_marked_for_inputstream_adaptive(monkeypatch):
    resp = {'streamingData': {'hlsManifestUrl': 'https://x/x.m3u8'},
            'videoDetails': {'videoId': 'abcdefghijk', 'isLive': True}}
    ok, li = play(PlayerApi(resp), monkeypatch)
    assert ok and li.properties['inputstream.adaptive.manifest_type'] == 'hls'
