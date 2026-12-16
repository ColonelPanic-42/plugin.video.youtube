import pytest

from resources.lib.youtube import http, innertube


@pytest.fixture
def api(monkeypatch):
    monkeypatch.setattr(innertube, 'RETRY_DELAY', 0)
    client = innertube.InnerTube()
    client._state['visitor'] = {'data': 'VISITOR', 'ts': 9e12}
    return client


def responses(monkeypatch, *results):
    """Make http.request_json return/raise each result in turn; returns the list of calls."""
    calls = []
    pending = list(results)

    def request_json(url, data=None, headers=None, **kwargs):
        calls.append(url.split('/v1/')[1].split('?')[0])
        result = pending.pop(0)
        if isinstance(result, Exception):
            raise result
        return result

    monkeypatch.setattr(http, 'request_json', request_json)
    return calls


def test_transient_failure_is_retried_once(api, monkeypatch):
    calls = responses(monkeypatch, http.HTTPError(429), {'ok': True})
    assert api.browse('FEtopics') == {'ok': True}
    assert calls == ['browse', 'browse']


def test_403_refreshes_visitor_before_retrying(api, monkeypatch):
    calls = responses(monkeypatch, http.HTTPError(403),
                      {'responseContext': {'visitorData': 'NEW'}}, {'ok': True})
    assert api.browse('FEtopics') == {'ok': True}
    assert calls == ['browse', 'guide', 'browse']
    assert api.visitor_data() == 'NEW'


def test_second_failure_gives_up_with_status(api, monkeypatch):
    responses(monkeypatch, http.HTTPError(503), http.HTTPError(503))
    with pytest.raises(innertube.InnerTubeError) as err:
        api.browse('FEtopics')
    assert err.value.status == 503


def test_bad_request_is_not_retried(api, monkeypatch):
    calls = responses(monkeypatch, http.HTTPError(400, b'{"error": {"message": "invalid argument"}}'))
    with pytest.raises(innertube.InnerTubeError, match='invalid argument'):
        api.browse('VLRDx')
    assert calls == ['browse']


def test_retry_stays_on_the_apps_api_host(api, monkeypatch):
    hosts = []

    def request_json(url, data=None, headers=None, **kwargs):
        hosts.append(url.split('/youtubei/')[0])
        if len(hosts) == 1:
            raise http.HTTPError(503)
        return {'ok': True}

    monkeypatch.setattr(http, 'request_json', request_json)
    assert api.watch_page('abcdefghijk') == {'ok': True}
    assert hosts == ['https://youtubei.googleapis.com'] * 2


def test_401_refreshes_the_token_and_retries(api, monkeypatch):
    from resources.lib.youtube import auth
    refreshed = []
    monkeypatch.setattr(auth, 'access_token', lambda force_refresh=False: refreshed.append(force_refresh) or 'TOKEN')
    calls = responses(monkeypatch, http.HTTPError(401), {'ok': True})
    assert api.browse('FEtopics') == {'ok': True}
    assert calls == ['browse', 'browse']
    assert True in refreshed


def test_blocked_request_is_not_retried(api, monkeypatch):
    calls = responses(monkeypatch, http.HTTPError(429, blocked=True))
    with pytest.raises(innertube.InnerTubeError) as err:
        api.browse('FEtopics')
    assert err.value.blocked and calls == ['browse']


BOT_CHECK = {'playabilityStatus': {'status': 'LOGIN_REQUIRED', 'reason': "Sign in to confirm you're not a bot"}}
PLAYABLE = {'playabilityStatus': {'status': 'OK'},
            'streamingData': {'adaptiveFormats': [{'itag': 137, 'url': 'https://example/v'}]}}


def player_hosts(monkeypatch, *results):
    """Answer player requests with each result in turn; returns the hosts they went to."""
    hosts = []
    pending = list(results)

    def request_json(url, data=None, headers=None, **kwargs):
        hosts.append(url.split('/youtubei/')[0])
        return pending.pop(0)

    monkeypatch.setattr(http, 'request_json', request_json)
    return hosts


def test_bot_check_asks_the_apps_host_again(api, monkeypatch):
    hosts = player_hosts(monkeypatch, BOT_CHECK, PLAYABLE)
    resp, client = api.player('abcdefghijk')
    assert resp is PLAYABLE and client is innertube.PLAYER_CLIENTS[0]
    assert hosts == ['https://www.youtube.com', 'https://youtubei.googleapis.com']


