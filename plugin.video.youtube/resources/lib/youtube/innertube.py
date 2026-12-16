# SPDX-License-Identifier: GPL-3.0-only
# Copyright (C) 2026 plugin.video.youtube
"""InnerTube API access.

Browsing (guide, browse, search, next) uses the TVHTML5 client, the same client youtube.com/tv
uses, so menus and shelves match the TV app. The TVHTML5 player needs the player JavaScript to
decipher stream URLs, so streams come from clients that return direct URLs.
"""
import base64
import json
import random
import string
import time
import urllib.parse

from . import auth, hls, http, kodi, relay, sts
from .parser import text, walk_dicts

API = 'https://www.youtube.com/youtubei/v1/'
# The same API as the mobile apps reach it. Tested 2026-11-21: 2 x 40 watch page requests at once, all
# answered in about 3 s each, where www.youtube.com answers bursts with its automated-queries page.
APPS_API = 'https://youtubei.googleapis.com/youtubei/v1/'
# InnerTube "params" values are base64 (URL-safe) protobuf messages that the apps build themselves.
# Decoded field by field (field number: value):
# A channel's About tab: 2: "about" (the tab's name) and 110: {1: {2: {}}}, which the app sends with it.
ABOUT_PARAMS = 'EgVhYm91dPIGBAoCEgA='
# A channel's search tab, as the mobile site sends it with the query: 2: "search" and 110: {1: {11: {}}}.
CHANNEL_SEARCH_PARAMS = 'EgZzZWFyY2jyBgQKAloA'
# The Shorts feed with no seed video, as the TV app's Shorts button opens it: 1: 15.
SHORTS_PARAMS = 'CA8='
# Player requests from IOS and ANDROID: 59: 1. Those clients were probed with it on 2026-11-19 and
# returned direct, non-ciphered adaptive URLs; re-probe without it before dropping it.
PLAYER_PARAMS = '2AMB'
# YouTube experiment whose direct GoogleVideo URLs are refused without a PO token. YouTube assigns it
# per visitor data, so a fresh visitor usually rolls out of it; HLS is reported to stay playable.
PO_TOKEN_EXPERIMENT = '52227522'
# Client annotations player() adds for the router: use HLS because the direct media is untrusted, and
# every client's media probe failed so the app client's own SABR or the signed-in TV fallback comes first.
PREFER_HLS = 'prefer_hls'
MEDIA_REFUSED = 'media_refused'

TV = {
    'key': 'tv',
    'id': 7,
    'context': {'clientName': 'TVHTML5', 'clientVersion': '7.20260707.07.00',
                'platform': 'TV', 'clientFormFactor': 'UNKNOWN_FORM_FACTOR'},
    'ua': 'Mozilla/5.0 (ChromiumStylePlatform) Cobalt/25.lts.30.1034943-gold (unlike Gecko), '
          'Unknown_TV_Unknown_0/Unknown (Unknown, Unknown)',
    'referer': 'https://www.youtube.com/tv',
}

# Only for the history's stats addresses (player_tracking): on 2026-11-29 TV's own player request answered
# UNPLAYABLE ("The page needs to be reloaded."), without them, while the same request as an older TV app on a
# Samsung TV answered OK with them. yt-dlp's tv_samsung client uses the same identity.
TV_HISTORY = dict(TV, key='tv_history',
                  context=dict(TV['context'], clientVersion='5.20260707', deviceMake='Samsung', deviceModel='UKS9800',
                               osName='Tizen', osVersion='2.4.0'),
                  ua='Mozilla/5.0 (SMART-TV; Linux; Tizen 2.4.0) AppleWebKit/538.1 (KHTML, like Gecko) '
                     'Version/2.4.0 TV Safari/538.1')

# Only for a video's upload date: the mobile web player's microformat has it exactly (publishDate), even for
# videos it won't play, where the watch page only says "3 months ago" in the viewer's language. About 10 KB.
MWEB = {
    'key': 'mweb',
    'id': 2,
    'context': {'clientName': 'MWEB', 'clientVersion': '2.20251120.01.00'},
    'ua': 'Mozilla/5.0 (iPhone; CPU iPhone OS 18_5 like Mac OS X) AppleWebKit/605.1.15 (KHTML, like Gecko) '
          'Version/18.5 Mobile/15E148 Safari/604.1',
}
# The desktop site, for a live stream's chat only: no other client's watch page carries it (see livechat.py).
WEB = {
    'key': 'web',
    'id': 1,
    'context': {'clientName': 'WEB', 'clientVersion': '2.20251201.01.00'},
    'ua': 'Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 '
          'Safari/537.36',
}

