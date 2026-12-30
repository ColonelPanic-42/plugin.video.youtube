"""Optional TV PO token service integration (see po_token.py)."""
import copy
import json
from http.client import IncompleteRead

import pytest
import xbmcaddon
import xbmcgui
from test_sabr import FORMATS, RESP, TV_PLAYER, TV_RESP, RefusedApi, play_refused
from test_service import free_port

from resources.lib.youtube import http, innertube, po_token, sabr, service

TV = innertube.TV
TOKEN = 'dG9rZW4'
VISITOR = 'dmlzaXRvcg'
LIVING_ROOM = 'bGl2aW5nLXJvb20'
SESSION = {'token': TOKEN, 'visitor_data': VISITOR, 'living_room_id': LIVING_ROOM}


@pytest.fixture
def sabr_on(monkeypatch):
    import xbmc
    xbmcaddon.SETTINGS[sabr.SETTING] = True
    monkeypatch.setitem(xbmc.CONDITIONS, 'System.AddonIsEnabled(inputstream.sabr)', True)


@pytest.fixture
def solves_n(monkeypatch):
    monkeypatch.setattr(sabr, 'solves_n', lambda: True)


@pytest.fixture
def httpd():
    instance = service.Httpd(xbmcgui.Window(10000))
    yield instance
    instance.stop()


def answer_body(**answer):
    values = {'poToken': TOKEN, 'visitorData': VISITOR, 'livingRoomPoTokenId': LIVING_ROOM}
    values.update(answer)
    return json.dumps(values).encode('utf-8')


def service_answer(calls, body=None, status=200):
    def send(url, data=None, headers=None, method=None, timeout=20, use_proxy=True):
        calls.append({'url': url, 'data': data, 'headers': dict(headers or {}), 'method': method,
                      'timeout': timeout, 'use_proxy': use_proxy})
        return status, answer_body() if body is None else body
    return send


def test_endpoint_accepts_a_base_address_host_or_explicit_tv_token():
    xbmcaddon.SETTINGS[po_token.SETTING] = 'docker-host:8081'
    assert po_token.endpoint() == 'http://docker-host:8081/tv-token'
    xbmcaddon.SETTINGS[po_token.SETTING] = 'http://docker-host:8081/'
    assert po_token.endpoint() == 'http://docker-host:8081/tv-token'
    xbmcaddon.SETTINGS[po_token.SETTING] = 'https://docker-host:8081/tv-token'
    assert po_token.endpoint() == 'https://docker-host:8081/tv-token'


@pytest.mark.parametrize('setting', ['', 'ftp://docker-host:8081', 'http://'])
def test_an_empty_or_unusable_endpoint_is_disabled(monkeypatch, setting):
    xbmcaddon.SETTINGS[po_token.SETTING] = setting
    monkeypatch.setattr(http, 'send', lambda *args, **kwargs: pytest.fail('must not be called'))
    assert po_token.session('abcdefghijk') is None


def test_the_tv_token_service_is_asked_directly(monkeypatch):
    xbmcaddon.SETTINGS[po_token.SETTING] = 'http://docker-host:8081'
    calls = []
    monkeypatch.setattr(http, 'send', service_answer(calls))

    assert po_token.session('abcdefghijk') == SESSION

    [call] = calls
    assert call['url'] == 'http://docker-host:8081/tv-token'
    assert call['data'] is None and call['use_proxy'] is False
    assert call['headers']['Accept'] == 'application/json'


@pytest.mark.parametrize('answer', [
    {'poToken': ''}, {'visitorData': ''}, {'livingRoomPoTokenId': ''}, {'poToken': 42}, {'visitorData': 42},
    {'livingRoomPoTokenId': 42},
])
def test_an_incomplete_answer_only_leaves_playback_without_a_token(monkeypatch, answer):
    xbmcaddon.SETTINGS[po_token.SETTING] = 'http://docker-host:8081'
    monkeypatch.setattr(http, 'send', service_answer([], answer_body(**answer)))
    assert po_token.session('abcdefghijk') is None


@pytest.mark.parametrize('body', [b'not json', b'{}', b'[]', b'"token"'])
def test_a_bad_answer_only_leaves_playback_without_a_token(monkeypatch, body):
    xbmcaddon.SETTINGS[po_token.SETTING] = 'http://docker-host:8081'
    monkeypatch.setattr(http, 'send', service_answer([], body))
    assert po_token.session('abcdefghijk') is None


@pytest.mark.parametrize('exc', [http.HTTPError(0, b'', 'http://docker-host:8081/tv-token'),
                                 IncompleteRead(b'{"poToken"'), EOFError()])
def test_an_unreachable_or_truncated_service_only_leaves_playback_without_a_token(monkeypatch, exc):
    xbmcaddon.SETTINGS[po_token.SETTING] = 'http://docker-host:8081'

    def offline(*args, **kwargs):
        raise exc
    monkeypatch.setattr(http, 'send', offline)
    assert po_token.session('abcdefghijk') is None


