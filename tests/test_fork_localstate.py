"""Fork-only tests for Kodi's local watch state taking precedence over YouTube's."""
import json
import os
import sqlite3

import xbmc
import xbmcaddon
import xbmcgui
import xbmcplugin
import xbmcvfs
from test_router import PlayerApi, play, run, video

from resources.lib.youtube import kodi, localstate, router
from resources.lib.youtube.tv import model, window

PLAY_PATH = 'plugin://plugin.video.youtube/play/'
PLAY_URL = PLAY_PATH + '?v=%s'


def write_database(rows, version=121):
    """A minimal MyVideos database holding (video id, playcount, resume, total, extra query) rows."""
    folder = xbmcvfs.translatePath('special://database/')
    os.makedirs(folder, exist_ok=True)
    path = os.path.join(folder, 'MyVideos%d.db' % version)
    if os.path.exists(path):
        os.unlink(path)
    connection = sqlite3.connect(path)
    connection.executescript("""
        CREATE TABLE path (idPath integer PRIMARY KEY, strPath text);
        CREATE TABLE files (idFile integer PRIMARY KEY, idPath integer, strFileName text,
                            playCount integer, lastPlayed text, dateAdded text);
        CREATE TABLE bookmark (idBookmark integer PRIMARY KEY, idFile integer, type integer,
                               timeInSeconds real, totalTimeInSeconds real);
    """)
    connection.execute('INSERT INTO path VALUES (1, ?)', (PLAY_PATH,))
    for index, (video_id, playcount, resume, total, extra) in enumerate(rows, 1):
        url = PLAY_URL % video_id + (('&' + extra) if extra else '')
        connection.execute('INSERT INTO files (idFile, idPath, strFileName, playCount) VALUES (?, 1, ?, ?)',
                           (index, url, playcount))
        if resume:
            connection.execute('INSERT INTO bookmark (idFile, type, timeInSeconds, totalTimeInSeconds) '
                               'VALUES (?, ?, ?, ?)', (index, localstate.RESUME_BOOKMARK, resume, total))
    connection.commit()
    connection.close()
    return path


def row(video_id, playcount=None, resume=0.0, total=0.0, extra=''):
    return video_id, playcount, resume, total, extra


def test_newest_videos_database_is_read():
    first = write_database([row('aaaaaaaaaaa', 1)], version=120)
    second = write_database([], version=121)
    assert localstate.database_file() == second != first


def test_local_states_read_watched_resume_and_empty_rows():
    write_database([
        row('aaaaaaaaaaa', 1),
        row('bbbbbbbbbbb', None, 50.0, 100.0),
        row('ccccccccccc'),
    ])
    states = localstate.load()
    items = [{'watched_pct': 0}, {'watched_pct': 0}, {'watched_pct': 100}]
    states.apply(items[0], 'aaaaaaaaaaa')
    states.apply(items[1], 'bbbbbbbbbbb')
    states.apply(items[2], 'ccccccccccc')
    assert [item['watched_pct'] for item in items] == [100, 50, 0]


def test_the_plain_play_url_wins_over_one_shot_playback_parameters():
    write_database([
        row('aaaaaaaaaaa', None, 90.0, 100.0, 't=90'),
        row('aaaaaaaaaaa'),
    ])
    item = {'watched_pct': 100}
    localstate.load().apply(item, 'aaaaaaaaaaa')
    assert item['watched_pct'] == 0


def test_without_a_local_row_youtubes_state_is_left_alone():
    write_database([])
    item = {'watched_pct': 40}
    localstate.load().apply(item, 'aaaaaaaaaaa')
    assert item['watched_pct'] == 40


def test_local_unwatched_overrides_youtube_watched_in_listings():
    write_database([row('aaaaaaaaaaa')])
    xbmcplugin.ITEMS[:] = []
    shown = run('browse', '?id=FEtopics')._render_items([video('aaaaaaaaaaa', watched=100)], browse_id='FEtopics')
    assert [item['id'] for item in shown] == ['aaaaaaaaaaa']
    [(_, li, _)] = xbmcplugin.ITEMS
    assert 'playcount' not in li.tag.values


def test_local_watched_and_resume_override_youtube_in_listings():
    write_database([
        row('aaaaaaaaaaa', 1),
        row('bbbbbbbbbbb', None, 50.0, 100.0),
    ])
    xbmcplugin.ITEMS[:] = []
    run('browse', '?id=FEtopics')._render_items([video('aaaaaaaaaaa'), video('bbbbbbbbbbb')], browse_id='FEtopics')
    by_id = {url.rsplit('v=', 1)[1]: li for url, li, _ in xbmcplugin.ITEMS}
    assert by_id['aaaaaaaaaaa'].tag.values['playcount'] == 1
    assert by_id['bbbbbbbbbbb'].tag.values['resumepoint'] == (50.0, 100)


