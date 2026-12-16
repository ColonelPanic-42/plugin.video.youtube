"""Clips (youtube.com/clip/<id>, see clips.py and router.Plugin.clip)."""
import json

import pytest
import xbmcaddon
import xbmcgui
import xbmcplugin

from resources.lib.youtube import clips, http, innertube, router


@pytest.fixture(autouse=True)
def no_clip_end_requested():
    xbmcgui.Window(10000).clearProperty(clips.END_PROPERTY)
    yield
    xbmcgui.Window(10000).clearProperty(clips.END_PROPERTY)


# The watch endpoint's params YouTube gave for the clip in Cast Kodi's tests (15 seconds, from 5:00:25.741).
PARAMS = ('kgO5AQokVWdreEkwS3NkT1pBLVBxM3RVanVjYWliOGIxdGJpeExNWGh6EI2azAgYpY_NCCIN4pyC77iPIHp5dzAwMCp4MTUgc2Vjb25k'
          'cyDCtyBDbGlwcGVkIGJ5IERhbmllbCBKZW5zZW4gwrcgT3JpZ2luYWwgdmlkZW8gIklFTSBSaW8gMjAyMyAgLSBTZW1pIEZpbmFscyAt'
          'IEZVTEwgU0hPVyIgYnkgRVNMIENvdW50ZXItU3RyaWtl')


def test_a_clips_start_and_end_come_from_its_params():
    assert innertube.clip_range(PARAMS) == (18025.741, 18040.741)


def test_params_without_a_clip_give_none():
    for params in ('', 'EgIQAQ==', 'not base64!', 'kgMA'):
        assert innertube.clip_range(params) is None


def test_the_clip_is_resolved_from_its_address(monkeypatch):
    sent = []

    def request_json(url, data=None, headers=None, **kwargs):
        if 'navigation/resolve_url' not in url:
            return {}  # the visitor id asked for first
        sent.append(json.loads(data)['url'])
        return {'endpoint': {'watchEndpoint': {'videoId': '5C85S-RBm_I', 'params': PARAMS}}}
    monkeypatch.setattr(http, 'request_json', request_json)
    assert innertube.InnerTube().clip('UgkxI0KsdOZA') == ('5C85S-RBm_I', 18025.741, 18040.741)
    assert sent == ['https://www.youtube.com/clip/UgkxI0KsdOZA']


class ClipApi:
    def __init__(self, found):
        self.found = found

    def clip(self, clip_id):
        return self.found


def test_the_clip_route_plays_its_video_from_the_start_and_asks_to_stop_at_the_end(monkeypatch):
    played = []
    monkeypatch.setattr(router.Plugin, 'play', lambda self: played.append(dict(self.params)))
    plugin = router.Plugin([router.BASE_URL + 'clip/', '1', '?id=Ugkx&incognito=1'])
    plugin.api = ClipApi(('5C85S-RBm_I', 18025.741, 18040.741))
    plugin.clip()
    assert played == [{'id': 'Ugkx', 'incognito': '1', 'v': '5C85S-RBm_I', 't': '18025.741'}]
    assert json.loads(xbmcgui.Window(10000).getProperty(clips.END_PROPERTY)) == {'v': '5C85S-RBm_I', 'end': 18040.741}


def test_an_external_default_player_is_given_the_clip_address(monkeypatch):
    """yt-dlp's YouTube clip extractor carries the clip's start and end; a plain watch URL drops them."""
    monkeypatch.setitem(xbmcaddon.SETTINGS, 'external_default', True)
    xbmcplugin.RESOLVED.clear()

    class NoApi:
        def clip(self, clip_id):
            raise AssertionError('the add-on resolved a clip its external player can resolve itself')
    plugin = router.Plugin([router.BASE_URL + 'clip/', '1', '?id=UgkxI0KsdOZA'])
    plugin.api = NoApi()
    plugin.clip()
    succeeded, li = xbmcplugin.RESOLVED[-1]
    assert succeeded and li.path == 'https://www.youtube.com/clip/UgkxI0KsdOZA'
    assert xbmcgui.Window(10000).getProperty(clips.END_PROPERTY) == ''


def test_a_clip_that_cant_be_found_says_so(monkeypatch):
    xbmcplugin.RESOLVED.clear()
    plugin = router.Plugin([router.BASE_URL + 'clip/', '1', '?id=Ugkx'])
    plugin.api = ClipApi(None)
    plugin.clip()
    assert xbmcplugin.RESOLVED[-1][0] is False


def test_playback_is_stopped_once_at_the_clips_end(monkeypatch):
    import xbmc
    watcher = clips.ClipEnd()
    times = iter([18030.0, 18040.2, 18040.9])
    stopped = []
    monkeypatch.setattr(watcher, 'getTime', lambda: next(times), raising=False)
    monkeypatch.setattr(watcher, 'stop', lambda: stopped.append(True), raising=False)
    monkeypatch.setattr(xbmc.Monitor, 'waitForAbort', lambda self, timeout=0: False)
    wanted = {'v': '5C85S-RBm_I', 'end': 18040.741}
    watcher.playing = wanted
    watcher._watch(wanted)
    assert stopped == [True] and watcher.playing is None


def test_the_clip_end_follows_inputstream_sabr_playback(monkeypatch):
    """inputstream.sabr plays an opaque GoogleVideo address; Kodi's original play URL still names the video."""
    import xbmc
    sabr = 'https://rr2---sn-x.googlevideo.com/videoplayback?id=o-AHiIg312sZvE8Q&sabr=1'
    monkeypatch.setattr(xbmc.Player, 'PLAYING', sabr)
    monkeypatch.setitem(xbmc.INFO_LABELS, 'Player.Filenameandpath',
                        'plugin://plugin.video.youtube/play/?v=5C85S-RBm_I&t=18025.741')
    threads = []

    class Thread:
        def __init__(self, target, args, **kwargs):
            threads.append((target, args))

        def start(self):
            pass
    monkeypatch.setattr(clips.threading, 'Thread', Thread)
    clips.request_end('5C85S-RBm_I', 18040.741)
    watcher = clips.ClipEnd()
    watcher.onAVStarted()
    assert watcher.playing == {'v': '5C85S-RBm_I', 'end': 18040.741} and len(threads) == 1


def test_seeking_past_the_end_releases_the_clip_until_seeked_back(monkeypatch):
    watcher = clips.ClipEnd()
    wanted = {'v': '5C85S-RBm_I', 'end': 18040.741}
    watcher.playing = wanted
    monkeypatch.setattr(watcher, 'getTime', lambda: 18041.0, raising=False)
    assert watcher.reached(wanted['end'])  # natural playback reaching the end still stops there
    watcher.onPlayBackSeek(18042 * 1000, 0)
    assert not watcher.reached(wanted['end'])
    watcher.onPlayBackSeek(18030 * 1000, 0)
    assert watcher.reached(wanted['end'])
