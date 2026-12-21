"""Experimental playback through inputstream.sabr (see sabr.py)."""
import urllib.parse

import pytest
import xbmc
import xbmcaddon
import xbmcgui
import xbmcplugin
from test_mpd import fmt

from resources.lib.youtube import innertube, livedash, mpd, router, sabr, service

ANDROID = innertube.PLAYER_CLIENTS[2]
FORMATS = [
    fmt(160, 'video/mp4; codecs="avc1.4d400c"', 144, bitrate=100000, lastModified='11'),
    fmt(136, 'video/mp4; codecs="avc1.4d401f"', 720, bitrate=1000000, lastModified='12'),
    fmt(247, 'video/webm; codecs="vp9"', 720, bitrate=900000, lastModified='13'),
    fmt(137, 'video/mp4; codecs="avc1.640028"', 1080, bitrate=2500000, lastModified='14'),
    fmt(337, 'video/webm; codecs="vp09.02.51.10.01.09.16.09.00"', 2160, hdr=True, bitrate=15000000,
        lastModified='15'),
    fmt(597, 'video/mp4; codecs="avc1.4d400b"', 144, bitrate=50000, lastModified='16'),
    fmt(140, 'audio/mp4; codecs="mp4a.40.2"', audioChannels=2, bitrate=130000, lastModified='21'),
    fmt(251, 'audio/webm; codecs="opus"', audioChannels=2, bitrate=140000, lastModified='22'),
    fmt(599, 'audio/mp4; codecs="mp4a.40.5"', audioChannels=2, bitrate=30000, lastModified='23'),
]
SABR_URL = 'https://rr1.googlevideo.com/videoplayback?sabr=1'
RESP = {
    'streamingData': {'adaptiveFormats': FORMATS, 'serverAbrStreamingUrl': SABR_URL},
    'playerConfig': {'mediaCommonConfig': {'mediaUstreamerRequestConfig': {
        'videoPlaybackUstreamerConfig': 'Q09ORklH'}}},
    'videoDetails': {'videoId': 'abcdefghijk', 'title': 'T', 'lengthSeconds': '60'},
}


def itags(formats):
    return [f['itag'] for f in formats]


def test_formats_without_a_direct_address_are_offered():
    """The TV player's formats carry no URL: SABR needs none, where a DASH manifest does."""
    addressless = [{k: v for k, v in f.items() if k != 'url'} for f in FORMATS]
    assert itags(sabr.videos(addressless)) == itags(sabr.videos(FORMATS))
    assert itags(sabr.audios(addressless)) == itags(sabr.audios(FORMATS))
    assert mpd.select_video(addressless) == [] and mpd.select_audio(addressless) == []


def test_formats_sabr_refuses_are_left_out():
    assert 597 not in itags(sabr.videos(FORMATS)) and 599 not in itags(sabr.audios(FORMATS))


def test_videos_follow_the_quality_codec_and_hdr_settings():
    assert itags(sabr.videos(FORMATS)) == [160, 247, 136, 137, 337]  # lowest bitrate first
    assert itags(sabr.videos(FORMATS, max_height=1080, allow_hdr=False)) == [160, 247, 136, 137]
    assert itags(sabr.videos(FORMATS, codec='vp9')) == [247, 337]
    assert itags(sabr.videos(FORMATS, codec='av01')) == itags(sabr.videos(FORMATS))  # none offered: every codec


def test_playback_starts_at_720p_at_most():
    assert sabr.start_video(sabr.videos(FORMATS))['itag'] == 247  # the cheaper of the two 720p formats
    assert sabr.start_video(sabr.videos([FORMATS[3]]))['itag'] == 137  # nothing that short: the shortest


def dubbed(itag, track_id, name, default=False, **extra):
    track = {'id': track_id, 'displayName': name, 'audioIsDefault': default}
    return fmt(itag, 'audio/mp4; codecs="mp4a.40.2"', audioChannels=2, audioTrack=track, **extra)


TRACKS = [dubbed(140, 'en.4', 'English original', default=True, lastModified='1'),
          dubbed(140, 'de.3', 'German dubbed', lastModified='2')]