def test_an_unfinished_local_bookmark_past_the_threshold_stays_resumable():
    write_database([row('aaaaaaaaaaa', None, 90.0, 100.0)])
    xbmcaddon.SETTINGS['hide_watched'] = True
    xbmcplugin.ITEMS[:] = []
    item = video('aaaaaaaaaaa')
    shown = run('browse', '?id=FEtopics')._render_items([item], browse_id='FEtopics')
    assert shown == [item]
    [(_, li, _)] = xbmcplugin.ITEMS
    assert 'playcount' not in li.tag.values
    assert li.tag.values['resumepoint'] == (90.0, 100)
    assert router._plot_status(item, 80) == ['str30141']


def test_tv_playback_progress_replaces_the_bookmark_used_for_the_next_resume():
    win = window.TVWindow()
    item = video('aaaaaaaaaaa')
    item['local_state'] = localstate.PlayState(0, 30.0, 100.0)
    row = model.Row('', [item])
    screen = model.Screen({}, '', lambda desc: None)
    screen.rows = [row]
    win.stack = [screen]

    win._mark_watched('aaaaaaaaaaa', 60, 60.4, 100.0)
    assert item['local_state'] == localstate.PlayState(0, 60.4, 100.0)
    assert localstate.resume_position(item, 80) == 60

    win._mark_watched('aaaaaaaaaaa', 100)
    assert item['local_state'] == localstate.PlayState(1, 0.0, 0.0)
    assert localstate.resume_position(item, 80) == 0


def test_partially_replaying_a_watched_tv_video_keeps_it_watched():
    win = window.TVWindow()
    item = video('aaaaaaaaaaa')
    item['local_state'] = localstate.PlayState(1, 0.0, 0.0)
    row = model.Row('', [item])
    screen = model.Screen({}, '', lambda desc: None)
    screen.rows = [row]
    win.stack = [screen]

    win._mark_watched('aaaaaaaaaaa', 60, 60.4, 100.0)
    assert item['local_state'] == localstate.PlayState(1, 60.4, 100.0)
    assert localstate.watched(item, 80)
    assert localstate.resume_position(item, 80) == 0


def test_the_tv_window_resumes_an_unfinished_bookmark_past_the_threshold(monkeypatch):
    write_database([row('aaaaaaaaaaa', None, 90.0, 100.0)])
    win = window.TVWindow()
    item = video('aaaaaaaaaaa')
    win._apply_watched(item)
    monkeypatch.setattr(xbmcgui.Dialog, 'contextmenu', lambda self, choices: 0, raising=False)
    xbmc.BUILTINS[:] = []
    win._play(item)
    assert xbmc.BUILTINS
    assert 't=90' in xbmc.BUILTINS[-1]


def test_the_tv_window_applies_local_state_under_progress_from_this_window():
    write_database([row('aaaaaaaaaaa'), row('bbbbbbbbbbb', None, 50.0, 100.0)])
    win = window.TVWindow()
    reset = video('aaaaaaaaaaa', watched=100)
    partial = video('bbbbbbbbbbb', watched=100)
    win._apply_watched(reset)
    win._apply_watched(partial)
    assert reset['watched_pct'] == 0 and partial['watched_pct'] == 50

    win.watched['aaaaaaaaaaa'] = 80
    win._apply_watched(reset)
    assert reset['watched_pct'] == 80


def write_seed(video_id, state, watched_pct=None):
    entry = state._asdict()
    entry['watched_pct'] = state.percent() if watched_pct is None else watched_pct
    kodi.save_json(localstate.SEEDS_FILE, {video_id: entry})


def progress(video_id, watched=40, duration=100):
    return localstate.RemoteProgress(video_id, PLAY_URL % video_id, watched, duration)


def test_youtube_progress_is_seeded_into_kodi_until_a_local_state_exists():
    write_database([])
    written = []
    states = localstate.sync([progress('aaaaaaaaaaa')], 80,
                             write=lambda url, state: written.append((url, state)) or True)
    item = {'watched_pct': 40}
    states.apply(item, 'aaaaaaaaaaa')
    assert item['watched_pct'] == 40
    assert written == [(PLAY_URL % 'aaaaaaaaaaa', localstate.PlayState(0, 40.0, 100.0))]
    assert kodi.load_json(localstate.SEEDS_FILE) == {
        'aaaaaaaaaaa': {'playcount': 0, 'resume': 40.0, 'total': 100.0, 'watched_pct': 40}}


