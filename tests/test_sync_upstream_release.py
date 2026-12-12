import importlib.util
import json
import os
import shutil
import subprocess
import zipfile

import pytest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
_spec = importlib.util.spec_from_file_location('sync_upstream_release',
                                               os.path.join(ROOT, 'scripts', 'sync_upstream_release.py'))
sync = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(sync)


def completed(args, returncode=0, stdout='', stderr=''):
    return subprocess.CompletedProcess(args, returncode, stdout=stdout, stderr=stderr)


def release(tag, published_at='2026-01-01T00:00:00Z', **overrides):
    return sync.Release(tag=tag,
                        title=overrides.pop('title', tag),
                        body=overrides.pop('body', ''),
                        prerelease=overrides.pop('prerelease', False),
                        published_at=sync.parse_time(published_at),
                        **overrides)


def runner_for(responses=None):
    responses = responses or {}
    calls = []

    def run(args, cwd=None):
        key = tuple(args)
        calls.append((key, cwd))
        return responses.get(key, completed(args))

    run.calls = calls
    return run


def test_parse_releases_filters_drafts_and_sorts_oldest_first():
    payload = [
        {'tag_name': 'v2', 'name': '', 'body': None, 'prerelease': True,
         'draft': False, 'published_at': '2026-01-02T00:00:00Z'},
        {'tag_name': 'draft', 'name': 'draft', 'body': '', 'prerelease': False,
         'draft': True, 'published_at': '2026-01-03T00:00:00Z'},
        {'tag_name': 'v1', 'name': 'One', 'body': 'notes', 'prerelease': False,
         'draft': False, 'published_at': '2026-01-01T00:00:00Z'},
    ]

    releases = sync.parse_releases(payload)

    assert [item.tag for item in releases] == ['v1', 'v2']
    assert releases[1].title == 'v2'
    assert releases[1].body == ''
    assert releases[1].prerelease is True


def test_parse_releases_rejects_invalid_upstream_entry():
    with pytest.raises(sync.SyncError, match='invalid entry'):
        sync.parse_releases([{'tag_name': 'v1', 'draft': False, 'published_at': 'not-a-date'}])


def test_newest_ancestor_uses_release_order_not_first_match():
    releases = [release('v1'), release('v2', '2026-01-02T00:00:00Z'), release('v3', '2026-01-03T00:00:00Z')]

    baseline = sync.newest_ancestor(releases, lambda item: item.tag in {'v1', 'v2'})

    assert baseline.tag == 'v2'
    assert [item.tag for item in sync.releases_from_baseline(releases, baseline)] == ['v2', 'v3']


def test_addon_metadata_requires_xml_attributes():
    xml = '<addon id="plugin.video.youtube" version="8.0.0~beta15"/>'

    assert sync.addon_metadata(xml) == ('plugin.video.youtube', '8.0.0~beta15')
    assert sync.addon_version('<addon/>') == ''


def test_run_checked_includes_command_and_error_detail():
    def failing(args, cwd=None):
        return completed(args, 2, stderr='denied')

    with pytest.raises(sync.SyncError, match='git push.*denied'):
        sync.run_checked(failing, ('git', 'push'))


def test_merge_conflict_aborts_without_commit_or_validation(monkeypatch):
    run = runner_for({('git', 'merge', '--no-commit', '--no-ff', 'upstream-commit'):
                      completed('merge', 1, stderr='CONFLICT')})
    monkeypatch.setattr(sync, 'validate_release_state',
                        lambda *_: pytest.fail('validation must not run after a conflict'))

    with pytest.raises(sync.SyncError, match='did not merge cleanly'):
        sync.merge_release(run, release('v1'), 'upstream-commit')

    commands = [call[0] for call in run.calls]
    assert ('git', 'merge', '--abort') in commands
    assert not any(command[:2] == ('git', 'commit') for command in commands)


def test_validation_failure_aborts_merge_before_commit(monkeypatch):
    run = runner_for()

    def fail_validation(*_):
        raise sync.SyncError('tests failed')

    monkeypatch.setattr(sync, 'validate_release_state', fail_validation)

    with pytest.raises(sync.SyncError, match='tests failed'):
        sync.merge_release(run, release('v1'), 'upstream-commit')

    commands = [call[0] for call in run.calls]
    assert commands == [
        ('git', 'merge', '--no-commit', '--no-ff', 'upstream-commit'),
        ('git', 'merge', '--abort'),
    ]


def test_successful_merge_commits_after_validation(monkeypatch):
    run = runner_for()
    events = []
    monkeypatch.setattr(sync, 'validate_release_state', lambda *_: events.append('validate'))

    sync.merge_release(run, release('v1'), 'upstream-commit')

    assert events == ['validate']
    assert run.calls[-1][0] == ('git', 'commit', '-m', 'Merge upstream release v1')