def test_audio_starts_on_the_original_or_kodis_language():
    assert sabr.start_audio(TRACKS)['audioTrack']['id'] == 'en.4'
    assert sabr.start_audio(TRACKS, audio_pref='kodi', ui_lang='de')['audioTrack']['id'] == 'de.3'
    assert sabr.start_audio(TRACKS, audio_pref='kodi', ui_lang='fr')['audioTrack']['id'] == 'en.4'


def test_audio_starts_in_the_preferred_codec():
    assert sabr.start_audio(sabr.audios(FORMATS), audio_codec='mp4a')['itag'] == 140
    assert sabr.start_audio(sabr.audios(FORMATS), audio_codec='opus')['itag'] == 251


def test_formats_are_named_as_inputstream_sabr_reads_them():
    assert sabr.format_id(dict(FORMATS[1], xtags='CgcKAnZiEgEx')) == '136:12:CgcKAnZiEgEx'
    assert sabr.video_entry(FORMATS[1]) == '136:12|1000000|1280|720'
    assert sabr.audio_entry(TRACKS[0]) == '140:1|en.4|en|do|English%20original|140000'
    assert sabr.audio_entry(TRACKS[1]) == '140:2|de.3|de|u|German%20dubbed|140000'
    assert sabr.audio_entry(FORMATS[6]) == '140:21|||||130000'  # a video with one track


def test_the_list_item_carries_what_inputstream_sabr_needs():
    videos, audios = sabr.videos(FORMATS), sabr.audios(FORMATS)
    li = sabr.list_item(RESP, ANDROID, videos, audios, videos[2], audios[0], 'http://127.0.0.1:1/sabr/x/android')
    props = {k[len('inputstream.sabr.'):]: v for k, v in li.properties.items() if k.startswith('inputstream.sabr.')}
    assert li.path == SABR_URL and li.properties['inputstream'] == 'inputstream.sabr'
    assert props == {
        'ustreamer_config': 'Q09ORklH', 'video_format': '136:12', 'audio_format': '140:21',
        'video_formats': ','.join(sabr.video_entry(f) for f in videos),
        'audio_tracks': ','.join(sabr.audio_entry(f) for f in audios),
        'client_name': '3', 'client_version': ANDROID['context']['clientVersion'], 'user_agent': ANDROID['ua'],
        'reload_url': 'http://127.0.0.1:1/sabr/x/android'}


def test_the_list_item_names_the_player_whose_n_to_solve():
    videos, audios = sabr.videos(FORMATS), sabr.audios(FORMATS)
    player = 'https://www.youtube.com/s/player/b6fad11a/tv-player-ias-tcl.vflset/tv-player-ias-tcl.js'
    li = sabr.list_item(RESP, ANDROID, videos, audios, videos[2], audios[0], 'http://127.0.0.1:1/r', player)
    assert li.properties['inputstream.sabr.player_url'] == player


@pytest.mark.parametrize('version, solves', [('21.1.0', True), ('21.1.1~beta2', True), ('22.0.0', True),
                                             ('21.0.0', False), ('', False)])
def test_inputstream_sabr_solves_n_from_21_1(monkeypatch, version, solves):
    monkeypatch.setattr(xbmcaddon.Addon, 'getAddonInfo', lambda self, key: version if key == 'version' else '')
    assert sabr.solves_n() is solves


def test_no_list_item_without_a_sabr_address():
    resp = dict(RESP, streamingData={'adaptiveFormats': FORMATS})
    assert sabr.list_item(resp, ANDROID, FORMATS[:1], FORMATS[6:7], FORMATS[0], FORMATS[6], '') is None


def test_a_reload_answers_with_the_fresh_address():
    reply = urllib.parse.parse_qs(sabr.reload_reply(RESP))
    assert reply == {'url': [SABR_URL], 'ustreamer_config': ['Q09ORklH']}
    assert sabr.reload_reply({'streamingData': {}}) is None


class Api:
    hl = 'en'

    def player(self, video_id):
        return RESP, ANDROID

    def signed_in(self):
        return False


@pytest.fixture
def sabr_on(monkeypatch):
    xbmcaddon.SETTINGS[sabr.SETTING] = True
    monkeypatch.setitem(xbmc.CONDITIONS, 'System.AddonIsEnabled(inputstream.sabr)', True)


