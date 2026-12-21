"""Fork-only TV-interface fact regression tests."""
from test_tv import video

from resources.lib.youtube.tv import items


def test_window_adds_watch_page_facts_after_a_tile_is_shown(monkeypatch):
    from resources.lib.youtube.tv import window

    win = window.TVWindow()
    win._banners_soon = lambda: None
    known = {'s': '1.2M subscribers', 'l': '4567', 't': '3 days ago', 'p': '2026-12-17'}
    win.descriptions.get = lambda video_id: known
    monkeypatch.setattr(window.describe, 'fetch_all', lambda video_ids, store: None)
    item = video('1')
    li = items.video_tile(item, None, 80)
    assert not li.getProperty('likes')
    win._describe([('1', item, li)])
    assert li.getProperty('likes') == '4,567' and li.getProperty('subscribers') == '1.2M subscribers'
    assert li.getProperty('upload_date') == '2026-12-17'
