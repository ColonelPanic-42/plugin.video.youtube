"""Fork-only media probing, PO-token experiment and HLS fallback tests.

Upstream beta21's ``streams_refused`` tests are deliberately absent from ``test_innertube.py``: the fork replaces
that one-shot audio-stream check with media probing that annotates each client for the router's HLS/SABR fallback.
"""

import pytest
from test_innertube import player_hosts

from resources.lib.youtube import http, innertube, mediaprobe, relay


@pytest.fixture
def api(monkeypatch):
    monkeypatch.setattr(innertube, 'RETRY_DELAY', 0)
    client = innertube.InnerTube()
    client._state['visitor'] = {'data': 'VISITOR', 'ts': 9e12}
    return client


def ranged_playable(url, hls_url=None):
    resp = {'playabilityStatus': {'status': 'OK'},
            'streamingData': {'adaptiveFormats': [
                {'itag': 137, 'mimeType': 'video/mp4', 'url': url + '/video', 'contentLength': '4000'},
                {'itag': 140, 'mimeType': 'audio/mp4', 'url': url + '/audio', 'contentLength': '2000'}]}}
    if hls_url:
        resp['streamingData']['hlsManifestUrl'] = hls_url
    return resp


def experimental_playable(url, hls_url=None):
    resp = ranged_playable(url, hls_url)
    for fmt in resp['streamingData']['adaptiveFormats']:
        fmt['url'] += '?fexp=51565115%2C52227522'
    return resp


HLS_MASTER = ('#EXTM3U\n#EXT-X-MEDIA:URI="audio.m3u8",TYPE=AUDIO,GROUP-ID="a"\n'
              '#EXT-X-STREAM-INF:BANDWIDTH=100000,RESOLUTION=256x144\nvariant.m3u8\n')
HLS_VARIANT = '#EXTM3U\n#EXTINF:6.0,\n#EXT-X-BYTERANGE:1000@0\nsegment.ts\n'


def hls_probe_requests(monkeypatch, master=HLS_MASTER, variant=HLS_VARIANT, segment_status=200):
    """Stand in for the direct-media and HLS probes: direct media 403s, HLS answers as given."""
    calls = []

    def playlist(body, audio=False):
        if body is None:
            raise http.HTTPError(403)
        if audio:
            body = body.replace('segment.ts', 'audio.ts')
        return 200, body.encode()

    def request(url, data=None, headers=None, method=None, timeout=20, priority=None):
        calls.append((url, method))
        if url.endswith('master.m3u8'):
            return playlist(master)
        if url.endswith('variant.m3u8'):
            return playlist(variant)
        if url.endswith('audio.m3u8'):
            return playlist(variant, audio=True)
        if url.endswith(('segment.ts', 'audio.ts')):
            if segment_status >= 400:
                raise http.HTTPError(segment_status)
            return segment_status, b''
        raise http.HTTPError(403)

    probe_requests(monkeypatch, request)
    return calls


def test_media_probe_asks_for_one_midstream_byte_with_the_clients_user_agent(api, monkeypatch):
    calls = []

    def direct(url, data=None, headers=None, method=None, timeout=20):
        calls.append((url, data, headers, method, timeout))
        return 206, b''

    monkeypatch.setattr(relay, 'enabled', lambda: False)
    monkeypatch.setattr(http, 'request_direct', direct)
    monkeypatch.setattr(http, 'request', lambda *args, **kwargs: (_ for _ in ()).throw(AssertionError('proxied')))
    probe = mediaprobe.media_probe(ranged_playable('https://media/one'), innertube.PLAYER_CLIENTS[0], api.priority)
    assert probe == 'playable'
    assert calls == [('https://media/one/audio', None,
                      {'User-Agent': innertube.PLAYER_CLIENTS[0]['ua'], 'Range': 'bytes=1000-1000'},
                      'HEAD', 5)]