# Player clients tried in order. Each returned direct, non-ciphered adaptive URLs (up to
# 2160p VP9/AV1) and HLS for live streams when probed on 2026-11-19.
PLAYER_CLIENTS = [
    {
        'key': 'visionos',
        'id': 101,
        'context': {'clientName': 'VISIONOS', 'clientVersion': '1.02', 'deviceMake': 'Apple',
                    'deviceModel': 'RealityDevice17,1', 'osName': 'visionOS',
                    'osVersion': '26.5.23O471'},
        'ua': 'Mozilla/5.0 (Macintosh; Intel Mac OS X 15_7_3) AppleWebKit/605.1.15 '
              '(KHTML, like Gecko) Version/26.0 Safari/605.1.15',
    },
    {
        'key': 'ios',
        'id': 5,
        'context': {'clientName': 'IOS', 'clientVersion': '20.20.7', 'deviceMake': 'Apple',
                    'deviceModel': 'iPhone16,2', 'osName': 'iPhone', 'osVersion': '18.5.0.22F76'},
        'ua': 'com.google.ios.youtube/20.20.7 (iPhone16,2; U; CPU iOS 18_5_0 like Mac OS X;)',
        'params': PLAYER_PARAMS,
    },
    {
        'key': 'android',
        'id': 3,
        'context': {'clientName': 'ANDROID', 'clientVersion': '20.10.38', 'androidSdkVersion': 32,
                    'osName': 'Android', 'osVersion': '15'},
        'ua': 'com.google.android.youtube/20.10.38 (Linux; U; Android 15) gzip',
        'params': PLAYER_PARAMS,
    },
]

# The endpoint the TV app's like button posts to, by the likeStatus it asks for.
WATCH_LATER = 'WL'  # the signed-in account's Watch later playlist
RATE_ENDPOINTS = {'LIKE': 'like/like', 'DISLIKE': 'like/dislike', 'INDIFFERENT': 'like/removelike'}

VISITOR_TTL = 86400 * 3
CPN_CHARS = string.ascii_letters + string.digits + '-_'
RETRY_STATUSES = (0, 403, 429, 500, 502, 503, 504)
RETRY_DELAY = 1.5
# "Members" in the members-only reason: English, French, Spanish, Portuguese, Italian, German, Dutch, Polish.
MEMBER_WORDS = ('member', 'membre', 'miembro', 'membro', 'membri', 'mitglied', 'leden', 'członk')


class InnerTubeError(Exception):
    """status is the HTTP status (0 when YouTube couldn't be reached, None when not an HTTP failure).
    bot_check is set when YouTube refused the streams with its "confirm you're not a bot" check, members_only when
    the video is for a channel's members."""

    def __init__(self, message, status=None, blocked=False, bot_check=False, members_only=False):
        Exception.__init__(self, message)
        self.status = status
        self.blocked = blocked
        self.bot_check = bot_check
        self.members_only = members_only


def _client_headers(client):
    headers = {
        'Content-Type': 'application/json',
        'User-Agent': client['ua'],
        'Origin': 'https://www.youtube.com',
        'X-YouTube-Client-Name': str(client['id']),
        'X-YouTube-Client-Version': client['context']['clientVersion'],
    }
    if client.get('referer'):
        headers['Referer'] = client['referer']
    return headers


def _access_token():
    """The signed-in account's token, or None when signed out or the sign-in lapsed."""
    try:
        return auth.access_token()
    except auth.AuthError:
        return None


def _payload(body, context_client):
    payload = dict(body)
    payload['context'] = {'client': context_client, 'user': {'lockedSafetyMode': False},
                          'request': {'useSsl': True}}
    return json.dumps(payload).encode('utf-8')


def _api_error(exc):
    """An InnerTubeError carrying YouTube's own message for a failed request."""
    if exc.blocked:
        return InnerTubeError('YouTube is holding requests back', exc.status, blocked=True)
    return InnerTubeError(exc.json().get('error', {}).get('message') or str(exc), exc.status)


def _youtube_language(hl, gl):
    """YouTube's name for the language: plain 'es' is the Spanish of Spain, and it has a Latin American one."""
    return 'es-419' if hl == 'es' and gl != 'ES' else hl