def test_after_a_bot_check_the_other_clients_use_the_apps_host(api, monkeypatch):
    hosts = player_hosts(monkeypatch, BOT_CHECK, BOT_CHECK, PLAYABLE)
    resp, client = api.player('abcdefghijk')
    assert client is innertube.PLAYER_CLIENTS[1]
    assert hosts[1:] == ['https://youtubei.googleapis.com'] * 2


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

    monkeypatch.setattr(innertube.relay, 'enabled', lambda: False)
    monkeypatch.setattr(http, 'request_direct', direct)
    monkeypatch.setattr(http, 'request', lambda *args, **kwargs: (_ for _ in ()).throw(AssertionError('proxied')))
    assert api._media_playable(ranged_playable('https://media/one'), innertube.PLAYER_CLIENTS[0])
    assert calls == [('https://media/one/audio', None,
                      {'User-Agent': innertube.PLAYER_CLIENTS[0]['ua'], 'Range': 'bytes=1000-1000'},
                      'HEAD', 5)]


def test_media_probe_uses_the_proxy_when_video_is_relayed(api, monkeypatch):
    calls = []

    def request(url, data=None, headers=None, method=None, timeout=20, priority=None):
        calls.append((url, data, headers, method, timeout, priority))
        return 206, b''

    monkeypatch.setattr(innertube.relay, 'enabled', lambda: True)
    monkeypatch.setattr(http, 'request', request)
    monkeypatch.setattr(http, 'request_direct', lambda *args, **kwargs: (_ for _ in ()).throw(AssertionError('direct')))
    assert api._media_playable(ranged_playable('https://media/one'), innertube.PLAYER_CLIENTS[0])
    assert calls == [('https://media/one/audio', None,
                      {'User-Agent': innertube.PLAYER_CLIENTS[0]['ua'], 'Range': 'bytes=1000-1000'},
                      'HEAD', 5, http.FOREGROUND)]


def test_media_probe_rejects_an_answer_that_ignored_the_range(api, monkeypatch):
    monkeypatch.setattr(innertube.relay, 'enabled', lambda: False)
    monkeypatch.setattr(http, 'request_direct', lambda *args, **kwargs: (200, b''))
    assert not api._media_playable(ranged_playable('https://media/one'), innertube.PLAYER_CLIENTS[0])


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
    assert innertube.in_po_token_experiment(experimental_playable('https://media/one'))
    assert not innertube.in_po_token_experiment(ranged_playable('https://media/one'))
    resp = ranged_playable('https://media/one')
    resp['streamingData']['adaptiveFormats'][0]['url'] += '?fexp=52227521%2C52227522%2C52227523'
    assert innertube.in_po_token_experiment(resp)
    resp['streamingData']['adaptiveFormats'] = [{'url': None}, {'url': 'not a url'}]
    assert not innertube.in_po_token_experiment(resp)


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
    assert client[innertube.PREFER_HLS] and client['key'] == 'visionos'
    assert resp['streamingData']['hlsManifestUrl'] == 'https://media/one/master.m3u8'
    assert calls == [('https://media/one/audio', 'HEAD'), ('https://media/one/master.m3u8', None),
                     ('https://media/one/variant.m3u8', None), ('https://media/one/segment.ts', 'HEAD'),
                     ('https://media/one/audio.m3u8', None), ('https://media/one/audio.ts', 'HEAD')]


def test_player_uses_experiment_streams_hls_after_fresh_visitor_refresh_fails(api, monkeypatch):
    player_hosts(monkeypatch, experimental_playable('https://media/one', 'https://media/one/master.m3u8'))
    player_visitor_refreshes(api, monkeypatch, fail=True)
    hls_probe_requests(monkeypatch)
    _, client = api.player('abcdefghijk')
    assert client[innertube.PREFER_HLS] and client['key'] == 'visionos'


def test_player_keeps_the_original_hls_when_the_fresh_visitors_media_is_unusable(api, monkeypatch):
    player_hosts(monkeypatch, experimental_playable('https://media/one', 'https://media/one/master.m3u8'),
                 experimental_playable('https://media/fresh'))
    player_visitor_refreshes(api, monkeypatch)
    hls_probe_requests(monkeypatch)
    resp, client = api.player('abcdefghijk')
    assert resp['streamingData']['hlsManifestUrl'] == 'https://media/one/master.m3u8'
    assert client[innertube.PREFER_HLS] and client['key'] == 'visionos'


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
    assert not api._hls_playable(resp, innertube.PLAYER_CLIENTS[0])