def test_tag_and_push_replaces_stale_local_upstream_tag_and_pushes_atomically():
    run = runner_for({
        ('git', 'rev-parse', 'HEAD'): completed('revparse', stdout='head\n'),
        ('git', 'rev-parse', '--verify', 'refs/tags/v1^{commit}'): completed('tag', stdout='stale\n'),
    })

    sync.tag_and_push(run, 'v1', 'master', push_branch=True)

    commands = [call[0] for call in run.calls]
    assert ('git', 'tag', '-d', 'v1') in commands
    assert ('git', 'tag', '-a', 'v1', '-m', 'Nexus backport of upstream v1') in commands
    assert ('git', 'push', '--atomic', 'origin', 'HEAD:refs/heads/master',
            'refs/tags/v1:refs/tags/v1') in commands


def test_bootstrap_tag_push_does_not_push_the_branch():
    run = runner_for({('git', 'rev-parse', 'HEAD'): completed('revparse', stdout='head\n')})

    sync.tag_and_push(run, 'v1', 'master', push_branch=False)

    assert run.calls[-1][0] == ('git', 'push', 'origin', 'refs/tags/v1:refs/tags/v1')


def test_upstream_tags_fetch_disables_tag_autofollowing():
    run = runner_for({('git', 'remote', 'get-url', 'upstream'): completed('remote', 128)})

    sync.ensure_upstream_tags(run, 'https://example.invalid/upstream.git')

    assert ('git', 'fetch', '--no-tags', 'upstream', '+refs/tags/*:refs/upstream-tags/*') in [
        call[0] for call in run.calls
    ]


def test_release_asset_names_parses_gh_response():
    run = runner_for({
        ('gh', 'release', 'view', 'v1', '--repo', 'fork', '--json', 'assets'):
        completed('gh', stdout=json.dumps({'assets': [{'name': 'one.zip'}, {'name': 'two.zip'}]}))
    })

    assert sync.release_asset_names(run, 'fork', 'v1') == {'one.zip', 'two.zip'}


def test_release_asset_names_rejects_malformed_gh_response():
    run = runner_for({
        ('gh', 'release', 'view', 'v1', '--repo', 'fork', '--json', 'assets'):
        completed('gh', stdout='not json')
    })

    with pytest.raises(sync.SyncError, match='could not parse assets'):
        sync.release_asset_names(run, 'fork', 'v1')


def test_create_release_copies_upstream_title_notes_and_prerelease_flag():
    notes = []
    commands = []

    def run(args, cwd=None):
        commands.append(tuple(args))
        if args[0] == 'gh':
            notes_path = args[args.index('--notes-file') + 1]
            with open(notes_path, encoding='utf-8') as handle:
                notes.append(handle.read())
        return completed(args)

    item = release('v1', title='Upstream title', body='upstream notes', prerelease=True)
    sync.create_release(run, 'fork/repo', item, '/tmp/addon.zip')

    command = commands[0]
    assert command[:4] == ('gh', 'release', 'create', 'v1')
    assert '/tmp/addon.zip' in command
    assert '--repo' in command and 'fork/repo' in command
    assert '--title' in command and 'Upstream title' in command
    assert '--prerelease' in command
    assert notes == ['Nexus backport of upstream `v1`, built and validated in this fork.\n\n---\n\nupstream notes']


def test_publish_release_skips_when_expected_asset_already_exists(monkeypatch):
    item = release('v1')
    monkeypatch.setattr(sync, 'expected_asset_name', lambda *_: 'addon.zip')

    assert sync.publish_release(lambda args, cwd=None: completed(args), 'fork', item, False, {'addon.zip'}) is False


def test_publish_release_uploads_missing_asset_to_existing_release(monkeypatch, tmp_path):
    item = release('v1')
    asset = tmp_path / 'addon.zip'
    asset.write_bytes(b'zip')
    calls = []
    monkeypatch.setattr(sync, 'expected_asset_name', lambda *_: 'addon.zip')
    monkeypatch.setattr(sync, 'build_release_asset', lambda *_, **__: str(asset))

    def run(args, cwd=None):
        calls.append(tuple(args))
        return completed(args)

    assert sync.publish_release(run, 'fork', item, False, set()) is True
    assert ('gh', 'release', 'upload', 'v1', str(asset), '--repo', 'fork') in calls