class InnerTube:
    def __init__(self, priority=http.FOREGROUND):
        """priority: http.BACKGROUND for work nobody is waiting on (banners, history), which the request
        broker runs after what's on screen and drops while YouTube is holding requests back."""
        self.priority = priority
        self.hl, self.gl = kodi.language()
        self._state = kodi.load_json('state.json', {})

    def visitor_data(self, refresh=False):
        visitor = self._state.get('visitor')
        if not refresh and visitor and time.time() - visitor.get('ts', 0) < VISITOR_TTL:
            return visitor['data']
        resp = self._post('guide', {}, TV, use_auth=False, visitor=False)
        data = resp.get('responseContext', {}).get('visitorData')
        if data:
            self._state = kodi.load_json('state.json', {})
            self._state['visitor'] = {'data': data, 'ts': time.time()}
            kodi.save_json('state.json', self._state)
        return data

    @staticmethod
    def signed_in():
        return auth.active_account()[0] is not None

    def _post(self, endpoint, body, client, use_auth=True, visitor=True, retry=True, api=API):
        headers = _client_headers(client)
        context_client = dict(client['context'], hl=_youtube_language(self.hl, self.gl), gl=self.gl,
                              userAgent=client['ua'])
        if visitor:
            self._add_visitor(headers, context_client)
        token = _access_token() if use_auth else None
        if token:
            headers['Authorization'] = 'Bearer ' + token
        kodi.log('POST %s (%s%s, %s-%s)' % (endpoint, client['key'], ', auth' if token else '',
                                             context_client['hl'], context_client['gl']))
        try:
            return http.request_json(api + endpoint + '?prettyPrint=false', data=_payload(body, context_client),
                                     headers=headers, priority=self.priority)
        except http.HTTPError as exc:
            if not (retry and self._recover(exc, endpoint, bool(token), visitor)):
                raise _api_error(exc) from exc
        return self._post(endpoint, body, client, use_auth, visitor, retry=False, api=api)

    def _add_visitor(self, headers, context_client):
        visitor_data = self.visitor_data()
        if visitor_data:
            context_client['visitorData'] = visitor_data
            headers['X-Goog-Visitor-Id'] = visitor_data

    def _recover(self, exc, endpoint, authed, visitor):
        """Get ready to send a failed request once more; False when that wouldn't help."""
        if exc.blocked:
            return False  # Google's automated-queries page: the broker already waited out a hold and tried again.
        if exc.status == 401 and authed:
            auth.access_token(force_refresh=True)
            return True
        if exc.status not in RETRY_STATUSES:
            return False
        # Google turns some requests away briefly (403/429, the odd 5xx or dropped connection);
        # the same request usually succeeds a moment later. A 403 can also mean the visitor
        # id went stale, so fetch a fresh one first.
        kodi.log('HTTP %s on %s, retrying once' % (exc.status, endpoint))
        time.sleep(RETRY_DELAY)
        if exc.status == 403 and visitor:
            try:
                self.visitor_data(refresh=True)
            except InnerTubeError:
                pass
        return True

    def guide(self):
        return self._post('guide', {}, TV)

    def browse(self, browse_id=None, params=None, continuation=None, api=API):
        body = {}
        if continuation:
            body['continuation'] = continuation
        else:
            body['browseId'] = browse_id
            if params:
                body['params'] = params
        return self._post('browse', body, TV, api=api)

    def search(self, query=None, params=None, continuation=None):
        body = {'continuation': continuation} if continuation else {'query': query}
        if params and not continuation:
            body['params'] = params
        return self._post('search', body, TV)

    def channel_search(self, channel_id=None, query=None, continuation=None):
        """Search one channel's videos. The TV client ignores the query and answers with the channel's usual rows,
        so this asks as the mobile site does, signed out (see parser.parse_channel_search)."""
        if continuation:
            body = {'continuation': continuation}
        else:
            body = {'browseId': channel_id, 'params': CHANNEL_SEARCH_PARAMS, 'query': query}
        return self._post('browse', body, MWEB, use_auth=False)

    def channel_about(self, channel_id):
        """A channel's About tab as the visionOS app gets it: about 15 KB with the channel's banners, where
        the TV client's channel page is 0.4-1 MB."""
        body = {'browseId': channel_id, 'params': ABOUT_PARAMS}
        return self._post('browse', body, PLAYER_CLIENTS[0], use_auth=False, api=APPS_API)

    def live_chat_page(self, video_id):
        """A live stream's watch page as the desktop site gets it, signed out: the one with its chat's first token
        (see livechat.first_token)."""
        return self._post('next', {'videoId': video_id}, WEB, use_auth=False)

    def live_chat(self, continuation):
        """A live stream's chat messages since `continuation` (see livechat.parse), as the desktop site reads them."""
        return self._post('live_chat/get_live_chat', {'continuation': continuation}, WEB, use_auth=False)

    def watch_page(self, video_id):
        """The watch page as the visionOS app gets it: unlike the TV client's, it carries the description,
        like count and subscribers, in a small response."""
        body = {'videoId': video_id, 'racyCheckOk': True, 'contentCheckOk': True}
        return self._post('next', body, PLAYER_CLIENTS[0], use_auth=False, api=APPS_API)

    def upload_time(self, video_id):
        """When a video was uploaded, as YouTube writes it ('2026-07-30T06:13:49-07:00'), '' when it doesn't
        say. Sent to the host the apps use, which takes the bursts a listing's descriptions make."""
        resp = self._post('player', {'videoId': video_id}, MWEB, use_auth=False, api=APPS_API)
        micro = resp.get('microformat', {}).get('playerMicroformatRenderer', {})
        return micro.get('publishDate') or micro.get('uploadDate') or ''

    def next(self, video_id=None, playlist_id=None, params=None, continuation=None):
        if continuation:
            body = {'continuation': continuation}
        else:
            body = {'racyCheckOk': True, 'contentCheckOk': True}
            if video_id:
                body['videoId'] = video_id
            if playlist_id:
                body['playlistId'] = playlist_id
            if params:
                body['params'] = params
        return self._post('next', body, TV)

    def rate(self, video_id, status, params=None):
        """Like, dislike or un-rate a video for the signed-in account, as the TV app's like button does.
        `params` is the button's own likeParams/dislikeParams, sent along when known."""
        body = {'target': {'videoId': video_id}}
        if params:
            body['params'] = params
        return self._post(RATE_ENDPOINTS[status], body, TV)

    def subscribe(self, channel_id):
        """Subscribe the signed-in account to a channel, as the TV app's Subscribe button does. The button
        also sends params, but they only record where it was pressed (channel page or watch page)."""
        return self._post('subscription/subscribe', {'channelIds': [channel_id]}, TV)

    def unsubscribe(self, channel_id):
        return self._post('subscription/unsubscribe', {'channelIds': [channel_id]}, TV)

    def add_to_playlist(self, playlist_id, video_id):
        """Add a video to one of the signed-in account's playlists (WATCH_LATER for Watch later)."""
        return self._edit_playlist(playlist_id, {'action': 'ACTION_ADD_VIDEO', 'addedVideoId': video_id})

    def remove_from_playlist(self, playlist_id, video_id):
        return self._edit_playlist(playlist_id, {'action': 'ACTION_REMOVE_VIDEO_BY_VIDEO_ID',
                                                 'removedVideoId': video_id})

    def remove_playlist_entry(self, playlist_id, set_video_id):
        """Take one entry off a playlist by its setVideoId, as the TV app's "Remove from" menu item does
        (the same video can be in a playlist more than once)."""
        return self._edit_playlist(playlist_id, {'action': 'ACTION_REMOVE_VIDEO', 'setVideoId': set_video_id})

    def remove_saved_playlist(self, playlist_id):
        """Take a playlist saved from another channel out of the account's library. The TV sign-in can't
        delete the account's own playlists: YouTube refuses playlist/delete (and playlist/create) from it."""
        return self._post('like/removelike', {'target': {'playlistId': playlist_id}}, TV)

    def playlist_options(self, video_id):
        """The signed-in account's playlists, and which of them hold the video, as the TV app's
        "Save to playlist" dialog lists them."""
        return self._post('playlist/get_add_to_playlist', {'videoIds': [video_id]}, TV)

    def _edit_playlist(self, playlist_id, action):
        return self._post('browse/edit_playlist', {'playlistId': playlist_id, 'actions': [action]}, TV)

    def shorts(self, params=None):
        """The Shorts feed as the TV app's Shorts button opens it: [(video_id, thumb), ...]. `params`
        is the guide entry's own, when it has one."""
        first = self._post('reel/reel_item_watch', {'params': params or SHORTS_PARAMS,
                                                    'inputType': 'REEL_WATCH_INPUT_TYPE_SEEDLESS'}, TV)
        videos = []
        replacement = first.get('replacementEndpoint', {}).get('reelWatchEndpoint', {})
        if replacement.get('videoId'):
            videos.append((replacement['videoId'], _thumb(replacement)))
        token = first.get('sequenceContinuation')
        if token:
            seq = self._post('reel/reel_watch_sequence', {'sequenceParams': token}, TV)
            for entry in seq.get('entries', []):
                endpoint = entry.get('command', {}).get('reelWatchEndpoint', {})
                if endpoint.get('videoId') and all(v[0] != endpoint['videoId'] for v in videos):
                    videos.append((endpoint['videoId'], _thumb(endpoint)))
        return videos

    def account_name(self):
        """Display name of the signed-in account (from the TV account switcher)."""
        try:
            resp = self._post('account/accounts_list', {}, TV)
        except InnerTubeError:
            return None
        names = []
        for node in walk_dicts(resp):
            item = node.get('accountItem') or node.get('accountItemRenderer')
            if isinstance(item, dict):
                name = text(item.get('accountName'))
                handle = text(item.get('channelHandle') or item.get('accountByline'))
                if name:
                    names.append((item.get('isSelected', False), name, handle))
        if not names:
            return None
        names.sort(key=lambda x: not x[0])
        _, name, handle = names[0]
        return '%s (%s)' % (name, handle) if handle and handle != name else name

    def own_channel_handle(self):
        """The signed-in identity's channel handle ('@name'), from the TV account switcher, or None. With a Brand
        Account that's the brand's channel, the identity picked at sign-in."""
        try:
            resp = self._post('account/accounts_list', {}, TV)
        except InnerTubeError:
            return None
        return selected_channel_handle(resp)

    def resolve_channel(self, handle):
        """The channel id (UC...) a channel handle names, or None."""
        browse_id = self._resolve_url('https://www.youtube.com/' + handle).get('browseEndpoint', {}).get('browseId')
        return browse_id if (browse_id or '').startswith('UC') else None

    def clip(self, clip_id):
        """(video id, start seconds, end seconds) of a clip (youtube.com/clip/<id>), or None."""
        watch = self._resolve_url('https://www.youtube.com/clip/' + clip_id).get('watchEndpoint', {})
        times = clip_range(watch.get('params') or '')
        return (watch['videoId'],) + times if watch.get('videoId') and times else None

    def _resolve_url(self, url):
        """The endpoint YouTube resolves one of its web addresses to ({} when it can't), signed out."""
        try:
            return self._post('navigation/resolve_url', {'url': url}, TV, use_auth=False).get('endpoint', {})
        except InnerTubeError:
            return {}

    def player_tracking(self, video_id):
        """A TV player response (TV_HISTORY's) for the signed-in account. Its streams need signature
        solving and go unused, but its stats URLs are the ones YouTube counts towards history."""
        timestamp = sts.tv_signature_timestamp(TV_HISTORY['ua'])
        return self._post('player', tracking_body(video_id, timestamp), TV_HISTORY)

    def player_reload(self, video_id, client_key, token=None):
        """A fresh player response from the player client with this key, or the TV's (see player_tv), for a
        SABR stream's reload (see sabr.py): with the server's reload token when it sent one, trying the apps
        API host as well when the usual one gives no SABR address. None for a key that is neither."""
        if client_key == TV['key']:
            return self.player_tv(video_id, token)[0]
        client = next((c for c in PLAYER_CLIENTS if c['key'] == client_key), None)
        if client is None:
            return None
        body = _with_reload_token(_player_body(video_id, new_cpn(), client), token)
        resp = None
        error = None
        for api in (API, APPS_API):
            try:
                resp = self._post('player', body, client, use_auth=False, api=api)
            except InnerTubeError as exc:
                error = exc
                continue
            if resp.get('streamingData', {}).get('serverAbrStreamingUrl'):
                return resp
        if resp is not None:
            return resp
        if error:
            raise error
        return resp

    def player_as(self, video_id, client_key):
        """(player response, client) from the one player client with this key, signed out as player() asks;
        (None, client) when it has no streams Kodi can play, (None, None) for a key that isn't one."""
        client = next((c for c in PLAYER_CLIENTS if c['key'] == client_key), None)
        if client is None:
            return None, None
        return self._player_on(API, video_id, new_cpn(), client)[0], client

    def player_tv(self, video_id, token=None):
        """The signed-in TV player's response for playing through inputstream.sabr when the app clients refuse
        (see router.Plugin._tv_fallback), and its player script's address. It takes the TV sign-in, so it
        plays what the account may watch, members-only videos included; its streams are SABR only, and their
        address carries n, which inputstream.sabr solves with that script. With the server's reload token for a
        reload. The address is None when the TV player can't be read."""
        player_url, timestamp = sts.tv_player(TV['ua'], priority=http.FOREGROUND)
        body = _with_reload_token(tv_player_body(video_id, timestamp), token)
        return self._post('player', body, TV, use_auth=True), player_url

    def player(self, video_id):
        """Returns (player_response, client). Raises InnerTubeError when nothing is playable."""
        cpn = new_cpn()
        api = API
        status = {}
        refused = []
        visitor_refreshed = False
        for client in PLAYER_CLIENTS:
            resp, status = self._player_on(api, video_id, cpn, client)
            if not resp and status.get('status') == 'LOGIN_REQUIRED' and api == API:
                # Usually "Sign in to confirm you're not a bot", which is YouTube judging the
                # connection rather than the request: player requests go out signed out, and
                # signed-out requests from shared or flagged addresses (VPN exits above all) get it
                # from every client. A fresh visitor id doesn't clear it (seen in a VPN user's log,
                # 2026-11-22), and the TV sign-in can't stand in: the other clients reject its token
                # with HTTP 400, and the TV player only offers SABR streams, which only
                # inputstream.sabr plays (see router.Plugin._tv_fallback).
                # What's left is youtubei.googleapis.com, the host the mobile apps use, which has
                # answered bursts www.youtube.com turned away. Whether it also lets a flagged
                # address through is untested, so it's a second chance rather than a cure: ask it
                # again for this client and the rest. Any LOGIN_REQUIRED counts because the reason
                # text is in the viewer's language; for other sign-in walls (age checks) it costs
                # one extra request.
                api = APPS_API
                resp, status = self._player_on(api, video_id, cpn, client)
            candidates = []
            if resp:
                direct = self._direct_media_state(resp, client)
                candidates.append((resp, direct))
                if direct in ('experiment', 'refused') and not visitor_refreshed:
                    visitor_refreshed = True
                    fresh = self._player_with_fresh_visitor(api, video_id, cpn, client)
                    if fresh:
                        candidates.insert(0, (fresh, None))
            for candidate, direct in candidates:
                route = self._media_route(candidate, client, direct)
                if route:
                    if route == 'hls':
                        client = dict(client, **{PREFER_HLS: True})
                    return candidate, client
            if candidates:
                refused.append((candidates[0][0], client))
        if refused:
            # A probe can be wrong for a connection reason of its own. The router tries SABR first;
            # this first refusal stays as the last resort when no SABR route can play either.
            resp, client = refused[0]
            client = dict(client, **{MEDIA_REFUSED: True})
            kodi.log('player: every media probe failed; %s is the last resort' % client['key'])
            return resp, client
        reason = unplayable_reason(status)
        raise InnerTubeError(reason or 'unplayable', bot_check=_is_bot_check(status),
                             members_only=_is_members_only(status))

    def _player_with_fresh_visitor(self, api, video_id, cpn, client):
        """This client's player response under a fresh visitor id, or None when neither the id nor a
        playable response answers. The original response is kept by the caller: when this retry's media
        probes fail, the original's HLS may still be playable."""
        kodi.log('player: %s direct media is untrusted, trying a fresh visitor' % client['key'])
        try:
            visitor = self.visitor_data(refresh=True)
        except InnerTubeError as exc:
            kodi.log('player: no fresh visitor (%s)' % exc)
            visitor = None
        if not visitor:
            return None
        fresh, _ = self._player_on(api, video_id, cpn, client)
        return fresh

    def _media_route(self, resp, client, direct=None):
        """'direct' when this response's adaptive media can play, 'hls' when that media is untrusted but
        its HLS manifest and a segment answer, else None. `direct` is the already-known _direct_media_state
        when the caller probed it while deciding whether to refresh the visitor."""
        if direct is None:
            direct = self._direct_media_state(resp, client)
        if direct == 'experiment':
            kodi.log('player: %s direct streams carry the PO-token experiment' % client['key'])
        elif direct == 'playable':
            return 'direct'
        if self._hls_playable(resp, client):
            kodi.log('player: %s direct media is unusable, playing HLS' % client['key'])
            return 'hls'
        return None

    def _direct_media_state(self, resp, client):
        """'playable', 'refused' (HTTP 403, for which a fresh visitor can help), 'experiment' (refused
        without a PO token even when a probe passes), or 'unusable' for this response's direct media."""
        if in_po_token_experiment(resp):
            return 'experiment'
        return self._media_probe(resp, client)

    def _media_playable(self, resp, client):
        """Whether one mid-stream byte of this response's media comes back."""
        return self._media_probe(resp, client) == 'playable'

    def _media_probe(self, resp, client):
        """Probe one mid-stream byte of this response's media. YouTube can answer a player request with
        direct addresses and then refuse their ranges with HTTP 403 when the connection is required to
        prove itself (first seen against VISIONOS in #1699). ISA only discovers that after playback has
        started, so probe before settling on a client; one byte at the audio's midpoint is enough, and
        stands for the ranges YouTube refuses after the opening buffer. HEAD carries the signed address's
        checks without downloading the track if the range is ignored, and only 206 proves the byte range
        itself was accepted. The probe takes the player's route: direct unless video is sent through the proxy."""
        target = media_probe_target(resp.get('streamingData', {}).get('adaptiveFormats', []))
        if target is None:
            return 'playable'
        fmt, offset = target
        byte_range = 'bytes=%d-%d' % (offset, offset)
        try:
            status, _ = self._media_request(fmt['url'], client, headers={'Range': byte_range})
        except http.HTTPError as exc:
            kodi.log('player: %s itag %s probe gave HTTP %s' % (client['key'], fmt.get('itag'), exc.status))
            return 'refused' if exc.status == 403 else 'unusable'
        if status == 206:
            return 'playable'
        kodi.log('player: %s itag %s probe gave HTTP %s' % (client['key'], fmt.get('itag'), status))
        return 'unusable'

    def _media_request(self, url, client, method='HEAD', headers=None):
        """One short media/manifest request on the route playback will take: through the add-on's relay
        when video is relayed, direct otherwise."""
        request_headers = {'User-Agent': client['ua']}
        request_headers.update(headers or {})
        if relay.enabled():
            return http.request(url, headers=request_headers, method=method, timeout=5, priority=self.priority)
        return http.request_direct(url, headers=request_headers, method=method, timeout=5)

    def _hls_playable(self, resp, client):
        """Whether the response's HLS manifest and a segment of its smallest video variant (and of its
        separate audio, when there is one) answer."""
        url = resp.get('streamingData', {}).get('hlsManifestUrl')
        if not url:
            return False
        playlist = self._hls_read(url, client)
        if playlist is None:
            return False
        variants = hls.variants(playlist, url)
        if variants:
            media_urls = [variants[-1][2]]  # the smallest picture: enough to prove the route, cheap to ask
            audio_url = hls.first_audio(playlist, url)
            if audio_url and audio_url not in media_urls:
                media_urls.append(audio_url)
        else:
            media_urls = [url]
        return all(self._hls_media_playable(media_url, client) for media_url in media_urls)

    def _hls_media_playable(self, url, client):
        """Whether one HLS media playlist names a segment that answers. The probe is a HEAD request:
        HLS plays whole segments, so either 200 or 206 is usable."""
        playlist = self._hls_read(url, client)
        if playlist is None:
            return False
        segment = hls.probe_segment(playlist, url)
        if not segment:
            kodi.log('player: %s HLS probe found no media segment' % client['key'])
            return False
        try:
            status, _ = self._media_request(segment, client)
        except http.HTTPError as exc:
            kodi.log('player: %s HLS segment probe gave HTTP %s' % (client['key'], exc.status))
            return False
        if status in (200, 206):
            return True
        kodi.log('player: %s HLS segment probe gave HTTP %s' % (client['key'], status))
        return False

    def _hls_read(self, url, client):
        """One HLS playlist as text, or None when it doesn't answer as one."""
        try:
            status, body = self._media_request(url, client, method=None)
        except http.HTTPError as exc:
            kodi.log('player: %s HLS playlist probe gave HTTP %s' % (client['key'], exc.status))
            return None
        playlist = body.decode('utf-8', 'replace')
        if status == 200 and playlist.startswith('#EXTM3U'):
            return playlist
        kodi.log('player: %s HLS playlist probe gave HTTP %s' % (client['key'], status))
        return None

    def _player_on(self, api, video_id, cpn, client):
        """One client's player request. (response, None) when it has streams Kodi can play, else
        (None, its playabilityStatus); a failed request reads as a status whose reason is the error."""
        try:
            resp = self._post('player', _player_body(video_id, cpn, client), client, use_auth=False, api=api)
        except InnerTubeError as exc:
            return None, {'reason': str(exc)}
        status = resp.get('playabilityStatus', {})
        data = resp.get('streamingData', {})
        direct = [f for f in data.get('adaptiveFormats', []) if f.get('url')]
        if status.get('status') == 'OK' and (direct or data.get('hlsManifestUrl')):
            kodi.log('player: %s ok (%d direct formats, hls=%s)'
                     % (client['key'], len(direct), bool(data.get('hlsManifestUrl'))))
            return resp, None
        kodi.log('player: %s gave %s (%s)' % (client['key'], status.get('status'), unplayable_reason(status)))
        return None, status


