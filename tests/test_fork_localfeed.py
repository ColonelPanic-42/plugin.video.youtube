"""Fork-only local-feed filtering regression tests."""
import xbmcaddon
from test_localfeed import follow_and_keep


def test_the_tv_feed_hides_shorts_when_kodi_does(monkeypatch):
    from resources.lib.youtube.tv import window
    follow_and_keep(monkeypatch)
    monkeypatch.setitem(xbmcaddon.SETTINGS, 'hide_shorts', True)
    rows = window.TVWindow()._local_feed_rows()
    assert [i['id'] for row in rows for i in row.items] == ['a2xxxxxxxxx', 'b1xxxxxxxxx']
