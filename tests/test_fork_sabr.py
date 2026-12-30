"""Fork-only SABR media-refusal, reload and live-fallback tests (kept separate from upstream's test_sabr.py)."""
import pytest
import xbmc
import xbmcaddon
import xbmcgui
import xbmcplugin
from test_sabr import (
    ANDROID,
    ANDROID_LIVE_SABR,
    APPLE_LIVE_SABR,
    FORMATS,
    LIVE_HLS,
    RESP,
    SABR_URL,
    TV_PLAYER,
    TV_RESP,
    TV_SABR_URL,
    LiveApi,
    RefusedApi,
    VisionApi,
    live,
    play,
    play_live,
    play_refused,
)

from resources.lib.youtube import innertube, livedash, mediaprobe, po_token, router, sabr


@pytest.fixture
def sabr_on(monkeypatch):
    xbmcaddon.SETTINGS[sabr.SETTING] = True
    monkeypatch.setitem(xbmc.CONDITIONS, 'System.AddonIsEnabled(inputstream.sabr)', True)


@pytest.fixture
def solves_n(monkeypatch):
    monkeypatch.setattr(sabr, 'solves_n', lambda: True)


@pytest.fixture
def live_sabr(monkeypatch):
    xbmcaddon.SETTINGS[livedash.SETTING] = livedash.SABR
    xbmcaddon.SETTINGS[sabr.SETTING] = False
    monkeypatch.setitem(xbmc.CONDITIONS, 'System.AddonIsEnabled(inputstream.sabr)', True)


def test_an_unusable_android_sabr_response_keeps_the_original_adaptive_streams(monkeypatch, sabr_on):
    """The Android response is preferred for SABR only once it yields a playable SABR item."""

    class Api(VisionApi):
        android = dict(RESP, streamingData={'adaptiveFormats': [], 'serverAbrStreamingUrl': SABR_URL})

        def player(self, video_id):
            return dict(RESP, streamingData={'adaptiveFormats': FORMATS}), innertube.PLAYER_CLIENTS[0]

    ok, li = play(monkeypatch, api=Api())
    assert ok and li.properties['inputstream'] == 'inputstream.adaptive'


class ProbeRefusedApi(RefusedApi):
    """Every app client's media probe failed, but the response is kept as a last resort."""

    def player(self, video_id):
        resp = dict(RESP, streamingData={'adaptiveFormats': FORMATS})
        return resp, dict(ANDROID, **{mediaprobe.MEDIA_REFUSED: True})


def test_media_probe_refusals_use_the_tv_player_without_app_sabr(monkeypatch, sabr_on, solves_n):
    ok, li = play_refused(monkeypatch, ProbeRefusedApi)
    assert ok and li.path == TV_SABR_URL and li.properties['inputstream'] == 'inputstream.sabr'
    assert li.properties['inputstream.sabr.player_url'] == TV_PLAYER


def test_the_tv_fallback_passes_a_minted_po_token_to_inputstream_sabr(monkeypatch, sabr_on, solves_n):
    monkeypatch.setattr(po_token, 'token', lambda resp, client: 'dG9rZW4' if client == innertube.TV else None)
    ok, li = play_refused(monkeypatch, ProbeRefusedApi)
    assert ok and li.properties['inputstream.sabr.po_token'] == 'dG9rZW4'


class ProbeRefusedSabrApi(RefusedApi):
    """Every app client's media probe failed, but the response still has its own SABR address."""

    def player(self, video_id):
        return RESP, dict(ANDROID, **{mediaprobe.MEDIA_REFUSED: True})

    def player_tv(self, video_id, token=None):
        raise AssertionError('the app response has usable SABR, so the TV fallback should not run')