def _player_body(video_id, cpn, client):
    body = {
        'videoId': video_id,
        'cpn': cpn,
        'contentCheckOk': True,
        'racyCheckOk': True,
        'playbackContext': {'contentPlaybackContext': {'html5Preference': 'HTML5_PREF_WANTS'}},
    }
    if client.get('params'):
        body['params'] = client['params']
    return body


def in_po_token_experiment(resp):
    """Whether any direct stream URL carries the experiment whose ranges googlevideo refuses without
    a PO token. The answer is in every format's fexp, a comma-separated experiment list."""
    formats = resp.get('streamingData', {}).get('adaptiveFormats', [])
    return any(PO_TOKEN_EXPERIMENT in _stream_experiments(fmt.get('url')) for fmt in formats)


def _stream_experiments(url):
    if not url:
        return frozenset()
    try:
        values = urllib.parse.parse_qs(urllib.parse.urlsplit(url).query).get('fexp', [])
    except (AttributeError, TypeError, ValueError):
        return frozenset()
    return frozenset(experiment for value in values for experiment in value.split(','))


def media_probe_target(formats):
    """(format, byte offset) for a one-byte playback probe: the middle of the smallest audio format with a
    direct address and a known length, or of the smallest such format at all. None when nothing can be
    ranged, as with a live stream's formats."""
    def length(fmt):
        try:
            return int(fmt.get('contentLength') or 0)
        except (TypeError, ValueError):
            return 0

    ranged = [f for f in formats if f.get('url') and length(f) > 0]
    if not ranged:
        return None
    audio = [f for f in ranged if f.get('mimeType', '').startswith('audio/')]
    fmt = min(audio or ranged, key=length)
    return fmt, length(fmt) // 2