def test_player_keeps_the_first_client_as_last_resort_when_every_media_probe_fails(api, monkeypatch):
    # The first client's fresh-visitor retry adds one player response before the remaining clients.
    player_hosts(monkeypatch, *[ranged_playable('https://media/one')] * (len(innertube.PLAYER_CLIENTS) + 1))
    refreshes = player_visitor_refreshes(api, monkeypatch)

    def request(url, data=None, headers=None, method=None, timeout=20, priority=None):
        raise http.HTTPError(403)

    probe_requests(monkeypatch, request)
    resp, client = api.player('abcdefghijk')
    assert resp['streamingData']['adaptiveFormats'][1]['url'] == 'https://media/one/audio'
    assert client[innertube.MEDIA_REFUSED] and client['key'] == innertube.PLAYER_CLIENTS[0]['key']
    assert client is not innertube.PLAYER_CLIENTS[0]  # the shared client description is never mutated
    assert refreshes.count(True) == 1


def test_media_probe_target_chooses_the_smallest_audio_and_handles_missing_lengths():
    assert innertube.media_probe_target(ranged_playable('https://media/one')['streamingData']['adaptiveFormats']) == (
        {'itag': 140, 'mimeType': 'audio/mp4', 'url': 'https://media/one/audio', 'contentLength': '2000'}, 1000)
    assert innertube.media_probe_target([
        {'itag': 137, 'mimeType': 'video/mp4', 'url': 'https://media/video', 'contentLength': '4000'},
        {'itag': 140, 'mimeType': 'audio/mp4', 'url': 'https://media/audio'}]) == (
        {'itag': 137, 'mimeType': 'video/mp4', 'url': 'https://media/video', 'contentLength': '4000'}, 2000)
    assert innertube.media_probe_target([{'url': 'https://media/live'},
                                         {'url': 'https://media/bad', 'contentLength': 'bad'},
                                         {'contentLength': '2000'}]) is None


def test_bot_check_everywhere_is_reported_as_one(api, monkeypatch):
    hosts = player_hosts(monkeypatch, *[BOT_CHECK] * (len(innertube.PLAYER_CLIENTS) + 1))
    with pytest.raises(innertube.InnerTubeError) as err:
        api.player('abcdefghijk')
    assert err.value.bot_check and err.value.status is None
    assert len(hosts) == len(innertube.PLAYER_CLIENTS) + 1  # no visitor refreshes in between


def test_other_unplayable_reasons_are_not_bot_checks(api, monkeypatch):
    gone = {'playabilityStatus': {'status': 'ERROR', 'reason': 'Video unavailable'}}
    hosts = player_hosts(monkeypatch, *[gone] * len(innertube.PLAYER_CLIENTS))
    with pytest.raises(innertube.InnerTubeError, match='Video unavailable') as err:
        api.player('abcdefghijk')
    assert not err.value.bot_check
    assert set(hosts) == {'https://www.youtube.com'}


def test_members_only_videos_are_recognised_in_other_languages(api, monkeypatch):
    members = {'playabilityStatus': {'status': 'UNPLAYABLE', 'reason': 'Rejoignez cette chaîne pour accéder à des '
                                     'contenus réservés aux membres, comme cette vidéo.'}}
    player_hosts(monkeypatch, *[members] * len(innertube.PLAYER_CLIENTS))
    with pytest.raises(innertube.InnerTubeError) as err:
        api.player('abcdefghijk')
    assert err.value.members_only and not err.value.bot_check


def test_other_unplayable_videos_are_not_members_only(api, monkeypatch):
    private = {'playabilityStatus': {'status': 'UNPLAYABLE', 'reason': 'This video is private'}}
    player_hosts(monkeypatch, *[private] * len(innertube.PLAYER_CLIENTS))
    with pytest.raises(innertube.InnerTubeError) as err:
        api.player('abcdefghijk')
    assert not err.value.members_only


def test_history_player_request_carries_the_tv_players_timestamp(api, monkeypatch):
    """YouTube refuses some accounts' TV player requests without it ("The page needs to be reloaded.")."""
    sent = []
    monkeypatch.setattr(innertube.sts, 'tv_signature_timestamp', lambda ua: 20788001)
    monkeypatch.setattr(innertube.InnerTube, '_post', lambda self, endpoint, body, client, **kw: sent.append(
        (endpoint, body, client['key'])) or {})
    api.player_tracking('abcdefghijk')
    assert sent == [('player', {'videoId': 'abcdefghijk', 'contentCheckOk': True, 'racyCheckOk': True,
                                'playbackContext': {'contentPlaybackContext': {'signatureTimestamp': 20788001}}},
                     'tv_history')]