def test_the_tv_player_request_carries_the_living_room_token_session(monkeypatch):
    sent = []

    def request_json(url, data=None, headers=None, **kwargs):
        sent.append({'url': url, 'payload': json.loads(data.decode('utf-8')), 'headers': headers})
        return {'playabilityStatus': {'status': 'OK'}}
    monkeypatch.setattr(http, 'request_json', request_json)
    monkeypatch.setattr(po_token, 'session', lambda video_id: SESSION)
    monkeypatch.setattr(innertube.sts, 'tv_player',
                        lambda ua, priority=None: ('https://x/player.js', 20795001) if ua == innertube.TV_PLAYER['ua']
                        else (None, None))

    resp, player_url = innertube.InnerTube().player_tv('abcdefghijk')

    assert player_url == 'https://x/player.js'
    [call] = sent
    client = call['payload']['context']['client']
    assert client['clientName'] == 'TVHTML5'
    assert client['clientVersion'] == innertube.TV_PLAYER['context']['clientVersion']
    assert client['userAgent'] == innertube.TV_PLAYER['ua'] and client['visitorData'] == VISITOR
    assert client['clientScreen'] == 'WATCH'
    assert client['tvAppInfo'] == {'livingRoomPoTokenId': LIVING_ROOM}
    assert call['headers']['X-Goog-Visitor-Id'] == VISITOR
    assert call['headers']['User-Agent'] == innertube.TV_PLAYER['ua']
    body = call['payload']
    playback = body['playbackContext']['contentPlaybackContext']
    assert playback['signatureTimestamp'] == 20795001 and playback['lactMilliseconds'] == 60000
    assert playback['isInlinePlaybackNoAd'] is True
    assert body['playbackContext']['devicePlaybackCapabilities'] == {'supportsVp9Encoding': True, 'supportXhr': False}
    assert body['serviceIntegrityDimensions'] == {'poToken': TOKEN}
    token_session, client = po_token.embedded(resp)
    assert token_session == SESSION and client['ua'] == innertube.TV_PLAYER['ua']


def test_the_tv_player_request_stays_legacy_without_a_token_service(monkeypatch):
    sent = []

    def request_json(url, data=None, headers=None, **kwargs):
        sent.append(json.loads(data.decode('utf-8')))
        return {'playabilityStatus': {'status': 'OK'}}
    monkeypatch.setattr(http, 'request_json', request_json)
    monkeypatch.setattr(po_token, 'session', lambda video_id: None)
    monkeypatch.setattr(innertube.InnerTube, 'visitor_data', lambda self, refresh=False: VISITOR)
    monkeypatch.setattr(innertube.sts, 'tv_player', lambda ua, priority=None: ('https://x/player.js', 20795001))

    resp, _ = innertube.InnerTube().player_tv('abcdefghijk')

    [body] = sent
    assert 'serviceIntegrityDimensions' not in body
    assert 'devicePlaybackCapabilities' not in body['playbackContext']
    assert po_token.embedded(resp) == (None, None)


class AttestedTvApi(RefusedApi):
    """The signed-in TV player answers with a response authorized by the token service."""

    def player_tv(self, video_id, token=None):
        resp = copy.deepcopy(TV_RESP)
        client = dict(innertube.TV_PLAYER)
        po_token.attach(resp, SESSION, client)
        return resp, TV_PLAYER


def test_the_tv_fallback_passes_the_authorized_token_and_client_to_inputstream_sabr(monkeypatch, sabr_on, solves_n):
    ok, li = play_refused(monkeypatch, AttestedTvApi)
    assert ok and li.properties['inputstream.sabr.po_token'] == TOKEN
    assert li.properties['inputstream.sabr.client_name'] == str(innertube.TV_PLAYER['id'])
    assert li.properties['inputstream.sabr.client_version'] == innertube.TV_PLAYER['context']['clientVersion']
    assert li.properties['inputstream.sabr.user_agent'] == innertube.TV_PLAYER['ua']


def test_a_tv_sabr_reload_uses_the_token_the_reload_player_response_was_authorized_with(httpd, monkeypatch):
    import urllib.parse
    import urllib.request

    resp = copy.deepcopy(RESP)
    po_token.attach(resp, SESSION, dict(innertube.TV_PLAYER))
    monkeypatch.setattr(service.InnerTube, 'player_reload', lambda self, video_id, client_key, token=None: resp)
    monkeypatch.setattr(po_token, 'session', lambda video_id: pytest.fail('must not mint a second token'))
    assert httpd.start(free_port())
    with urllib.request.urlopen('http://127.0.0.1:%d/sabr/abcdefghijk/tv' % httpd.port, timeout=5) as reply:
        answer = urllib.parse.parse_qs(reply.read().decode('utf-8'))
    assert answer['po_token'] == [TOKEN]


def test_the_sabr_list_item_carries_the_token_it_is_given():
    videos, audios = sabr.videos(FORMATS), sabr.audios(FORMATS)
    li = sabr.list_item(RESP, TV, videos, audios, videos[2], audios[0], 'http://127.0.0.1:1/r', po_token=TOKEN)
    assert li.properties['inputstream.sabr.po_token'] == TOKEN


def test_a_reload_reply_carries_the_token_it_is_given():
    reply = sabr.reload_reply(RESP, TOKEN)
    assert 'po_token=' + TOKEN in reply


def test_a_reload_reply_without_a_token_stays_unchanged():
    reply = sabr.reload_reply(RESP)
    assert 'po_token=' not in reply
