# SPDX-License-Identifier: GPL-3.0-only
# Copyright (C) 2026 plugin.video.youtube
"""Fork-specific playback fallback policy.

The router keeps upstream's normal playback resolution. This module carries the fallback decisions needed
when YouTube refuses direct media, plus the Kodi 20 inputstream annotations those fallbacks need."""
import xbmcgui

from . import hls, hlsfallback, http, kodi, proxy, relay
from .innertube import TV
from .mediaprobe import MEDIA_REFUSED, PREFER_HLS

ISA = 'inputstream.adaptive'
FFMPEGDIRECT = 'inputstream.ffmpegdirect'
HLS_MIME = 'application/vnd.apple.mpegurl'
MANIFEST_TYPES = {'application/dash+xml': 'mpd', HLS_MIME: 'hls'}


def ffmpegdirect_item(path, mime):
    """The manifest ListItem inputstream.ffmpegdirect plays. It handles the demuxed fallback HLS whose packed-audio
    renditions inputstream.adaptive leaves silent."""
    li = xbmcgui.ListItem(path=path, offscreen=True)
    li.setMimeType(mime)
    li.setContentLookup(False)
    li.setProperty('inputstream', FFMPEGDIRECT)
    li.setProperty(FFMPEGDIRECT + '.manifest_type', MANIFEST_TYPES[mime])
    return li


def prefers_hls(client):
    """Whether this client annotation marks its direct media as untrusted, so HLS should be selected first."""
    return bool(client.get(PREFER_HLS))


class FallbackPlayback:
    """Playback fallback decisions tightly bound to one Plugin instance, with router-owned UI helpers injected."""

    __slots__ = ('plugin', 'select_quality', 'quality_label', 'relayed', 'is_live', 'demuxed_hls')

    def __init__(self, plugin, select_quality, quality_label, relayed, is_live, demuxed_hls):
        self.plugin = plugin
        self.select_quality = select_quality
        self.quality_label = quality_label
        self.relayed = relayed
        self.is_live = is_live
        self.demuxed_hls = demuxed_hls

    def sabr_route(self, video_id, resp, client, player_url):
        """(response, client, player URL, SABR ListItem) after trying the fork's media-refusal and SABR
        candidates. The item is None when no SABR route is wanted or usable."""
        plugin = self.plugin
        refused = None
        li = None
        if client.get(MEDIA_REFUSED):
            # The app clients' SABR sessions can stay unprotected when their direct URLs are refused;
            # try them before the signed-in TV player, whose SABR session can ask for a PO token.
            initial_live = self.is_live(resp)
            if plugin._can_play_sabr(initial_live):
                sabr_resp, sabr_client = plugin._sabr_response(video_id, resp, client, initial_live)
                li = plugin._sabr_item(video_id, sabr_resp, sabr_client)
                if li is not None:
                    resp, client = sabr_resp, sabr_client
            if li is None:
                tv_resp, tv_player_url = plugin._tv_fallback(video_id)
                if tv_resp is not None:
                    refused = (resp, client)
                    resp, player_url = tv_resp, tv_player_url
                    client = TV
        live = self.is_live(resp)
        # The TV player's streams play only through inputstream.sabr, whatever the SABR playback setting.
        sabr_wanted = player_url is not None or plugin._wants_sabr(live)
        candidates = []
        if li is None and sabr_wanted:
            if client is not TV:
                candidates.append(plugin._sabr_response(video_id, resp, client, live))
            if not candidates or candidates[0][0] is not resp:
                candidates.append((resp, client))
            for candidate_resp, candidate_client in candidates:
                li = plugin._sabr_item(video_id, candidate_resp, candidate_client, player_url)
                if li is not None:
                    resp, client = candidate_resp, candidate_client
                    break
        if li is None and live and client is not TV:
            hls_candidates = [candidate for candidate in candidates
                              if candidate[0].get('streamingData', {}).get('hlsManifestUrl')]
            if hls_candidates:
                resp, client = next((candidate for candidate in hls_candidates if not self.demuxed_hls(candidate[0])),
                                    hls_candidates[0])
            resp, client = plugin._muxed_live(video_id, resp, client)
        if li is None and refused is not None:
            kodi.log('the TV player streams are unusable for %s; trying the refused app streams' % video_id)
            resp, client = refused
            player_url = None
        return resp, client, player_url, li

    def _hls_playlist(self, url, ua):
        """The playlist on the player route: direct when video is not relayed, even when the add-on's
        network proxy is configured for its API and metadata requests."""
        if proxy.configured() is None or relay.enabled():
            return self.plugin._hls_playlist(url, ua)
        try:
            _, body = http.request_direct(url, headers={'User-Agent': ua})
        except http.HTTPError as exc:
            kodi.log('no HLS playlist: %s' % exc)
            return ''
        return body.decode('utf-8', 'replace')

    def _stream_source(self, video_id, resp, ua, live):
        """The router's stream source, except HLS comes first when direct media is already known untrusted."""
        hls_url = resp.get('streamingData', {}).get('hlsManifestUrl')
        if hls_url:
            return self.hls_source(video_id, hls_url, ua), HLS_MIME
        return self.plugin._stream_source(video_id, resp, ua, live)

    def _audio_source(self, video_id, resp, ua, live):
        """Audio-only playback for direct media already known untrusted: HLS, not a DASH manifest of bad URLs."""
        return self._stream_source(video_id, resp, ua, live)

    def _chosen_source(self, video_id, resp, ua, live):
        """The viewer's chosen HLS variant when direct media is already known untrusted."""
        plugin = self.plugin
        url = resp.get('streamingData', {}).get('hlsManifestUrl')
        playlist = self._hls_playlist(url, ua)
        if playlist:
            playlist = hlsfallback.preferred_audio(playlist, url,
                                                   audio_pref=kodi.setting('audio_track') or 'original',
                                                   ui_lang=plugin.api.hl)
        options = hls.variants(playlist, url) if playlist else []
        if options:
            index = self.select_quality([self.quality_label(height, fps, bitrate=rate)
                                         for height, fps, _, rate in options])
            if index < 0:
                return False, None
            path = plugin._serve_hls(video_id, hlsfallback.keep_variant(playlist, url, options[index][2]), url)
            if path:
                return path, HLS_MIME
        return self._stream_source(video_id, resp, ua, live)

    def hls_source(self, video_id, url, ua):
        """Where fallback HLS should play from: a local copy within Maximum quality and with only the preferred
        audio rendition per group when the service is up, else YouTube's master playlist itself."""
        plugin = self.plugin
        playlist = self._hls_playlist(url, ua)
        if playlist:
            playlist = hlsfallback.preferred_audio(playlist, url, audio_pref=kodi.setting('audio_track') or 'original',
                                                   ui_lang=plugin.api.hl)
            playlist = hlsfallback.cap_variants(playlist, url, kodi.setting_int('max_quality'))
            path = plugin._serve_hls(video_id, playlist, url)
            if path:
                return path
        return self.relayed(url, video_id)