def test_tv_player_request_is_signed_in_with_the_tv_players_timestamp(api, monkeypatch):
    sent = []
    player = 'https://www.youtube.com/s/player/b6fad11a/tv-player-ias-tcl.vflset/tv-player-ias-tcl.js'
    monkeypatch.setattr(innertube.sts, 'tv_player', lambda ua, priority=None: (player, 20795001))
    monkeypatch.setattr(innertube.InnerTube, '_post', lambda self, endpoint, body, client, **kw: sent.append(
        (endpoint, body, client['key'], kw.get('use_auth'))) or {'ok': 1})
    assert api.player_tv('abcdefghijk') == ({'ok': 1}, player)
    [(endpoint, body, key, use_auth)] = sent
    assert (endpoint, key, use_auth) == ('player', 'tv', True)
    assert body['videoId'] == 'abcdefghijk'
    assert body['playbackContext']['contentPlaybackContext']['signatureTimestamp'] == 20795001
    assert 'reloadPlaybackContext' not in body['playbackContext']


def test_a_tv_reload_asks_the_tv_player_with_the_servers_token(api, monkeypatch):
    sent = []
    monkeypatch.setattr(innertube.sts, 'tv_player', lambda ua, priority=None: ('https://x/player.js', 20795001))
    monkeypatch.setattr(innertube.InnerTube, '_post', lambda self, endpoint, body, client, **kw: sent.append(
        (body, client['key'])) or {'fresh': 1})
    assert api.player_reload('abcdefghijk', 'tv', 'TOKEN') == {'fresh': 1}
    [(body, key)] = sent
    assert key == 'tv'
    assert body['playbackContext']['reloadPlaybackContext'] == {'reloadPlaybackParams': {'token': 'TOKEN'}}


def test_tv_player_request_goes_without_a_timestamp_it_couldnt_read():
    body = innertube.tv_player_body('abcdefghijk', None)
    assert 'signatureTimestamp' not in body['playbackContext']['contentPlaybackContext']


def test_history_player_request_goes_without_a_timestamp_it_couldnt_read():
    assert innertube.tracking_body('abcdefghijk', None) == {'videoId': 'abcdefghijk', 'contentCheckOk': True,
                                                            'racyCheckOk': True}


def test_the_selected_identitys_handle_is_read_from_the_account_switcher():
    def account(name, handle, selected, has_channel=True):
        return {'accountItem': {'accountName': {'simpleText': name}, 'channelHandle': {'simpleText': handle},
                                'isSelected': selected, 'hasChannel': has_channel}}
    resp = {'contents': [account('Person', '@person', False), account('Brand', '@brand', True)]}
    assert innertube.selected_channel_handle(resp) == '@brand'
    assert innertube.selected_channel_handle({'contents': [account('Brand', '@brand', True, False)]}) is None
    assert innertube.selected_channel_handle({'contents': [account('Person', '@person', False)]}) is None


def test_a_handle_resolves_to_its_channel(api, monkeypatch):
    sent = []

    def request_json(url, data=None, headers=None, **kwargs):
        sent.append((url, data, headers))
        return {'endpoint': {'browseEndpoint': {'browseId': 'UCbrandxxxxxxxxxxxxxxxxx'}}}
    monkeypatch.setattr(http, 'request_json', request_json)
    assert api.resolve_channel('@brand') == 'UCbrandxxxxxxxxxxxxxxxxx'
    url, data, headers = sent[0]
    assert url.endswith('navigation/resolve_url?prettyPrint=false') and b'https://www.youtube.com/@brand' in data
    assert 'Authorization' not in headers
    monkeypatch.setattr(http, 'request_json', lambda url, **kwargs: {'endpoint': {'urlEndpoint': {}}})
    assert api.resolve_channel('@nobody') is None


def test_player_as_asks_only_that_client(api, monkeypatch):
    hosts = player_hosts(monkeypatch, PLAYABLE)
    resp, client = api.player_as('abcdefghijk', 'android')
    assert resp is PLAYABLE and client['key'] == 'android' and len(hosts) == 1
    player_hosts(monkeypatch, BOT_CHECK)
    assert api.player_as('abcdefghijk', 'android')[0] is None
    assert api.player_as('abcdefghijk', 'nothing') == (None, None)
