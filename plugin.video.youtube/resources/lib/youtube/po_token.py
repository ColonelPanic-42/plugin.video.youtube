# SPDX-License-Identifier: GPL-3.0-only
# Copyright (C) 2026 plugin.video.youtube
"""Optional TVHTML5 proof-of-origin (PO) tokens from a TypeType-Token service.

YouTube can ask the signed-in TV player's SABR stream for a PO token, an attestation inputstream.sabr does not
generate. The TV player does not use the video- or visitor-bound WebPO tokens bgutil-ytdlp-pot-provider mints:
its token is minted for the TV app's living-room token id, and the player request must carry that id, the token
and the same visitor id. TypeType-Token's /tv-token endpoint mints those outside Kodi in a real browser session.

The service is queried directly, not through the add-on's Google request broker: it is the viewer's own network
infrastructure, often plain HTTP on a LAN, and failure here must never make playback worse than having no token
service configured.
"""
import json
import urllib.parse
from http.client import HTTPException

from . import http, kodi

SETTING = 'po_token_service'
ENDPOINT = '/tv-token'
TIMEOUT = 10
# Internal player-response keys carrying the token session and client identity the response was authorized with.
# They let playback hand the same token/client to inputstream.sabr without minting a second, mismatched one.
RESPONSE_SESSION = '_po_token_session'
RESPONSE_CLIENT = '_po_token_client'


def endpoint():
    """The configured service's /tv-token address; None when disabled or unusable. A host without a scheme is
    read as HTTP, and either the service's base address or its /tv-token address is accepted."""
    raw = kodi.setting(SETTING).strip()
    if not raw:
        return None
    if '://' not in raw:
        raw = 'http://' + raw
    try:
        parts = urllib.parse.urlsplit(raw)
    except ValueError:
        parts = None
    if parts is None or parts.scheme not in ('http', 'https') or not parts.netloc:
        kodi.log('PO token service address %r is not usable' % raw)
        return None
    path = parts.path.rstrip('/')
    if not path.endswith(ENDPOINT):
        path += ENDPOINT
    return urllib.parse.urlunsplit((parts.scheme, parts.netloc, path, '', ''))


def session(video_id):
    """The service's TV token session, or None. The token is not video-bound; `video_id` only keeps log lines
    specific. Asking is synchronous but strictly best-effort: an absent, unreachable or broken service leaves
    playback as it was without one."""
    url = endpoint()
    if not url:
        return None
    try:
        _, body = http.send(url, headers={'Accept': 'application/json'}, timeout=TIMEOUT, use_proxy=False)
        answer = json.loads(body.decode('utf-8')) if body else {}
    except (http.HTTPError, HTTPException, EOFError, OSError, ValueError, TypeError) as exc:
        kodi.log('PO token service failed for %s: %s' % (video_id, exc))
        return None
    if isinstance(answer, dict):
        token = answer.get('poToken')
        visitor = answer.get('visitorData')
        living_room = answer.get('livingRoomPoTokenId')
        if all(isinstance(value, str) and value for value in (token, visitor, living_room)):
            kodi.log('PO token service answered for %s' % video_id)
            return {'token': token, 'visitor_data': visitor, 'living_room_id': living_room}
    kodi.log('PO token service gave no usable TV token for %s' % video_id)
    return None


def attach(resp, token_session, client):
    """Mark a player response with the token session and client identity it was authorized with."""
    resp[RESPONSE_SESSION] = token_session
    resp[RESPONSE_CLIENT] = client


def embedded(resp):
    """(token session, client) embedded in a player response by attach; (None, None) when absent."""
    return resp.get(RESPONSE_SESSION), resp.get(RESPONSE_CLIENT)


def embedded_token(resp):
    """The PO token a player response was authorized with, or None."""
    token_session = resp.get(RESPONSE_SESSION)
    return token_session.get('token') if token_session else None
