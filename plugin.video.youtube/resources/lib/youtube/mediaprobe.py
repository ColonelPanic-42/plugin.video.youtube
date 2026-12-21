# SPDX-License-Identifier: GPL-3.0-only
# Copyright (C) 2026 plugin.video.youtube
"""Fork-specific direct-media probe policy, short media probes and client annotations.

InnerTube supplies the player response, client user agent and request priority; this module owns the
fork's probe policy outside upstream's API client."""
import urllib.parse

from . import hlsfallback, http, kodi, relay

# YouTube experiment whose direct GoogleVideo URLs are refused without a PO token. YouTube assigns it
# per visitor data, so a fresh visitor usually rolls out of it; HLS is reported to stay playable.
PO_TOKEN_EXPERIMENT = '52227522'
# Client annotations player() adds for the router: use HLS because the direct media is untrusted, and
# every client's media probe failed so the app client's own SABR or the signed-in TV fallback comes first.
PREFER_HLS = 'prefer_hls'
MEDIA_REFUSED = 'media_refused'


def request(url, client, priority, method='HEAD', headers=None):
    """One short media/manifest request on the route playback will take: through the add-on's relay
    when video is relayed, direct otherwise."""
    request_headers = {'User-Agent': client['ua']}
    request_headers.update(headers or {})
    if relay.enabled():
        return http.request(url, headers=request_headers, method=method, timeout=5, priority=priority)
    return http.request_direct(url, headers=request_headers, method=method, timeout=5)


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


def media_route(resp, client, priority, direct=None):
    """'direct' when this response's adaptive media can play, 'hls' when that media is untrusted but
    its HLS manifest and a segment answer, else None. `direct` is the already-known direct_media_state
    when the caller probed it while deciding whether to refresh the visitor."""
    if direct is None:
        direct = direct_media_state(resp, client, priority)
    if direct == 'experiment':
        kodi.log('player: %s direct streams carry the PO-token experiment' % client['key'])
    elif direct == 'playable':
        return 'direct'
    if hls_playable(resp, client, priority):
        kodi.log('player: %s direct media is unusable, playing HLS' % client['key'])
        return 'hls'
    return None


def direct_media_state(resp, client, priority):
    """'playable', 'refused' (HTTP 403, for which a fresh visitor can help), 'experiment' (refused
    without a PO token even when a probe passes), or 'unusable' for this response's direct media."""
    if in_po_token_experiment(resp):
        return 'experiment'
    return media_probe(resp, client, priority)


def media_probe(resp, client, priority):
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
        status, _ = request(fmt['url'], client, priority, headers={'Range': byte_range})
    except http.HTTPError as exc:
        kodi.log('player: %s itag %s probe gave HTTP %s' % (client['key'], fmt.get('itag'), exc.status))
        return 'refused' if exc.status == 403 else 'unusable'
    if status == 206:
        return 'playable'
    kodi.log('player: %s itag %s probe gave HTTP %s' % (client['key'], fmt.get('itag'), status))
    return 'unusable'


def hls_playable(resp, client, priority):
    """Whether the response's HLS manifest and a segment of its smallest video variant (and of its
    separate audio, when there is one) answer."""
    url = resp.get('streamingData', {}).get('hlsManifestUrl')
    if not url:
        return False
    playlist = hls_read(url, client, priority)
    if playlist is None:
        return False
    media_urls = hlsfallback.media_playlists(playlist, url)
    return all(hls_media_playable(media_url, client, priority) for media_url in media_urls)


def hls_media_playable(url, client, priority):
    """Whether one HLS media playlist names a segment that answers. The probe is a HEAD request:
    HLS plays whole segments, so either 200 or 206 is usable."""
    playlist = hls_read(url, client, priority)
    if playlist is None:
        return False
    segment = hlsfallback.probe_segment(playlist, url)
    if not segment:
        kodi.log('player: %s HLS probe found no media segment' % client['key'])
        return False
    try:
        status, _ = request(segment, client, priority)
    except http.HTTPError as exc:
        kodi.log('player: %s HLS segment probe gave HTTP %s' % (client['key'], exc.status))
        return False
    if status in (200, 206):
        return True
    kodi.log('player: %s HLS segment probe gave HTTP %s' % (client['key'], status))
    return False


def hls_read(url, client, priority):
    """One HLS playlist as text, or None when it doesn't answer as one."""
    try:
        status, body = request(url, client, priority, method=None)
    except http.HTTPError as exc:
        kodi.log('player: %s HLS playlist probe gave HTTP %s' % (client['key'], exc.status))
        return None
    playlist = body.decode('utf-8', 'replace')
    if status == 200 and playlist.startswith('#EXTM3U'):
        return playlist
    kodi.log('player: %s HLS playlist probe gave HTTP %s' % (client['key'], status))
    return None