def play(monkeypatch, query='', api=None):
    from resources.lib.youtube import http

    def offline(url, headers=None, **kwargs):
        raise http.HTTPError(0, b'', url)
    monkeypatch.setattr(http, 'request', offline)
    monkeypatch.setitem(xbmcgui._PROPERTIES, 'youtube.port', '61152')
    plugin = router.Plugin(['plugin://plugin.video.youtube/play', '1', '?v=abcdefghijk' + query])
    plugin.api = api or Api()
    plugin.play()
    [(ok, li)] = xbmcplugin.RESOLVED
    return ok, li


def test_with_the_setting_a_video_plays_through_inputstream_sabr(monkeypatch, sabr_on):
    ok, li = play(monkeypatch)
    assert ok and li.path == SABR_URL and li.properties['inputstream'] == 'inputstream.sabr'
    assert li.properties['inputstream.sabr.reload_url'] == 'http://127.0.0.1:61152/sabr/abcdefghijk/android'
    assert li.label == 'T'


def test_its_captions_are_files_named_with_their_language(monkeypatch, sabr_on):
    resp = dict(RESP, captions={'playerCaptionsTracklistRenderer': {'captionTracks': [
        {'languageCode': 'de', 'name': {'simpleText': 'German'}, 'baseUrl': 'https://www.youtube.com/api/timedtext?v=x'}]}})
    monkeypatch.setattr(Api, 'player', lambda self, video_id: (resp, ANDROID))
    xbmcaddon.SETTINGS['subs_format'] = 'ttml'
    _, li = play(monkeypatch)
    assert li.subtitles[0] == 'http://127.0.0.1:61152/sub/abcdefghijk/0.de.vtt'
    assert all(sub.endswith('.vtt') for sub in li.subtitles)  # WebVTT, whatever the Subtitle format setting
    assert service.SUBTITLE.match('/sub/abcdefghijk/0.de.vtt').groups() == ('abcdefghijk', '0', 'vtt')


VISIONOS_SABR_URL = 'https://rr1.googlevideo.com/videoplayback?sabr=1&c=visionos'


class VisionApi(Api):
    """The video from the first player client (visionOS), and what the Android client answers."""
    android = RESP

    def __init__(self):
        self.asked = []

    def player(self, video_id):
        return dict(RESP, streamingData=dict(RESP['streamingData'], serverAbrStreamingUrl=VISIONOS_SABR_URL)), \
            innertube.PLAYER_CLIENTS[0]

    def player_as(self, video_id, client_key):
        self.asked.append(client_key)
        if self.android is None:
            raise innertube.InnerTubeError('unplayable')
        return self.android, next(c for c in innertube.PLAYER_CLIENTS if c['key'] == client_key)


def test_a_video_plays_through_inputstream_sabr_from_the_android_client(monkeypatch, sabr_on):
    """The visionOS client's SABR wants a PO token about 40 seconds in; the Android client's doesn't."""
    api = VisionApi()
    ok, li = play(monkeypatch, api=api)
    assert ok and li.path == SABR_URL and api.asked == ['android']
    assert li.properties['inputstream.sabr.reload_url'] == 'http://127.0.0.1:61152/sabr/abcdefghijk/android'
    assert li.properties['inputstream.sabr.client_name'] == '3'


@pytest.mark.parametrize('android', ['no sabr address', 'live', 'no stream'])
def test_a_video_keeps_the_response_in_hand_without_an_android_one(monkeypatch, sabr_on, android):
    api = VisionApi()
    if android == 'no sabr address':
        api.android = dict(RESP, streamingData={'adaptiveFormats': FORMATS})
    elif android == 'live':
        api.android = dict(RESP, videoDetails={'videoId': 'abcdefghijk', 'isLive': True})
    else:
        api.android = None
    ok, li = play(monkeypatch, api=api)
    assert ok and li.path == VISIONOS_SABR_URL
    assert li.properties['inputstream.sabr.reload_url'] == 'http://127.0.0.1:61152/sabr/abcdefghijk/visionos'


def test_an_unusable_android_sabr_response_keeps_the_original_adaptive_streams(monkeypatch, sabr_on):
    """The Android response is preferred for SABR only once it yields a playable SABR item."""

    class Api(VisionApi):
        android = dict(RESP, streamingData={'adaptiveFormats': [], 'serverAbrStreamingUrl': SABR_URL})

        def player(self, video_id):
            return dict(RESP, streamingData={'adaptiveFormats': FORMATS}), innertube.PLAYER_CLIENTS[0]

    ok, li = play(monkeypatch, api=Api())
    assert ok and li.properties['inputstream'] == 'inputstream.adaptive'