def test_media_probe_uses_the_proxy_when_video_is_relayed(api, monkeypatch):
    calls = []

    def request(url, data=None, headers=None, method=None, timeout=20, priority=None):
        calls.append((url, data, headers, method, timeout, priority))
        return 206, b''

    monkeypatch.setattr(relay, 'enabled', lambda: True)
    monkeypatch.setattr(http, 'request', request)
    monkeypatch.setattr(http, 'request_direct', lambda *args, **kwargs: (_ for _ in ()).throw(AssertionError('direct')))
    probe = mediaprobe.media_probe(ranged_playable('https://media/one'), innertube.PLAYER_CLIENTS[0], api.priority)
    assert probe == 'playable'
    assert calls == [('https://media/one/audio', None,
                      {'User-Agent': innertube.PLAYER_CLIENTS[0]['ua'], 'Range': 'bytes=1000-1000'},
                      'HEAD', 5, http.FOREGROUND)]


def test_media_probe_rejects_an_answer_that_ignored_the_range(api, monkeypatch):
    monkeypatch.setattr(relay, 'enabled', lambda: False)
    monkeypatch.setattr(http, 'request_direct', lambda *args, **kwargs: (200, b''))
    probe = mediaprobe.media_probe(ranged_playable('https://media/one'), innertube.PLAYER_CLIENTS[0], api.priority)
    assert probe != 'playable'


def probe_requests(monkeypatch, request):
    """Use the same stand-in for a media probe whichever playback route it takes."""
    monkeypatch.setattr(http, 'request', request)
    monkeypatch.setattr(http, 'request_direct', request)


def test_refused_media_is_retried_with_a_fresh_visitor(api, monkeypatch):
    """2026-12-16: YouTube refused visionOS's audio for a visitor id kept two days; a fresh one read through."""
    player_hosts(monkeypatch, ranged_playable('https://media/old'), ranged_playable('https://media/new'))
    refreshes = player_visitor_refreshes(api, monkeypatch)
    probes = []

    def request(url, data=None, headers=None, method=None, timeout=20, priority=None):
        probes.append(url)
        if '/old/' in url:
            raise http.HTTPError(403)
        return 206, b''

    probe_requests(monkeypatch, request)
    resp, client = api.player('abcdefghijk')
    assert client is innertube.PLAYER_CLIENTS[0]
    assert resp['streamingData']['adaptiveFormats'][1]['url'] == 'https://media/new/audio'
    assert probes == ['https://media/old/audio', 'https://media/new/audio']
    assert refreshes.count(True) == 1


def test_player_skips_a_client_whose_media_refuses_midstream_ranges(api, monkeypatch):
    player_hosts(monkeypatch, ranged_playable('https://media/one'), ranged_playable('https://media/one-fresh'),
                 ranged_playable('https://media/two'))
    refreshes = player_visitor_refreshes(api, monkeypatch)
    probes = []

    def request(url, data=None, headers=None, method=None, timeout=20, priority=None):
        probes.append(url)
        if '/one' in url:
            raise http.HTTPError(403)
        return 206, b''

    probe_requests(monkeypatch, request)
    resp, client = api.player('abcdefghijk')
    assert client is innertube.PLAYER_CLIENTS[1]
    assert resp['streamingData']['adaptiveFormats'][1]['url'] == 'https://media/two/audio'
    assert probes == ['https://media/one/audio', 'https://media/one-fresh/audio', 'https://media/two/audio']
    assert refreshes.count(True) == 1


def test_non_refusal_media_probe_failures_do_not_refresh_the_visitor(api, monkeypatch):
    player_hosts(monkeypatch, ranged_playable('https://media/one'), ranged_playable('https://media/two'))
    refreshes = player_visitor_refreshes(api, monkeypatch)

    def request(url, data=None, headers=None, method=None, timeout=20, priority=None):
        if '/one/' in url:
            raise http.HTTPError(500)
        return 206, b''

    probe_requests(monkeypatch, request)
    resp, client = api.player('abcdefghijk')
    assert client is innertube.PLAYER_CLIENTS[1]
    assert resp['streamingData']['adaptiveFormats'][1]['url'] == 'https://media/two/audio'
    assert refreshes.count(True) == 0