def test_youtube_updates_while_kodi_still_holds_the_seeded_state():
    write_database([row('aaaaaaaaaaa', None, 40.0, 100.0)])
    write_seed('aaaaaaaaaaa', localstate.PlayState(0, 40.0, 100.0))
    written = []
    states = localstate.sync([progress('aaaaaaaaaaa', watched=60)], 80,
                             write=lambda url, state: written.append((url, state)) or True)
    item = {'watched_pct': 60}
    states.apply(item, 'aaaaaaaaaaa')
    assert item['watched_pct'] == 60
    assert written == [(PLAY_URL % 'aaaaaaaaaaa', localstate.PlayState(0, 60.0, 100.0))]


def test_a_profile_mysql_override_without_a_type_keeps_the_system_mysql_type():
    system = xbmcvfs.translatePath('special://xbmc/system/')
    profile = xbmcvfs.translatePath('special://profile/')
    os.makedirs(system, exist_ok=True)
    os.makedirs(profile, exist_ok=True)
    with open(os.path.join(system, 'advancedsettings.xml'), 'w') as handle:
        handle.write('<advancedsettings><videodatabase><type>mysql</type></videodatabase></advancedsettings>')
    with open(os.path.join(profile, 'advancedsettings.xml'), 'w') as handle:
        handle.write('<advancedsettings><videodatabase><host>db</host></videodatabase></advancedsettings>')
    assert localstate._mysql_video_database()


def test_a_profile_sqlite_type_overrides_the_system_mysql_type():
    system = xbmcvfs.translatePath('special://xbmc/system/')
    profile = xbmcvfs.translatePath('special://profile/')
    os.makedirs(system, exist_ok=True)
    os.makedirs(profile, exist_ok=True)
    with open(os.path.join(system, 'advancedsettings.xml'), 'w') as handle:
        handle.write('<advancedsettings><videodatabase><type>mysql</type></videodatabase></advancedsettings>')
    with open(os.path.join(profile, 'advancedsettings.xml'), 'w') as handle:
        handle.write('<advancedsettings><videodatabase><type>sqlite</type></videodatabase></advancedsettings>')
    assert not localstate._mysql_video_database()


def test_older_cached_youtube_progress_does_not_rewind_a_newer_seed():
    write_database([row('aaaaaaaaaaa', None, 60.0, 100.0)])
    write_seed('aaaaaaaaaaa', localstate.PlayState(0, 60.0, 100.0))
    written = []
    states = localstate.sync([progress('aaaaaaaaaaa', watched=40)], 80,
                             write=lambda url, state: written.append((url, state)) or True)
    item = {'watched_pct': 40}
    states.apply(item, 'aaaaaaaaaaa')
    assert item['watched_pct'] == 60
    assert written == []


def test_an_unreadable_videos_database_disables_writes_without_looking_empty():
    folder = xbmcvfs.translatePath('special://database/')
    os.makedirs(folder, exist_ok=True)
    with open(os.path.join(folder, 'MyVideos121.db'), 'w') as handle:
        handle.write('not sqlite')
    written = []
    states = localstate.sync([progress('aaaaaaaaaaa')], 80,
                             write=lambda url, state: written.append((url, state)) or True)
    item = {'watched_pct': 40}
    states.apply(item, 'aaaaaaaaaaa')
    assert item['watched_pct'] == 40
    assert written == []


def test_a_mysql_video_database_is_never_written_from_stale_sqlite_state():
    profile = xbmcvfs.translatePath('special://profile/')
    os.makedirs(profile, exist_ok=True)
    with open(os.path.join(profile, 'advancedsettings.xml'), 'w') as handle:
        handle.write('<advancedsettings><videodatabase><type>mysql</type></videodatabase></advancedsettings>')
    write_database([row('aaaaaaaaaaa', None, 40.0, 100.0)])
    write_seed('aaaaaaaaaaa', localstate.PlayState(0, 40.0, 100.0))
    written = []
    states = localstate.sync([progress('aaaaaaaaaaa', watched=60)], 80,
                             write=lambda url, state: written.append((url, state)) or True)
    item = {'watched_pct': 60}
    states.apply(item, 'aaaaaaaaaaa')
    assert item['watched_pct'] == 60
    assert written == []