def unplayable_reason(status):
    """YouTube's reason a player response has no streams, as plain text."""
    subreason = status.get('errorScreen', {}).get('playerErrorMessageRenderer', {}).get('subreason')
    return status.get('reason') or text(subreason) or status.get('status')


def _is_bot_check(status):
    """YouTube's "Sign in to confirm you're not a bot" refusal. Only recognised in languages where
    the reason says "bot" (English, German, ...); elsewhere the viewer just sees YouTube's reason."""
    return status.get('status') == 'LOGIN_REQUIRED' and 'bot' in (status.get('reason') or '').lower()


def _is_members_only(status):
    """A video for a channel's members ("Join this channel to get access to members-only content..."). Being a
    member doesn't help here: player requests go out signed out, and the clients that give playable streams refuse
    the TV sign-in (probed 2026-12-10, #1668). The TV player, which takes it, offers only SABR streams, played
    through inputstream.sabr when it solves their n (see router.Plugin._tv_fallback). Nothing but the reason
    marks it, so it's recognised by its word for members in the languages below; elsewhere the viewer sees
    YouTube's reason."""
    reason = (status.get('reason') or '').lower()
    return status.get('status') == 'UNPLAYABLE' and any(word in reason for word in MEMBER_WORDS)


def selected_channel_handle(resp):
    """The selected identity's channel handle in an account switcher answer (account/accounts_list), or None when
    it has no channel."""
    for node in walk_dicts(resp):
        item = node.get('accountItem') or node.get('accountItemRenderer')
        if isinstance(item, dict) and item.get('isSelected') and item.get('hasChannel', True):
            handle = text(item.get('channelHandle'))
            return handle if handle.startswith('@') else None
    return None


