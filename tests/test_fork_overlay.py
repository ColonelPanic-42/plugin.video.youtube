"""Fork-only playback identity, incognito and playback-ending tests."""
import pytest
import xbmc
import xbmcgui
from test_overlay import home

from resources.lib.youtube import overlay


@pytest.fixture(autouse=True)
def nothing_playing(monkeypatch):
    monkeypatch.setattr(xbmc.Player, 'PLAYING', '')
    for key in (overlay.VIDEO_PROPERTY, overlay.PENDING_PROPERTY, overlay.LIVE_PROPERTY, overlay.LIKE_PROPERTY,
                overlay.FACT_PROPERTY % 'views'):
        xbmcgui.Window(10000).clearProperty(key)


def test_the_service_passes_on_whether_the_video_plays_incognito(monkeypatch):
    seen = []
    player = overlay.NowPlaying(started=lambda video_id, incognito: seen.append((video_id, incognito)))
    monkeypatch.setattr(xbmc.Player, 'PLAYING', 'http://127.0.0.1:61152/mpd/abcdefghijk.mpd')
    overlay.expect('abcdefghijk', 'http://127.0.0.1:61152/mpd/abcdefghijk.mpd',
                   facts={'views': '1,234'}, incognito=True)
    player.onAVStarted()
    assert seen == [('abcdefghijk', True)]
    assert home(overlay.FACT_PROPERTY % 'views') == '1,234'


def test_the_service_reports_the_add_ons_video_playing_to_the_end(monkeypatch):
    """A signed-out standalone video publishes no history claim, but autoplay still needs its natural ending."""
    ended = []
    player = overlay.NowPlaying(ended=ended.append)
    overlay.expect('abcdefghijk', 'http://127.0.0.1:61152/mpd/abcdefghijk.mpd')
    monkeypatch.setattr(xbmc.Player, 'PLAYING', 'http://127.0.0.1:61152/mpd/abcdefghijk.mpd')
    player.onAVStarted()
    player.onPlayBackStopped()
    assert ended == []
    overlay.expect('abcdefghijk', 'http://127.0.0.1:61152/mpd/abcdefghijk.mpd')
    player.onAVStarted()
    player.onPlayBackEnded()
    assert ended == ['abcdefghijk'] and not home(overlay.VIDEO_PROPERTY)
    player.onPlayBackEnded()  # nothing of the add-on's playing anymore
    assert ended == ['abcdefghijk']


@pytest.mark.parametrize('sabr', [False, True])
def test_streams_starting_again_keep_the_video_name(monkeypatch, sabr):
    """A seek can restart the same streams without a new plugin resolution; ending must still reach autoplay."""
    ended = []
    player = overlay.NowPlaying(ended=ended.append)
    path = ('https://rr2---sn-x.googlevideo.com/videoplayback?id=o-AHiIg312sZvE8Q&sabr=1' if sabr
            else 'http://127.0.0.1:61152/mpd/abcdefghijk.mpd')
    if sabr:
        monkeypatch.setitem(xbmc.INFO_LABELS, 'Player.Filenameandpath',
                            'plugin://plugin.video.youtube/play/?v=abcdefghijk')
    overlay.expect('abcdefghijk', path)
    monkeypatch.setattr(xbmc.Player, 'PLAYING', path)
    player.onAVStarted()
    player.onAVStarted()  # the same streams starting again, with nothing new pending
    assert home(overlay.VIDEO_PROPERTY) == 'abcdefghijk'
    player.onPlayBackEnded()
    assert ended == ['abcdefghijk']