@pytest.mark.parametrize('why', ['setting off', 'not installed', 'choose', 'no sabr address'])
def test_otherwise_it_plays_with_inputstream_adaptive(monkeypatch, sabr_on, why):
    query = ''
    if why == 'setting off':
        xbmcaddon.SETTINGS[sabr.SETTING] = False
    elif why == 'not installed':
        monkeypatch.setitem(xbmc.CONDITIONS, 'System.AddonIsEnabled(inputstream.sabr)', False)
    elif why == 'choose':
        query = '&choose=1'
        monkeypatch.setattr(xbmcgui.Dialog, 'select', lambda self, heading, items, **kwargs: 0)
    else:
        monkeypatch.setattr(Api, 'player', lambda self, video_id: (
            dict(RESP, streamingData={'adaptiveFormats': FORMATS}), ANDROID))
    ok, li = play(monkeypatch, query)
    assert ok and li.properties['inputstream'] == 'inputstream.adaptive'


TV_PLAYER = 'https://www.youtube.com/s/player/b6fad11a/tv-player-ias-tcl.vflset/tv-player-ias-tcl.js'
TV_SABR_URL = 'https://rr1.googlevideo.com/videoplayback?sabr=1&n=abc'
TV_RESP = dict(RESP, playabilityStatus={'status': 'OK'},
               streamingData={'adaptiveFormats': FORMATS, 'serverAbrStreamingUrl': TV_SABR_URL})


class RefusedApi(Api):
    """The app clients refuse the video (members only); the signed-in TV player answers with SABR."""
    tv_resp = TV_RESP

    def player(self, video_id):
        raise innertube.InnerTubeError('Join this channel', members_only=True)

    def signed_in(self):
        return True

    def player_tv(self, video_id, token=None):
        return self.tv_resp, TV_PLAYER


@pytest.fixture
def solves_n(monkeypatch):
    monkeypatch.setattr(sabr, 'solves_n', lambda: True)


def play_refused(monkeypatch, api=RefusedApi, query=''):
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


def test_what_the_app_clients_refuse_plays_from_the_signed_in_tv_player(monkeypatch, sabr_on, solves_n):
    ok, li = play_refused(monkeypatch)
    assert ok and li.path == TV_SABR_URL and li.properties['inputstream'] == 'inputstream.sabr'
    assert li.properties['inputstream.sabr.player_url'] == TV_PLAYER
    assert li.properties['inputstream.sabr.client_name'] == str(innertube.TV['id'])
    assert li.properties['inputstream.sabr.reload_url'] == 'http://127.0.0.1:61152/sabr/abcdefghijk/tv'


def test_the_tv_fallback_needs_no_sabr_playback_setting(monkeypatch, sabr_on, solves_n):
    """It plays only what wouldn't play at all, so the experimental setting doesn't hold it back."""
    xbmcaddon.SETTINGS[sabr.SETTING] = False
    ok, li = play_refused(monkeypatch)
    assert ok and li.path == TV_SABR_URL and li.properties['inputstream'] == 'inputstream.sabr'
    assert li.properties['inputstream.sabr.player_url'] == TV_PLAYER


class ProbeRefusedApi(RefusedApi):
    """Every app client's media probe failed, but the response is kept as a last resort."""

    def player(self, video_id):
        resp = dict(RESP, streamingData={'adaptiveFormats': FORMATS})
        return resp, dict(ANDROID, **{innertube.MEDIA_REFUSED: True})


def test_media_probe_refusals_use_the_tv_player_without_app_sabr(monkeypatch, sabr_on, solves_n):
    ok, li = play_refused(monkeypatch, ProbeRefusedApi)
    assert ok and li.path == TV_SABR_URL and li.properties['inputstream'] == 'inputstream.sabr'
    assert li.properties['inputstream.sabr.player_url'] == TV_PLAYER


class ProbeRefusedSabrApi(RefusedApi):
    """Every app client's media probe failed, but the response still has its own SABR address."""

    def player(self, video_id):
        return RESP, dict(ANDROID, **{innertube.MEDIA_REFUSED: True})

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
        return RESP, dict(innertube.PLAYER_CLIENTS[0], **{innertube.MEDIA_REFUSED: True})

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