def clip_range(params):
    """(start, end) in seconds of a clip, from the params of the watch endpoint its address resolves to: field 50
    holds the clip, its fields 2 and 3 the start and end in milliseconds (then its id, title and description).
    None when they aren't there."""
    try:
        clip = next((value for number, value in protobuf_fields(_urlsafe_b64(params)) if number == 50), None)
        times = {number: value for number, value in protobuf_fields(clip or b'') if number in (2, 3)}
    except (ValueError, IndexError):
        return None
    if not isinstance(times.get(2), int) or not isinstance(times.get(3), int) or times[3] <= times[2]:
        return None
    return times[2] / 1000.0, times[3] / 1000.0


def _urlsafe_b64(value):
    return base64.urlsafe_b64decode(value + '=' * (-len(value) % 4))


def protobuf_fields(data):
    """(field number, value) of a protobuf message's varint and length-delimited fields, in order: an int for a
    varint, bytes otherwise. Raises ValueError on any other wire type."""
    at = 0
    while at < len(data):
        key, at = _varint(data, at)
        number, wire = key >> 3, key & 7
        if wire == 0:
            value, at = _varint(data, at)
        elif wire == 2:
            length, at = _varint(data, at)
            value, at = data[at:at + length], at + length
        else:
            raise ValueError('protobuf wire type %d' % wire)
        yield number, value


