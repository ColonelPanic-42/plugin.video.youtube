"""Fork-only incognito autoplay tests."""
import pytest
import xbmc
from test_autoplay import recording_playlist

from resources.lib.youtube import autoplay


@pytest.fixture(autouse=True)
def no_private_playback_state():
    autoplay._private.clear()
    yield
    autoplay._private.clear()


def test_an_incognito_playlist_queues_its_up_next_incognito(monkeypatch):
    added = recording_playlist(monkeypatch)
    monkeypatch.setattr(autoplay, 'playlist_place', lambda: (2, 3))
    monkeypatch.setattr(autoplay, 'up_next', lambda video_id: ('upnextxxxxx', None))
    autoplay.remember('playingxxxx', incognito=True)
    autoplay._queue('playingxxxx')
    assert added == ['plugin://plugin.video.youtube/play/?v=upnextxxxxx&incognito=1']


def test_an_incognito_standalone_video_plays_its_up_next_incognito(monkeypatch):
    added = recording_playlist(monkeypatch)
    monkeypatch.setattr(xbmc.Player, 'play', lambda self, item=None, *args, **kwargs: None, raising=False)
    monkeypatch.setattr(autoplay, 'up_next', lambda video_id: ('upnextxxxxx', None))
    monkeypatch.setattr(autoplay.related, 'nothing_follows', lambda: True)
    autoplay.remember('playingxxxx', incognito=True)
    autoplay._play_when_quiet('playingxxxx')
    assert added == ['plugin://plugin.video.youtube/play/?v=upnextxxxxx&incognito=1']