class LiveProbeRefusedSabrApi(RefusedApi):
    """A refused live response with SABR metadata; live playback must keep its adaptive controls."""
    tv_resp = dict(TV_RESP, videoDetails=dict(RESP['videoDetails'], isLive=True))

    def player(self, video_id):
        resp = dict(RESP,
                    streamingData=dict(RESP['streamingData'], hlsManifestUrl='https://example.com/master.m3u8'),
                    videoDetails=dict(RESP['videoDetails'], isLive=True))
        return resp, dict(ANDROID, **{innertube.MEDIA_REFUSED: True})


def test_refused_live_media_keeps_live_playback_controls(monkeypatch, sabr_on, solves_n):
    ok, li = play_refused(monkeypatch, LiveProbeRefusedSabrApi, '&from_start=1')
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


@pytest.mark.parametrize('why', ['signed out', 'old inputstream.sabr', 'not installed', 'tv refuses', 'live',
                                 'no sabr address'])
def test_otherwise_the_refusal_stands(monkeypatch, sabr_on, solves_n, why):
    class Refused(RefusedApi):
        pass
    if why == 'signed out':
        Refused.signed_in = lambda self: False
    elif why == 'old inputstream.sabr':
        monkeypatch.setattr(sabr, 'solves_n', lambda: False)
    elif why == 'not installed':
        monkeypatch.setitem(xbmc.CONDITIONS, 'System.AddonIsEnabled(inputstream.sabr)', False)
    elif why == 'tv refuses':
        Refused.tv_resp = dict(TV_RESP, playabilityStatus={'status': 'LOGIN_REQUIRED'})
    elif why == 'live':
        Refused.tv_resp = dict(TV_RESP, videoDetails=dict(RESP['videoDetails'], isLive=True))
    else:
        Refused.tv_resp = dict(TV_RESP, streamingData={'adaptiveFormats': FORMATS})
    ok, _ = play_refused(monkeypatch, Refused)
    assert not ok


def test_the_service_answers_a_reload_from_the_same_client(monkeypatch):
    asked = []

    def player_reload(self, video_id, client_key, token=None):
        asked.append((video_id, client_key, token))
        return RESP
    monkeypatch.setattr(innertube.InnerTube, 'player_reload', player_reload)
    replies = []

    class Handler:
        path = '/sabr/abcdefghijk/android?reason=requested&token=T1'

        def _reply(self, body, content_type):
            replies.append((body, content_type))

        def send_error(self, code):
            replies.append(code)
    service._Handler._reply_sabr_reload(Handler(), 'abcdefghijk', 'android')
    assert asked == [('abcdefghijk', 'android', 'T1')]
    assert replies == [(sabr.reload_reply(RESP).encode(), 'application/x-www-form-urlencoded')]


def test_a_reload_without_a_fresh_address_fails(monkeypatch):
    monkeypatch.setattr(innertube.InnerTube, 'player_reload', lambda self, *args: {'streamingData': {}})
    replies = []

    class Handler:
        path = '/sabr/abcdefghijk/android?reason=expired'

        def send_error(self, code):
            replies.append(code)
    service._Handler._reply_sabr_reload(Handler(), 'abcdefghijk', 'android')
    assert replies == [502]


def test_reload_asks_the_named_client_with_the_token(monkeypatch):
    sent = []
    monkeypatch.setattr(innertube.InnerTube, '_post', lambda self, endpoint, body, client, **kwargs: sent.append(
        (endpoint, body, client['key'], kwargs.get('use_auth'))) or {})
    api = innertube.InnerTube()
    api.player_reload('abcdefghijk', 'ios', 'T1')
    endpoint, body, key, use_auth = sent[0]
    assert (endpoint, key, use_auth) == ('player', 'ios', False)
    assert body['playbackContext']['reloadPlaybackContext'] == {'reloadPlaybackParams': {'token': 'T1'}}
    assert api.player_reload('abcdefghijk', 'web') is None  # only the player clients and the TV's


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


