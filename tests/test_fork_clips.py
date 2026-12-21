"""Fork-only clip playback regression tests."""
import pytest
import xbmc
import xbmcaddon
import xbmcgui
import xbmcplugin

from resources.lib.youtube import clips, router


@pytest.fixture(autouse=True)
def no_clip_end_requested():
    xbmcgui.Window(10000).clearProperty(clips.END_PROPERTY)
    yield
    xbmcgui.Window(10000).clearProperty(clips.END_PROPERTY)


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


def test_the_clip_end_follows_inputstream_sabr_playback(monkeypatch):
    """inputstream.sabr plays an opaque GoogleVideo address; Kodi's original play URL still names the video."""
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