def _varint(data, at):
    """(value, position after it) of the varint at `at`."""
    value = shift = 0
    while True:
        byte = data[at]
        at += 1
        value |= (byte & 0x7f) << shift
        shift += 7
        if byte < 0x80:
            return value, at


def new_cpn():
    """A client playback nonce: the random id a player request and its stats reports share."""
    return ''.join(random.choice(CPN_CHARS) for _ in range(16))


def tv_player_body(video_id, timestamp=None):
    """The TV player request's body for playing: with the TV player's signatureTimestamp when it's known (see
    sts), without which YouTube's stream addresses are refused whatever their n becomes."""
    body = _player_body(video_id, new_cpn(), TV)
    if timestamp:
        body['playbackContext']['contentPlaybackContext']['signatureTimestamp'] = timestamp
    return body


def _with_reload_token(body, token):
    """A player request's body with the SABR server's reload token, when it sent one."""
    if token:
        body['playbackContext']['reloadPlaybackContext'] = {'reloadPlaybackParams': {'token': token}}
    return body


def tracking_body(video_id, timestamp=None):
    """The history player request's body: with the TV player's signatureTimestamp when it's known (see sts)."""
    body = {'videoId': video_id, 'contentCheckOk': True, 'racyCheckOk': True}
    if timestamp:
        body['playbackContext'] = {'contentPlaybackContext': {'signatureTimestamp': timestamp}}
    return body


def _thumb(endpoint):
    thumbs = endpoint.get('thumbnail', {}).get('thumbnails', [])
    if thumbs:
        return thumbs[-1].get('url', '')
    return 'https://i.ytimg.com/vi/%s/oar2.jpg' % endpoint.get('videoId')