def test_a_newer_youtube_percentage_is_kept_when_the_kodi_write_is_unchanged():
    write_database([row('aaaaaaaaaaa', 1)])
    write_seed('aaaaaaaaaaa', localstate.PlayState(1, 0.0, 0.0), watched_pct=90)
    written = []
    localstate.sync([progress('aaaaaaaaaaa', watched=95)], 80,
                    write=lambda url, state: written.append((url, state)) or True)
    assert written == []
    assert kodi.load_json(localstate.SEEDS_FILE)['aaaaaaaaaaa']['watched_pct'] == 95

    localstate.sync([progress('aaaaaaaaaaa', watched=90)], 95,
                    write=lambda url, state: written.append((url, state)) or True)
    assert written == []  # the older cached page must not unmark what the newer 95% page watched


def test_raising_the_watched_threshold_reinterprets_an_unchanged_youtube_percentage():
    write_database([row('aaaaaaaaaaa', 1)])
    write_seed('aaaaaaaaaaa', localstate.PlayState(1, 0.0, 0.0), watched_pct=90)
    written = []
    states = localstate.sync([progress('aaaaaaaaaaa', watched=90)], 95,
                             write=lambda url, state: written.append((url, state)) or True)
    item = {'watched_pct': 90}
    states.apply(item, 'aaaaaaaaaaa')
    assert item['watched_pct'] == 90
    assert written == [(PLAY_URL % 'aaaaaaaaaaa', localstate.PlayState(0, 90.0, 100.0))]


def test_lowering_the_watched_threshold_reinterprets_an_unchanged_youtube_percentage():
    write_database([row('aaaaaaaaaaa', None, 90.0, 100.0)])
    write_seed('aaaaaaaaaaa', localstate.PlayState(0, 90.0, 100.0), watched_pct=90)
    written = []
    localstate.sync([progress('aaaaaaaaaaa', watched=90)], 80,
                    write=lambda url, state: written.append((url, state)) or True)
    assert written == [(PLAY_URL % 'aaaaaaaaaaa', localstate.PlayState(1, 0.0, 0.0))]


def test_a_reset_resume_point_is_a_local_divergence_youtube_cannot_restore():
    write_database([row('aaaaaaaaaaa')])  # reset: the file row stays, its resume bookmark is gone
    write_seed('aaaaaaaaaaa', localstate.PlayState(0, 40.0, 100.0))
    written = []
    states = localstate.sync([progress('aaaaaaaaaaa', watched=40)], 80,
                             write=lambda url, state: written.append((url, state)) or True)
    item = {'watched_pct': 40}
    states.apply(item, 'aaaaaaaaaaa')
    assert item['watched_pct'] == 0
    assert written == []


def test_absent_youtube_progress_does_not_clear_a_seeded_local_state():
    write_database([row('aaaaaaaaaaa', None, 40.0, 100.0)])
    write_seed('aaaaaaaaaaa', localstate.PlayState(0, 40.0, 100.0))
    written = []
    states = localstate.sync([progress('aaaaaaaaaaa', watched=0)], 80,
                             write=lambda url, state: written.append((url, state)) or True)
    item = {'watched_pct': 0}
    states.apply(item, 'aaaaaaaaaaa')
    assert item['watched_pct'] == 40
    assert written == []


def test_a_local_row_not_seeded_by_the_addon_is_not_overwritten():
    write_database([row('aaaaaaaaaaa', None, 10.0, 100.0)])
    written = []
    states = localstate.sync([progress('aaaaaaaaaaa', watched=60)], 80,
                             write=lambda url, state: written.append((url, state)) or True)
    item = {'watched_pct': 60}
    states.apply(item, 'aaaaaaaaaaa')
    assert item['watched_pct'] == 10
    assert written == []


def test_watched_at_the_threshold_and_zero_duration_progress_boundaries():
    assert localstate.remote_state(progress('aaaaaaaaaaa', watched=80), 80) == localstate.PlayState(1, 0.0, 0.0)
    assert localstate.remote_state(progress('aaaaaaaaaaa', watched=40, duration=0), 80) == \
        localstate.PlayState(0, 0.0, 0.0)


def test_a_failed_seed_write_leaves_youtubes_state_in_effect_without_a_seed():
    write_database([])
    states = localstate.sync([progress('aaaaaaaaaaa')], 80, write=lambda url, state: False)
    item = {'watched_pct': 40}
    states.apply(item, 'aaaaaaaaaaa')
    assert item['watched_pct'] == 40
    assert kodi.load_json(localstate.SEEDS_FILE) == {}