def test_sync_bootstraps_an_already_merged_baseline(monkeypatch):
    item = release('v1')
    events = []
    monkeypatch.setattr(sync, 'ensure_ready', lambda *_: events.append('ready'))
    monkeypatch.setattr(sync, 'ensure_upstream_tags', lambda *_: events.append('fetch'))
    monkeypatch.setattr(sync, 'upstream_releases', lambda *_: [item])
    monkeypatch.setattr(sync, 'upstream_commit', lambda *_: 'upstream-commit')
    monkeypatch.setattr(sync, 'is_ancestor', lambda *_: True)
    monkeypatch.setattr(sync, 'release_asset_names', lambda *_: None)
    monkeypatch.setattr(sync, 'fork_tag_exists', lambda *_: False)
    monkeypatch.setattr(sync, 'validate_bootstrap', lambda *_: events.append('validate'))
    monkeypatch.setattr(sync, 'tag_and_push', lambda *_args, **kwargs: events.append('tag'))
    monkeypatch.setattr(sync, 'publish_release', lambda *_args, **kwargs: events.append('publish') or True)

    assert sync.sync(run=lambda args, cwd=None: completed(args)) == 1
    assert events == ['ready', 'fetch', 'validate', 'tag', 'publish']


def test_sync_merges_new_releases_after_skipping_complete_baseline(monkeypatch):
    old = release('v1')
    new = release('v2', '2026-01-02T00:00:00Z')
    events = []
    monkeypatch.setattr(sync, 'ensure_ready', lambda *_: None)
    monkeypatch.setattr(sync, 'ensure_upstream_tags', lambda *_: None)
    monkeypatch.setattr(sync, 'upstream_releases', lambda *_: [old, new])
    monkeypatch.setattr(sync, 'upstream_commit', lambda _run, tag: tag)
    monkeypatch.setattr(sync, 'is_ancestor', lambda _run, commit: commit == 'v1')
    monkeypatch.setattr(sync, 'release_asset_names',
                        lambda _run, _repo, tag: {'v1.zip'} if tag == 'v1' else None)
    monkeypatch.setattr(sync, 'fork_tag_exists', lambda _run, tag: tag == 'v1')
    monkeypatch.setattr(sync, 'fetch_fork_tag', lambda _run, tag: events.append(('fetch-tag', tag)))
    monkeypatch.setattr(sync, 'merge_release', lambda *_: events.append('merge'))
    monkeypatch.setattr(sync, 'tag_and_push', lambda *_args, **kwargs: events.append('tag'))

    def publish(_run, _repo, item, dry_run, assets):
        events.append(('publish', item.tag, assets))
        return assets is None

    monkeypatch.setattr(sync, 'publish_release', publish)

    assert sync.sync(run=lambda args, cwd=None: completed(args)) == 1
    assert ('publish', 'v1', {'v1.zip'}) in events
    assert 'merge' in events
    assert events.index('merge') < events.index('tag') < events.index(('publish', 'v2', None))


def test_build_release_asset_packages_the_exact_tag_in_a_worktree(tmp_path):
    repo = tmp_path / 'repo'
    addon = repo / 'plugin.video.youtube'
    scripts = repo / 'scripts'
    addon.mkdir(parents=True)
    scripts.mkdir()
    shutil.copy2(os.path.join(ROOT, 'scripts', 'package.py'), scripts / 'package.py')
    (addon / 'addon.xml').write_text('<addon id="plugin.video.youtube" version="1.2.3"/>', encoding='utf-8')
    (addon / 'test.txt').write_text('release content', encoding='utf-8')

    def git(*args):
        subprocess.run(('git',) + args, cwd=repo, check=True, capture_output=True)

    subprocess.run(('git', 'init', '-b', 'master'), cwd=repo, check=True, capture_output=True)
    git('config', 'user.name', 'Test')
    git('config', 'user.email', 'test@example.invalid')
    git('add', '.')
    git('commit', '-m', 'initial')
    git('tag', 'v1')

    def run(args, cwd=None):
        return subprocess.run(args, cwd=cwd or repo, text=True, capture_output=True, check=False)

    target = sync.build_release_asset(run, 'v1', str(tmp_path / 'out'))

    assert os.path.basename(target) == 'plugin.video.youtube-1.2.3.zip'
    with zipfile.ZipFile(target) as archive:
        assert archive.read('plugin.video.youtube/test.txt').decode('utf-8') == 'release content'
    assert sync.expected_asset_name(run, 'v1') == 'plugin.video.youtube-1.2.3.zip'


def test_validate_release_state_compares_the_merged_worktree_not_head(monkeypatch, tmp_path):
    addon_dir = tmp_path / 'plugin.video.youtube'
    addon_dir.mkdir()
    (addon_dir / 'addon.xml').write_text('<addon version="2.0.0"/>', encoding='utf-8')
    monkeypatch.chdir(tmp_path)
    validated = []

    def run(args, cwd=None):
        if args[0:2] == ('git', 'show'):
            return completed(args, stdout='<addon version="2.0.0"/>')
        return completed(args)

    monkeypatch.setattr(sync, 'validate', lambda *_: validated.append(True))
    sync.validate_release_state(run, 'upstream-commit')

    assert validated == [True]
    (addon_dir / 'addon.xml').write_text('<addon version="1.0.0"/>', encoding='utf-8')
    with pytest.raises(sync.SyncError, match='merged tree'):
        sync.validate_release_state(run, 'upstream-commit')