def test_po_token_experiment_is_read_from_encoded_fexp():
    assert mediaprobe.in_po_token_experiment(experimental_playable('https://media/one'))
    assert not mediaprobe.in_po_token_experiment(ranged_playable('https://media/one'))
    resp = ranged_playable('https://media/one')
    resp['streamingData']['adaptiveFormats'][0]['url'] += '?fexp=52227521%2C52227522%2C52227523'
    assert mediaprobe.in_po_token_experiment(resp)
    resp['streamingData']['adaptiveFormats'] = [{'url': None}, {'url': 'not a url'}]
    assert not mediaprobe.in_po_token_experiment(resp)


def player_visitor_refreshes(api, monkeypatch, fail=False):
    """Count fresh-visitor requests without fetching one through the guide endpoint."""
    refreshes = []

    def visitor(refresh=False):
        refreshes.append(refresh)
        if refresh and fail:
            raise innertube.InnerTubeError('no guide')
        return 'FRESH' if refresh else 'VISITOR'

    monkeypatch.setattr(api, 'visitor_data', visitor)
    return refreshes


def test_player_refreshes_the_visitor_once_for_experiment_streams(api, monkeypatch):
    hosts = player_hosts(monkeypatch, experimental_playable('https://media/one'),
                         ranged_playable('https://media/fresh'))
    refreshes = player_visitor_refreshes(api, monkeypatch)
    probe_requests(monkeypatch, lambda *args, **kwargs: (206, b''))
    resp, client = api.player('abcdefghijk')
    assert client is innertube.PLAYER_CLIENTS[0]
    assert resp['streamingData']['adaptiveFormats'][1]['url'] == 'https://media/fresh/audio'
    assert refreshes.count(True) == 1 and len(hosts) == 2


def test_player_refreshes_the_visitor_once_per_video_not_once_per_client(api, monkeypatch):
    player_hosts(monkeypatch, experimental_playable('https://media/one'),
                 experimental_playable('https://media/still-one'), experimental_playable('https://media/two'),
                 ranged_playable('https://media/three'))
    refreshes = player_visitor_refreshes(api, monkeypatch)
    probe_requests(monkeypatch, lambda *args, **kwargs: (206, b''))
    _, client = api.player('abcdefghijk')
    assert client is innertube.PLAYER_CLIENTS[2] and refreshes.count(True) == 1


def test_player_does_not_trust_experiment_streams_even_when_their_probe_passes(api, monkeypatch):
    player_hosts(monkeypatch, experimental_playable('https://media/one'),
                 experimental_playable('https://media/still-one'), ranged_playable('https://media/two'))
    player_visitor_refreshes(api, monkeypatch)
    probes = []

    def request(url, data=None, headers=None, method=None, timeout=20, priority=None):
        probes.append(url)
        return 206, b''

    probe_requests(monkeypatch, request)
    resp, client = api.player('abcdefghijk')
    assert client is innertube.PLAYER_CLIENTS[1]
    assert resp['streamingData']['adaptiveFormats'][1]['url'] == 'https://media/two/audio'
    assert probes == ['https://media/two/audio']  # the first client's direct probe is never trusted


def test_player_uses_hls_when_direct_media_refuses_ranges(api, monkeypatch):
    player_hosts(monkeypatch, ranged_playable('https://media/one', 'https://media/one/master.m3u8'))
    player_visitor_refreshes(api, monkeypatch, fail=True)
    calls = hls_probe_requests(monkeypatch)
    resp, client = api.player('abcdefghijk')
    assert client[mediaprobe.PREFER_HLS] and client['key'] == 'visionos'
    assert resp['streamingData']['hlsManifestUrl'] == 'https://media/one/master.m3u8'
    assert calls == [('https://media/one/audio', 'HEAD'), ('https://media/one/master.m3u8', None),
                     ('https://media/one/variant.m3u8', None), ('https://media/one/segment.ts', 'HEAD'),
                     ('https://media/one/audio.m3u8', None), ('https://media/one/audio.ts', 'HEAD')]