def test_media_probe_refusals_try_the_apps_own_sabr_first(monkeypatch, sabr_on, solves_n):
    """Its session can stay unprotected where the signed-in TV session asks for a PO token."""
    xbmcaddon.SETTINGS[sabr.SETTING] = False
    ok, li = play_refused(monkeypatch, ProbeRefusedSabrApi)
    assert ok and li.path == SABR_URL and li.properties['inputstream'] == 'inputstream.sabr'
    assert li.properties['inputstream.sabr.client_name'] == str(ANDROID['id'])
    assert li.properties['inputstream.sabr.reload_url'] == 'http://127.0.0.1:61152/sabr/abcdefghijk/android'
    assert 'inputstream.sabr.player_url' not in li.properties


class VisionProbeRefusedSabrApi(ProbeRefusedSabrApi):
    """A refused visionOS response whose Android replacement has the safer SABR session."""

    def __init__(self):
        self.asked = []

    def player(self, video_id):
        return RESP, dict(innertube.PLAYER_CLIENTS[0], **{mediaprobe.MEDIA_REFUSED: True})

    def player_as(self, video_id, client_key):
        self.asked.append(client_key)
        return RESP, ANDROID


def test_media_probe_refusals_prefer_android_sabr_when_available(monkeypatch, sabr_on, solves_n):
    xbmcaddon.SETTINGS[sabr.SETTING] = False
    api = VisionProbeRefusedSabrApi()
    ok, li = play_refused(monkeypatch, lambda: api)
    assert ok and li.path == SABR_URL and api.asked == ['android']
    assert li.properties['inputstream.sabr.client_name'] == str(ANDROID['id'])
    assert li.properties['inputstream.sabr.reload_url'] == 'http://127.0.0.1:61152/sabr/abcdefghijk/android'


def test_media_probe_refusals_do_not_bypass_the_video_proxy(monkeypatch, sabr_on, solves_n):
    """inputstream.sabr fetches media itself, so relayed video stays on inputstream.adaptive."""
    monkeypatch.setattr(router.relay, 'enabled', lambda: True)
    xbmcaddon.SETTINGS[sabr.SETTING] = False
    ok, li = play_refused(monkeypatch, ProbeRefusedSabrApi)
    assert ok and li.properties['inputstream'] == 'inputstream.adaptive'


def play_refused_with_query(monkeypatch, api, query):
    from resources.lib.youtube import http

    def offline(url, headers=None, **kwargs):
        raise http.HTTPError(0, b'', url)
    monkeypatch.setattr(http, 'request', offline)
    monkeypatch.setitem(xbmcgui._PROPERTIES, 'youtube.port', '61152')
    plugin = router.Plugin(['plugin://plugin.video.youtube/play', '1', '?v=abcdefghijk' + query])
    plugin.api = api()
    plugin.play()
    [(ok, li)] = xbmcplugin.RESOLVED
    return ok, li


class LiveProbeRefusedSabrApi(RefusedApi):
    """A refused live response with SABR metadata; live playback must keep its adaptive controls."""
    tv_resp = dict(TV_RESP, videoDetails=dict(RESP['videoDetails'], isLive=True))

    def player(self, video_id):
        resp = dict(RESP,
                    streamingData=dict(RESP['streamingData'], hlsManifestUrl='https://example.com/master.m3u8'),
                    videoDetails=dict(RESP['videoDetails'], isLive=True))
        return resp, dict(ANDROID, **{mediaprobe.MEDIA_REFUSED: True})


def test_refused_live_media_keeps_live_playback_controls(monkeypatch, sabr_on, solves_n):
    ok, li = play_refused_with_query(monkeypatch, LiveProbeRefusedSabrApi, '&from_start=1')
    assert ok and li.properties['inputstream'] == 'inputstream.adaptive'
    assert li.properties['inputstream.adaptive.play_timeshift_buffer'] == 'true'
    assert li.properties['inputstream.adaptive.stream_selection_type'] == 'fixed-res'


def test_media_probe_refusals_remain_the_last_resort_without_the_tv_player(monkeypatch, sabr_on, solves_n):
    class SignedOut(ProbeRefusedApi):
        def signed_in(self):
            return False

    ok, li = play_refused(monkeypatch, SignedOut)
    assert ok and li.properties['inputstream'] == 'inputstream.adaptive'