def test_a_live_stream_plays_its_tallest_format_the_cheapest_of_those():
    assert sabr.best_video(sabr.videos(FORMATS))['itag'] == 337
    assert sabr.best_video([FORMATS[1], FORMATS[2]])['itag'] == 247  # two 720p formats: the lower bitrate


def live_fmt(itag, mime, height=None, **extra):
    """A live stream's format: segments only, no byte ranges or duration."""
    data = fmt(itag, mime, height, **extra)
    for key in ('initRange', 'indexRange', 'approxDurationMs'):
        del data[key]
    return data


VISIONOS = innertube.PLAYER_CLIENTS[0]
LIVE_HLS = 'https://manifest.googlevideo.com/api/manifest/hls_variant/id/x.1/file/index.m3u8'
APPLE_LIVE_SABR = 'https://rr1.googlevideo.com/videoplayback?source=yt_live_broadcast&sabr=1&c=apple'
ANDROID_LIVE_SABR = 'https://rr2.googlevideo.com/videoplayback?source=yt_live_broadcast&sabr=1&c=android'
# What the Apple clients list for a live stream: H.264 only, up to 1080p. The Android client adds VP9.
APPLE_LIVE = [
    live_fmt(298, 'video/mp4; codecs="avc1.4d4020"', 720, bitrate=3500000, lastModified='31'),
    live_fmt(299, 'video/mp4; codecs="avc1.64002a"', 1080, bitrate=5500000, lastModified='32'),
    live_fmt(140, 'audio/mp4; codecs="mp4a.40.2"', audioChannels=2, bitrate=130000, lastModified='33'),
]
ANDROID_LIVE = APPLE_LIVE + [
    live_fmt(302, 'video/webm; codecs="vp9"', 720, bitrate=2500000, lastModified='34'),
    live_fmt(303, 'video/webm; codecs="vp9"', 1080, bitrate=4500000, lastModified='35'),
    live_fmt(308, 'video/webm; codecs="vp9"', 1440, bitrate=9000000, lastModified='36'),
]


def live(formats, sabr_url):
    data = {'adaptiveFormats': formats, 'hlsManifestUrl': LIVE_HLS}
    if sabr_url:
        data['serverAbrStreamingUrl'] = sabr_url
    return {'streamingData': data, 'playerConfig': RESP['playerConfig'],
            'videoDetails': {'videoId': 'abcdefghijk', 'title': 'L', 'isLive': True}}


class LiveApi(Api):
    """A live stream from the first player client (visionOS), and what the Android client answers."""
    first = live(APPLE_LIVE, APPLE_LIVE_SABR)
    android = live(ANDROID_LIVE, ANDROID_LIVE_SABR)

    def __init__(self):
        self.asked = []

    def player(self, video_id):
        return self.first, VISIONOS

    def player_as(self, video_id, client_key):
        self.asked.append(client_key)
        return self.android, next(c for c in innertube.PLAYER_CLIENTS if c['key'] == client_key)


@pytest.fixture
def live_sabr(monkeypatch):
    """The Live streams setting picks inputstream.sabr, which is installed; the SABR playback setting (videos)
    stays off."""
    xbmcaddon.SETTINGS[livedash.SETTING] = livedash.SABR
    xbmcaddon.SETTINGS[sabr.SETTING] = False
    monkeypatch.setitem(xbmc.CONDITIONS, 'System.AddonIsEnabled(inputstream.sabr)', True)


def play_live(monkeypatch, api, query=''):
    from resources.lib.youtube import http

    def offline(url, headers=None, **kwargs):
        raise http.HTTPError(0, b'', url)
    monkeypatch.setattr(http, 'request', offline)
    monkeypatch.setitem(xbmcgui._PROPERTIES, 'youtube.port', '61152')
    plugin = router.Plugin(['plugin://plugin.video.youtube/play', '1', '?v=abcdefghijk' + query])
    plugin.api = api
    plugin.play()
    [(ok, li)] = xbmcplugin.RESOLVED
    return ok, li


def sabr_properties(li):
    return {k[len('inputstream.sabr.'):]: v for k, v in li.properties.items() if k.startswith('inputstream.sabr.')}