def test_player_uses_experiment_streams_hls_after_fresh_visitor_refresh_fails(api, monkeypatch):
    player_hosts(monkeypatch, experimental_playable('https://media/one', 'https://media/one/master.m3u8'))
    player_visitor_refreshes(api, monkeypatch, fail=True)
    hls_probe_requests(monkeypatch)
    _, client = api.player('abcdefghijk')
    assert client[mediaprobe.PREFER_HLS] and client['key'] == 'visionos'


def test_player_keeps_the_original_hls_when_the_fresh_visitors_media_is_unusable(api, monkeypatch):
    player_hosts(monkeypatch, experimental_playable('https://media/one', 'https://media/one/master.m3u8'),
                 experimental_playable('https://media/fresh'))
    player_visitor_refreshes(api, monkeypatch)
    hls_probe_requests(monkeypatch)
    resp, client = api.player('abcdefghijk')
    assert resp['streamingData']['hlsManifestUrl'] == 'https://media/one/master.m3u8'
    assert client[mediaprobe.PREFER_HLS] and client['key'] == 'visionos'


@pytest.mark.parametrize('master, variant, segment_status', [
    (None, HLS_VARIANT, 200),          # the master playlist itself is refused
    (HLS_MASTER, None, 200),           # the variant playlist is refused
    (HLS_MASTER, HLS_VARIANT, 403),    # the first media segment is refused
    (HLS_MASTER, '#EXTM3U\n', 200),    # the variant names no media segment
    ('not a playlist', HLS_VARIANT, 200),
])
def test_hls_probe_rejects_unusable_playlists(api, monkeypatch, master, variant, segment_status):
    resp = ranged_playable('https://media/one', 'https://media/one/master.m3u8')
    hls_probe_requests(monkeypatch, master, variant, segment_status)
    assert not mediaprobe.hls_playable(resp, innertube.PLAYER_CLIENTS[0], api.priority)


def test_player_keeps_the_first_client_as_last_resort_when_every_media_probe_fails(api, monkeypatch):
    # The first client's fresh-visitor retry adds one player response before the remaining clients.
    player_hosts(monkeypatch, *[ranged_playable('https://media/one')] * (len(innertube.PLAYER_CLIENTS) + 1))
    refreshes = player_visitor_refreshes(api, monkeypatch)

    def request(url, data=None, headers=None, method=None, timeout=20, priority=None):
        raise http.HTTPError(403)

    probe_requests(monkeypatch, request)
    resp, client = api.player('abcdefghijk')
    assert resp['streamingData']['adaptiveFormats'][1]['url'] == 'https://media/one/audio'
    assert client[mediaprobe.MEDIA_REFUSED] and client['key'] == innertube.PLAYER_CLIENTS[0]['key']
    assert client is not innertube.PLAYER_CLIENTS[0]  # the shared client description is never mutated
    assert refreshes.count(True) == 1


def test_media_probe_target_chooses_the_smallest_audio_and_handles_missing_lengths():
    assert mediaprobe.media_probe_target(ranged_playable('https://media/one')['streamingData']['adaptiveFormats']) == (
        {'itag': 140, 'mimeType': 'audio/mp4', 'url': 'https://media/one/audio', 'contentLength': '2000'}, 1000)
    assert mediaprobe.media_probe_target([
        {'itag': 137, 'mimeType': 'video/mp4', 'url': 'https://media/video', 'contentLength': '4000'},
        {'itag': 140, 'mimeType': 'audio/mp4', 'url': 'https://media/audio'}]) == (
        {'itag': 137, 'mimeType': 'video/mp4', 'url': 'https://media/video', 'contentLength': '4000'}, 2000)
    assert mediaprobe.media_probe_target([{'url': 'https://media/live'},
                                         {'url': 'https://media/bad', 'contentLength': 'bad'},
                                         {'contentLength': '2000'}]) is None