def test_unusable_tv_streams_remain_the_last_resorts_fallback(monkeypatch, sabr_on, solves_n):
    """The TV fallback is tried first, but cannot end playback when its SABR item cannot be built."""
    class BrokenTv(ProbeRefusedApi):
        tv_resp = dict(TV_RESP, playerConfig={})

    ok, li = play_refused(monkeypatch, BrokenTv)
    assert ok and li.properties['inputstream'] == 'inputstream.adaptive'


def test_reload_retries_login_required_on_the_apps_api(monkeypatch):
    calls = []
    responses = [{'playabilityStatus': {'status': 'LOGIN_REQUIRED'}}, RESP]

    def post(self, endpoint, body, client, **kwargs):
        calls.append(kwargs.get('api'))
        return responses.pop(0)
    monkeypatch.setattr(innertube.InnerTube, '_post', post)
    assert innertube.InnerTube().player_reload('abcdefghijk', 'android') is RESP
    assert calls == [innertube.API, innertube.APPS_API]


def test_reload_with_a_sabr_address_does_not_retry(monkeypatch):
    calls = []

    def post(self, endpoint, body, client, **kwargs):
        calls.append(kwargs.get('api'))
        return RESP
    monkeypatch.setattr(innertube.InnerTube, '_post', post)
    assert innertube.InnerTube().player_reload('abcdefghijk', 'android') is RESP
    assert calls == [innertube.API]


def test_reload_without_a_sabr_address_tries_the_apps_api(monkeypatch):
    calls = []
    direct_only = dict(RESP, streamingData={'adaptiveFormats': FORMATS},
                       playabilityStatus={'status': 'OK'})
    responses = [direct_only, RESP]

    def post(self, endpoint, body, client, **kwargs):
        calls.append(kwargs.get('api'))
        return responses.pop(0)
    monkeypatch.setattr(innertube.InnerTube, '_post', post)
    assert innertube.InnerTube().player_reload('abcdefghijk', 'android') is RESP
    assert calls == [innertube.API, innertube.APPS_API]


def test_a_live_stream_falls_back_to_android_hls_when_neither_sabr_response_is_playable(monkeypatch, live_sabr):
    first = live([], APPLE_LIVE_SABR)
    del first['streamingData']['hlsManifestUrl']

    class Api(LiveApi):
        pass
    Api.first = first
    Api.android = live([], ANDROID_LIVE_SABR)

    ok, li = play_live(monkeypatch, Api())
    assert ok and li.path == LIVE_HLS and li.properties['inputstream'] == 'inputstream.adaptive'


def test_a_live_stream_prefers_a_muxed_hls_fallback_over_androids_demuxed_one(monkeypatch, live_sabr):
    muxed_hls = 'https://manifest.googlevideo.com/api/manifest/hls_variant/id/muxed.m3u8'
    demuxed_hls = 'https://manifest.googlevideo.com/api/manifest/hls_variant/demuxed/1/id/demuxed.m3u8'
    first = live([], APPLE_LIVE_SABR)
    first['streamingData']['hlsManifestUrl'] = muxed_hls
    android = live([], ANDROID_LIVE_SABR)
    android['streamingData']['hlsManifestUrl'] = demuxed_hls

    class Api(LiveApi):
        pass
    Api.first = first
    Api.android = android

    ok, li = play_live(monkeypatch, Api())
    assert ok and li.path == muxed_hls and li.properties['inputstream'] == 'inputstream.adaptive'


def test_a_live_stream_hls_follows_the_video_relay(monkeypatch, live_sabr):
    """inputstream.sabr fetches media itself, outside the relay, so relayed live playback stays adaptive."""
    monkeypatch.setattr(router.relay, 'enabled', lambda: True)
    ok, li = play_live(monkeypatch, LiveApi())
    assert ok and li.properties['inputstream'] == 'inputstream.adaptive'
    assert '/relay/' in li.path
    assert li.properties['inputstream.adaptive.stream_selection_type'] == 'fixed-res'
