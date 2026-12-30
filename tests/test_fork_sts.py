"""Fork-specific TV player cache behavior."""
from test_sts import TCL_SCRIPT, TV_PAGE, pages

from resources.lib.youtube import sts


def test_the_tv_player_cache_is_per_user_agent(monkeypatch):
    asked = pages(monkeypatch, TV_PAGE, TCL_SCRIPT, TV_PAGE, TCL_SCRIPT)
    assert sts.tv_player('Cobalt TV UA')[1] == 20788001
    assert sts.tv_player('Smart TV UA')[1] == 20788001
    assert [ua for _, ua in asked] == ['Cobalt TV UA', 'Cobalt TV UA', 'Smart TV UA', 'Smart TV UA']
    asked = pages(monkeypatch)
    assert sts.tv_player('Cobalt TV UA')[1] == 20788001
    assert sts.tv_player('Smart TV UA')[1] == 20788001
    assert asked == []
