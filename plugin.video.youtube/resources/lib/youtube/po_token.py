# SPDX-License-Identifier: GPL-3.0-only
# Copyright (C) 2026 plugin.video.youtube
"""Optional proof-of-origin (PO) tokens from a bgutil-ytdlp-pot-provider service.

YouTube can ask a SABR stream for a PO token, an attestation inputstream.sabr does not generate. The bgutil
service generates BotGuard (WebPO) tokens outside Kodi and exposes them over a small HTTP API. These tokens are
for the web-family clients only: Android and iOS attest through different platform machinery.

The service is queried directly, not through the add-on's Google request broker: it is the viewer's own
network infrastructure, often plain HTTP on a LAN, and failure here must never make playback worse than having
no token service configured.
"""
import json
import urllib.parse
from http.client import HTTPException

from . import http, kodi

SETTING = 'po_token_service'
ENDPOINT = '/get_pot'
TIMEOUT = 10
# yt_dlp.extractor.youtube.pot.utils.WEBPO_CLIENTS: BotGuard/WebPO applies to these web-family clients.
WEBPO_CLIENTS = {
    'WEB',
    'MWEB',
    'TVHTML5',
    'WEB_EMBEDDED_PLAYER',
    'WEB_CREATOR',
    'WEB_REMIX',
    'TVHTML5_SIMPLY',
    'TVHTML5_SIMPLY_EMBEDDED_PLAYER',
}


def endpoint():
    """The configured service's get_pot address; None when disabled or unusable. A host without a scheme is
    read as HTTP, and either the service's base address or its /get_pot address is accepted."""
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


def _context(resp, client):
    """The InnerTube client context bgutil expects, with the player response's visitor id when it has one."""
    context = dict(client.get('context') or {})
    if client.get('ua'):
        context.setdefault('userAgent', client['ua'])
    visitor = resp.get('responseContext', {}).get('visitorData')
    if visitor:
        context.setdefault('visitorData', visitor)
    return context


def token(resp, client):
    """A PO token for this player response's video and web-family client, or None. Asking is synchronous but
    strictly best-effort: an absent, unreachable or broken service only leaves playback as it was without one."""
    if not client or (client.get('context') or {}).get('clientName') not in WEBPO_CLIENTS:
        return None
    video_id = resp.get('videoDetails', {}).get('videoId')
    url = endpoint()
    if not (video_id and url):
        return None
    payload = {
        'content_binding': video_id,
        'innertube_context': {'client': _context(resp, client)},
    }
    try:
        _, body = http.send(url, data=json.dumps(payload).encode('utf-8'),
                            headers={'Content-Type': 'application/json'}, method='POST', timeout=TIMEOUT,
                            use_proxy=False)
        answer = json.loads(body.decode('utf-8')) if body else {}
    except (http.HTTPError, HTTPException, EOFError, OSError, ValueError, TypeError) as exc:
        kodi.log('PO token service failed for %s: %s' % (video_id, exc))
        return None
    token = answer.get('poToken') if isinstance(answer, dict) else None
    if isinstance(token, str) and token:
        kodi.log('PO token service answered for %s' % video_id)
        return token
    kodi.log('PO token service gave no token for %s' % video_id)
    return None