def test_write_state_uses_kodi_file_details_and_accepts_only_a_result():
    del xbmc.RPC[:]
    state = localstate.PlayState(0, 40.0, 100.0)
    assert localstate.write_state(PLAY_URL % 'aaaaaaaaaaa', state)
    [call] = xbmc.RPC
    assert call['method'] == 'Files.SetFileDetails'
    assert call['params'] == {'file': PLAY_URL % 'aaaaaaaaaaa', 'media': 'video', 'playcount': 0,
                              'resume': {'position': 40.0, 'total': 100.0}}


def test_write_state_rejects_an_error_reply(monkeypatch):
    monkeypatch.setattr(xbmc, 'executeJSONRPC',
                        lambda request: json.dumps({'error': {'message': 'database unavailable'}}))
    assert not localstate.write_state(PLAY_URL % 'aaaaaaaaaaa', localstate.PlayState(1, 0.0, 0.0))


def test_sync_writes_each_video_once():
    write_database([])
    written = []
    repeated = [progress('aaaaaaaaaaa'), progress('aaaaaaaaaaa', watched=60)]
    localstate.sync(repeated, 80, write=lambda url, state: written.append((url, state)) or True)
    assert written == [(PLAY_URL % 'aaaaaaaaaaa', localstate.PlayState(0, 40.0, 100.0))]


def test_rendering_a_listing_seeds_youtube_progress(monkeypatch):
    write_database([])
    written = []
    monkeypatch.setattr(localstate, 'write_state', lambda url, state: written.append((url, state)) or True)
    xbmcplugin.ITEMS[:] = []
    run('browse', '?id=FEtopics')._render_items([video('aaaaaaaaaaa', watched=40)], browse_id='FEtopics')
    assert written == [(PLAY_URL % 'aaaaaaaaaaa', localstate.PlayState(0, 40.0, 100.0))]
    [(_, li, _)] = xbmcplugin.ITEMS
    assert li.tag.values['resumepoint'] == (40.0, 100)


def test_watch_later_list_items_use_the_canonical_state_url():
    page_item = video('aaaaaaaaaaa')
    run('browse', '?id=VLWL')._add_video(page_item, 80)
    [(_, li, _)] = xbmcplugin.ITEMS[-1:]
    assert li.properties['original_listitem_url'] == PLAY_URL % 'aaaaaaaaaaa'


def test_watch_later_progress_syncs_to_the_same_canonical_url():
    item = video('aaaaaaaaaaa', watched=40)
    nonvideo = {'kind': 'playlist', 'target': {}, 'watched_pct': 100, 'duration': 100}
    unidentified = video('bbbbbbbbbbb')
    unidentified['target'] = {}
    unidentified.pop('id')
    found = localstate.candidates([item, nonvideo, unidentified], router.video_id_of)
    assert found == [localstate.RemoteProgress('aaaaaaaaaaa', PLAY_URL % 'aaaaaaaaaaa', 40, 100)]


def test_loading_a_tv_page_seeds_youtube_progress(monkeypatch):
    write_database([])
    written = []
    monkeypatch.setattr(localstate, 'write_state', lambda url, state: written.append((url, state)) or True)
    win = window.TVWindow()
    item = video('aaaaaaaaaaa', watched=40)
    parsed = {'shelves': [{'items': [item]}]}
    monkeypatch.setattr(win.pages, 'fetch', lambda desc: {'response': True})
    monkeypatch.setattr(window.parser, 'parse_page', lambda response: parsed)
    assert win._load_page({'ep': 'browse'}) is parsed
    assert written == [(PLAY_URL % 'aaaaaaaaaaa', localstate.PlayState(0, 40.0, 100.0))]
    win._apply_watched(item)
    assert item['watched_pct'] == 40


def test_playback_state_is_written_against_the_canonical_play_url(monkeypatch):
    from test_mpd import FORMATS
    resp = {'streamingData': {'adaptiveFormats': FORMATS},
            'videoDetails': {'videoId': 'abcdefghijk', 'title': 'T'}}
    ok, li = play(PlayerApi(resp), monkeypatch, query='&t=40&wl=1')
    assert ok
    assert li.properties['original_listitem_url'] == PLAY_URL % 'abcdefghijk'


def test_malformed_seeds_are_ignored():
    write_database([])
    kodi.save_json(localstate.SEEDS_FILE, {'aaaaaaaaaaa': {'playcount': 'not-a-number'}, 3: {},
                                           'bbbbbbbbbbb': {'playcount': 0, 'resume': 40.0, 'total': 100.0}})
    assert localstate._seeds() == ({'bbbbbbbbbbb': localstate.PlayState(0, 40.0, 100.0)}, {})
    kodi.save_json(localstate.SEEDS_FILE, [])
    assert localstate._seeds() == ({}, {})