def test_with_the_live_streams_setting_a_live_stream_plays_through_inputstream_sabr(monkeypatch, live_sabr):
    """Its HLS stops at 1080p H.264; over SABR the Android client's VP9 plays, here 1440p."""
    api = LiveApi()
    ok, li = play_live(monkeypatch, api)
    props = sabr_properties(li)
    assert ok and li.path == ANDROID_LIVE_SABR and li.properties['inputstream'] == 'inputstream.sabr'
    assert api.asked == ['android']
    assert props['reload_url'] == 'http://127.0.0.1:61152/sabr/abcdefghijk/android'
    assert props['client_name'] == '3'


def test_a_live_stream_plays_at_one_quality_the_best_the_settings_allow(monkeypatch, live_sabr):
    """At the live edge segments come as they're made, which says nothing of the connection: adapting, a live
    stream stayed on its first format or dropped on a reply that had waited for the encoder."""
    _, li = play_live(monkeypatch, LiveApi())
    props = sabr_properties(li)
    assert props['video_format'] == '308:36' and props['video_formats'] == sabr.video_entry(ANDROID_LIVE[5])
    xbmcplugin.RESOLVED.clear()
    xbmcaddon.SETTINGS['max_quality'] = 1080
    _, li = play_live(monkeypatch, LiveApi())
    assert sabr_properties(li)['video_format'] == '303:35'  # the cheaper 1080p
    xbmcplugin.RESOLVED.clear()
    xbmcaddon.SETTINGS['codec'] = 'avc1'
    _, li = play_live(monkeypatch, LiveApi())
    assert sabr_properties(li)['video_format'] == '299:32'


def test_a_live_stream_plays_from_android_even_when_it_goes_no_higher(monkeypatch, live_sabr):
    """The visionOS client's SABR wants a PO token half a minute in; the Android client's doesn't."""
    class Api(LiveApi):
        android = live(APPLE_LIVE, ANDROID_LIVE_SABR)
    ok, li = play_live(monkeypatch, Api())
    assert ok and li.path == ANDROID_LIVE_SABR
    assert sabr_properties(li)['reload_url'] == 'http://127.0.0.1:61152/sabr/abcdefghijk/android'


@pytest.mark.parametrize('android', ['no sabr address', 'not live', 'no stream'])
def test_a_live_stream_keeps_the_response_in_hand_without_an_android_one(monkeypatch, live_sabr, android):
    class Api(LiveApi):
        pass
    if android == 'not live':
        Api.android = dict(RESP, playabilityStatus={'status': 'OK'})
    elif android == 'no sabr address':
        Api.android = live(ANDROID_LIVE, None)
    else:
        Api.android = None
    ok, li = play_live(monkeypatch, Api())
    props = sabr_properties(li)
    assert ok and li.path == APPLE_LIVE_SABR and props['video_format'] == '299:32'
    assert props['reload_url'] == 'http://127.0.0.1:61152/sabr/abcdefghijk/visionos'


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


@pytest.mark.parametrize('why', ['hls setting', 'only the videos setting', 'not installed', 'play from start',
                                 'video relay', 'no sabr address'])
def test_otherwise_a_live_stream_plays_its_hls_with_inputstream_adaptive(monkeypatch, live_sabr, why):
    api, query = LiveApi(), ''
    if why == 'hls setting':
        xbmcaddon.SETTINGS[livedash.SETTING] = livedash.HLS
    elif why == 'only the videos setting':  # the SABR playback setting is for videos, not live streams
        xbmcaddon.SETTINGS[livedash.SETTING] = livedash.HLS
        xbmcaddon.SETTINGS[sabr.SETTING] = True
    elif why == 'not installed':
        monkeypatch.setitem(xbmc.CONDITIONS, 'System.AddonIsEnabled(inputstream.sabr)', False)
    elif why == 'play from start':  # inputstream.sabr starts at the live edge
        query = '&from_start=1'
    elif why == 'video relay':  # inputstream.sabr fetches media itself, outside the relay
        monkeypatch.setattr(router.relay, 'enabled', lambda: True)
    else:
        api.first, api.android = live(APPLE_LIVE, None), live(ANDROID_LIVE, None)
    ok, li = play_live(monkeypatch, api, query)
    assert ok and li.properties['inputstream'] == 'inputstream.adaptive'
    if why == 'video relay':
        assert '/relay/' in li.path
    else:
        assert li.path == LIVE_HLS
    assert li.properties['inputstream.adaptive.stream_selection_type'] == 'fixed-res'
