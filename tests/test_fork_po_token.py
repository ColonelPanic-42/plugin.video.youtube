"""Optional PO token service integration (see po_token.py)."""
import json
from http.client import IncompleteRead

import pytest
import xbmcaddon
import xbmcgui
from test_sabr import FORMATS, RESP
from test_service import free_port

from resources.lib.youtube import http, innertube, po_token, sabr, service

TV = innertube.TV
TOKEN = 'dG9rZW4'


@pytest.fixture
def httpd():
    instance = service.Httpd(xbmcgui.Window(10000))
    yield instance
    instance.stop()


def answer_body(token=TOKEN):
    return json.dumps({'poToken': token}).encode('utf-8')


def service_answer(calls, body=None, status=200):
    def send(url, data=None, headers=None, method=None, timeout=20, use_proxy=True):
        calls.append({'url': url, 'payload': json.loads(data.decode('utf-8')), 'headers': dict(headers or {}),
                      'method': method, 'timeout': timeout, 'use_proxy': use_proxy})
        return status, answer_body() if body is None else body
    return send


def test_endpoint_accepts_a_base_address_host_or_explicit_get_pot():
    xbmcaddon.SETTINGS[po_token.SETTING] = 'docker-host:4416'
    assert po_token.endpoint() == 'http://docker-host:4416/get_pot'
    xbmcaddon.SETTINGS[po_token.SETTING] = 'http://docker-host:4416/'
    assert po_token.endpoint() == 'http://docker-host:4416/get_pot'
    xbmcaddon.SETTINGS[po_token.SETTING] = 'https://docker-host:4416/get_pot'
    assert po_token.endpoint() == 'https://docker-host:4416/get_pot'


@pytest.mark.parametrize('setting', ['', 'ftp://docker-host:4416', 'http://'])
def test_an_empty_or_unusable_endpoint_is_disabled(monkeypatch, setting):
    xbmcaddon.SETTINGS[po_token.SETTING] = setting
    monkeypatch.setattr(http, 'send', lambda *args, **kwargs: pytest.fail('must not be called'))
    assert po_token.token(RESP, TV) is None


def test_a_tv_player_response_gets_a_video_bound_token(monkeypatch):
    xbmcaddon.SETTINGS[po_token.SETTING] = 'http://docker-host:4416'
    calls = []
    monkeypatch.setattr(http, 'send', service_answer(calls))
    resp = dict(RESP, responseContext={'visitorData': 'visitor'})

    assert po_token.token(resp, TV) == TOKEN

    [call] = calls
    assert call['url'] == 'http://docker-host:4416/get_pot'
    assert call['method'] == 'POST' and call['use_proxy'] is False
    assert call['headers']['Content-Type'] == 'application/json'
    assert call['payload']['content_binding'] == 'abcdefghijk'
    client = call['payload']['innertube_context']['client']
    assert client['clientName'] == 'TVHTML5' and client['userAgent'] == TV['ua']
    assert client['visitorData'] == 'visitor'


def test_app_clients_do_not_use_a_webpo_token(monkeypatch):
    xbmcaddon.SETTINGS[po_token.SETTING] = 'http://docker-host:4416'
    monkeypatch.setattr(http, 'send', lambda *args, **kwargs: pytest.fail('must not be called'))
    assert po_token.token(RESP, innertube.PLAYER_CLIENTS[2]) is None  # ANDROID


@pytest.mark.parametrize('body', [b'not json', b'{}', b'[]', b'"token"', json.dumps({'poToken': ''}).encode('utf-8'),
                                  json.dumps({'poToken': 42}).encode('utf-8')])
def test_a_bad_answer_only_leaves_playback_without_a_token(monkeypatch, body):
    xbmcaddon.SETTINGS[po_token.SETTING] = 'http://docker-host:4416'
    monkeypatch.setattr(http, 'send', service_answer([], body))
    assert po_token.token(RESP, TV) is None


@pytest.mark.parametrize('exc', [http.HTTPError(0, b'', 'http://docker-host:4416/get_pot'),
                                 IncompleteRead(b'{"poToken"'), EOFError()])
def test_an_unreachable_or_truncated_service_only_leaves_playback_without_a_token(monkeypatch, exc):
    xbmcaddon.SETTINGS[po_token.SETTING] = 'http://docker-host:4416'

    def offline(*args, **kwargs):
        raise exc
    monkeypatch.setattr(http, 'send', offline)
    assert po_token.token(RESP, TV) is None


def test_a_tv_sabr_reload_asks_for_a_token_with_the_tv_client(httpd, monkeypatch):
    import urllib.parse
    import urllib.request

    monkeypatch.setattr(service.InnerTube, 'player_reload', lambda self, video_id, client_key, token=None: RESP)
    asked = []

    def token(resp, client):
        asked.append(client)
        return TOKEN
    monkeypatch.setattr(po_token, 'token', token)
    assert httpd.start(free_port())
    with urllib.request.urlopen('http://127.0.0.1:%d/sabr/abcdefghijk/tv' % httpd.port, timeout=5) as resp:
        reply = urllib.parse.parse_qs(resp.read().decode('utf-8'))
    assert asked == [service.TV] and reply['po_token'] == [TOKEN]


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
