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


@pytest.fixture(autouse=True)
def git_identity(monkeypatch):
    monkeypatch.setenv('GIT_AUTHOR_NAME', 'Test')
    monkeypatch.setenv('GIT_AUTHOR_EMAIL', 'test@example.invalid')
    monkeypatch.setenv('GIT_COMMITTER_NAME', 'Test')
    monkeypatch.setenv('GIT_COMMITTER_EMAIL', 'test@example.invalid')


def completed(args, returncode=0, stdout='', stderr=''):
    return subprocess.CompletedProcess(args, returncode, stdout=stdout, stderr=stderr)


def release(tag, published_at='2026-01-01T00:00:00Z', **overrides):
    return sync.Release(tag=tag,
                        title=overrides.pop('title', tag),
                        body=overrides.pop('body', ''),
                        prerelease=overrides.pop('prerelease', False),
                        published_at=sync.parse_time(published_at),
                        **overrides)


def fork_state(assets=(), draft=False):
    return sync.ForkRelease(assets=frozenset(assets), draft=draft)


def runner_for(responses=None):
    responses = responses or {}
    calls = []

    def run(args, cwd=None):
        key = tuple(args)
        calls.append((key, cwd))
        if key[:2] == ('git', 'merge-tree') and key not in responses:
            return completed(args, stdout='tree\n')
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
    merge = ('git', 'merge', '--no-ff', '--no-commit', 'upstream-commit')
    run = runner_for({
        merge: completed('merge', 1, stderr='conflict'),
        ('git', 'diff', '--name-only', '--diff-filter=U'): completed('diff', stdout='content.txt\n'),
    })
    monkeypatch.setattr(sync, 'validate_release_state',
                        lambda *_: pytest.fail('validation must not run after a conflict'))

    with pytest.raises(sync.SyncError, match='did not merge cleanly'):
        sync.merge_release(run, release('v1'), 'upstream-commit')

    commands = [call[0] for call in run.calls]
    assert ('git', 'merge', '--abort') in commands
    assert not any(command[:2] == ('git', 'commit') for command in commands)


def test_validation_failure_aborts_merge_before_commit(monkeypatch):
    run = runner_for({
        ('git', 'merge-base', 'HEAD', 'upstream-commit'): completed('merge-base', stdout='base\n'),
    })

    def fail_validation(*_):
        raise sync.SyncError('tests failed')

    monkeypatch.setattr(sync, 'validate_release_state', fail_validation)
    monkeypatch.setattr(sync, 'normalize_fork_controlled_paths', lambda *_: None)

    with pytest.raises(sync.SyncError, match='tests failed'):
        sync.merge_release(run, release('v1'), 'upstream-commit')

    commands = [call[0] for call in run.calls]
    assert commands == [
        ('git', 'merge-base', 'HEAD', 'upstream-commit'),
        ('git', 'diff', '--name-only', 'base', 'upstream-commit', '--') + sync.FORK_CONTROLLED_PATHS,
        ('git', 'merge', '--no-ff', '--no-commit', 'upstream-commit'),
        ('git', 'diff', '--name-only', '--diff-filter=U'),
        ('git', 'diff', '--name-only', '--diff-filter=U'),
        ('git', 'merge', '--abort'),
    ]


def test_successful_merge_commits_after_validation(monkeypatch):
    run = runner_for()
    events = []
    monkeypatch.setattr(sync, 'validate_release_state', lambda *_: events.append('validate'))
    monkeypatch.setattr(sync, 'normalize_fork_controlled_paths', lambda *_: None)

    sync.merge_release(run, release('v1'), 'upstream-commit')

    assert events == ['validate']
    assert run.calls[-1][0] == (
        'git', 'commit', '--allow-empty', '-m', 'Backport upstream release v1\n\nUpstream-Commit: upstream-commit')


def test_upstream_controlled_changes_scopes_diff_to_fork_owned_paths():
    diff = ('git', 'diff', '--name-only', 'base', 'upstream-commit', '--') + sync.FORK_CONTROLLED_PATHS
    run = runner_for({
        ('git', 'merge-base', 'HEAD', 'upstream-commit'): completed('merge-base', stdout='base\n'),
        diff: completed('diff', stdout='.github/workflows/ci.yml\nREADME.md\n'),
    })

    assert sync.upstream_controlled_changes(run, 'upstream-commit') == [
        '.github/workflows/ci.yml', 'README.md']
    assert [call[0] for call in run.calls] == [('git', 'merge-base', 'HEAD', 'upstream-commit'), diff]


def test_commit_merge_records_fork_owned_upstream_changes():
    run = runner_for()

    sync.commit_merge(run, release('v1'), 'upstream-commit', ['README.md'])

    message = run.calls[-1][0][-1]
    assert 'Fork-owned upstream files changed; review for manual backports:' in message
    assert '- README.md' in message


def test_report_upstream_controlled_changes_warns_without_failing(capsys, monkeypatch):
    monkeypatch.delenv('GITHUB_ACTIONS', raising=False)
    sync.report_upstream_controlled_changes(release('v1'), ['README.md'])

    assert 'warning: upstream changed fork-owned files in v1' in capsys.readouterr().out


def test_report_upstream_controlled_changes_uses_github_actions_warning(capsys, monkeypatch):
    monkeypatch.setenv('GITHUB_ACTIONS', 'true')
    sync.report_upstream_controlled_changes(release('v1'), ['README.md'])

    assert '::warning::upstream changed fork-owned files in v1' in capsys.readouterr().out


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

    assert ('git', 'fetch', '--no-tags', 'upstream', '+refs/tags/*:refs/upstream-tags/*',
            '+refs/heads/master:refs/upstream-master') in [call[0] for call in run.calls]


def test_fork_release_state_parses_gh_response():
    run = runner_for({
        ('gh', 'release', 'view', 'v1', '--repo', 'fork', '--json', 'assets,isDraft'):
        completed('gh', stdout=json.dumps({'assets': [{'name': 'one.zip'}, {'name': 'two.zip'}], 'isDraft': True}))
    })

    assert sync.fork_release_state(run, 'fork', 'v1') == fork_state({'one.zip', 'two.zip'}, draft=True)


def test_fork_release_state_distinguishes_absent_from_other_gh_failures():
    missing = runner_for({
        ('gh', 'release', 'view', 'v1', '--repo', 'fork', '--json', 'assets,isDraft'):
        completed('gh', 1, stderr='release not found')
    })
    failing = runner_for({
        ('gh', 'release', 'view', 'v1', '--repo', 'fork', '--json', 'assets,isDraft'):
        completed('gh', 1, stderr='HTTP 429')
    })

    assert sync.fork_release_state(missing, 'fork', 'v1') is None
    with pytest.raises(sync.SyncError, match='could not read fork release'):
        sync.fork_release_state(failing, 'fork', 'v1')


def test_fork_release_state_rejects_malformed_gh_response():
    run = runner_for({
        ('gh', 'release', 'view', 'v1', '--repo', 'fork', '--json', 'assets,isDraft'):
        completed('gh', stdout='not json')
    })

    with pytest.raises(sync.SyncError, match='could not parse state'):
        sync.fork_release_state(run, 'fork', 'v1')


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


def test_release_notes_list_fork_owned_upstream_changes_for_review():
    notes = sync.release_notes(release('v1', body='upstream notes'), controlled_paths=['README.md'])

    assert 'upstream notes' in notes
    assert '## Fork-owned upstream files changed' in notes
    assert '- `README.md`' in notes


def test_publish_release_skips_when_expected_asset_already_exists(monkeypatch):
    item = release('v1')
    monkeypatch.setattr(sync, 'expected_asset_name', lambda *_: 'addon.zip')

    assert sync.publish_release(lambda args, cwd=None: completed(args), 'fork', item, False,
                                fork_state({'addon.zip'})) is False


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

    assert sync.publish_release(run, 'fork', item, False, fork_state()) is True
    assert ('gh', 'release', 'upload', 'v1', str(asset), '--repo', 'fork') in calls


def test_validate_runs_the_selected_commands_and_reports_progress(capsys):
    calls = []

    def runner(args, cwd=None):
        calls.append(tuple(args))
        return completed(args)

    sync.validate(runner, (('local-check',),))
    sync.validate(runner)

    assert calls[0] == ('local-check',)
    assert calls[1:] == list(sync.VALIDATION_COMMANDS)
    assert 'validating: local-check' in capsys.readouterr().out


def test_validate_sync_bootstraps_an_already_merged_baseline(monkeypatch):
    item = release('v1')
    events = []
    monkeypatch.setattr(sync, 'ensure_ready', lambda *_: events.append('ready'))
    monkeypatch.setattr(sync, 'ensure_upstream_tags', lambda *_: events.append('fetch'))
    monkeypatch.setattr(sync, 'upstream_releases', lambda *_: [item])
    monkeypatch.setattr(sync, 'upstream_commit', lambda *_: 'upstream-commit')
    monkeypatch.setattr(sync, 'is_ancestor', lambda *_: True)
    monkeypatch.setattr(sync, 'upstream_commit_incorporated', lambda *_: True)
    monkeypatch.setattr(sync, 'fork_release_state', lambda *_: None)
    monkeypatch.setattr(sync, 'fork_tag_exists', lambda *_: False)
    monkeypatch.setattr(sync, 'validate_bootstrap', lambda *_: events.append('validate'))

    def entry(_run, item, commit, ref='HEAD'):
        events.append('entry')
        return sync.ValidatedRelease(item.tag, commit, 'tree')

    monkeypatch.setattr(sync, 'validated_entry', entry)

    assert sync.validate_sync(run=lambda args, cwd=None: completed(args)) == 1
    assert events == ['ready', 'fetch', 'validate', 'entry']


def test_validate_sync_merges_new_releases_after_skipping_complete_baseline(monkeypatch):
    old = release('v1')
    new = release('v2', '2026-01-02T00:00:00Z')
    events = []
    monkeypatch.setattr(sync, 'ensure_ready', lambda *_: None)
    monkeypatch.setattr(sync, 'ensure_upstream_tags', lambda *_: None)
    monkeypatch.setattr(sync, 'upstream_releases', lambda *_: [old, new])
    monkeypatch.setattr(sync, 'upstream_commit', lambda _run, tag: tag)
    monkeypatch.setattr(sync, 'is_ancestor',
                        lambda _run, commit, ref='HEAD': (ref == 'HEAD' and commit == 'v1') or
                        (commit, ref) == ('v1', 'v2'))
    monkeypatch.setattr(sync, 'upstream_commit_incorporated', lambda _run, commit: commit == 'v1')
    monkeypatch.setattr(sync, 'fork_release_state',
                        lambda _run, _repo, tag: fork_state({'v1.zip'}) if tag == 'v1' else None)
    monkeypatch.setattr(sync, 'fork_tag_exists', lambda _run, tag: tag == 'v1')
    monkeypatch.setattr(sync, 'fetch_fork_tag', lambda _run, tag: events.append(('fetch-tag', tag)))
    monkeypatch.setattr(sync, 'validate_existing_fork_tag', lambda *_: events.append('validate-tag'))
    monkeypatch.setattr(sync, 'expected_asset_name', lambda *_: 'v1.zip')
    monkeypatch.setattr(sync, 'merge_release', lambda *_: events.append('merge'))

    def entry(_run, item, commit, ref='HEAD'):
        events.append(('entry', item.tag))
        return sync.ValidatedRelease(item.tag, commit, 'tree')

    monkeypatch.setattr(sync, 'validated_entry', entry)

    assert sync.validate_sync(run=lambda args, cwd=None: completed(args)) == 1
    assert ('fetch-tag', 'v1') in events
    assert 'validate-tag' in events
    assert 'merge' in events
    assert events.index('merge') < events.index(('entry', 'v2'))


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
    monkeypatch.setattr(sync, 'validate_nexus_compatibility_in_worktree', lambda: None)
    sync.validate_release_state(run, 'upstream-commit')

    assert validated == [True]
    (addon_dir / 'addon.xml').write_text('<addon version="1.0.0"/>', encoding='utf-8')
    with pytest.raises(sync.SyncError, match='merged tree'):
        sync.validate_release_state(run, 'upstream-commit')


def test_mainline_selection_skips_later_old_line_releases(monkeypatch):
    releases = [release('v1'), release('v7-hotfix', '2026-01-02T00:00:00Z'),
                release('v2', '2026-01-03T00:00:00Z')]
    monkeypatch.setattr(sync, 'upstream_commit', lambda _run, tag: tag)
    monkeypatch.setattr(sync, 'is_ancestor',
                        lambda _run, commit, ref='HEAD': (commit, ref) == ('v1', 'v2'))

    selected = sync.mainline_releases_from_baseline(lambda args, cwd=None: completed(args), releases, releases[0])

    assert [item.tag for item in selected] == ['v1', 'v2']


def test_publish_existing_complete_draft_without_rebuilding(monkeypatch):
    item = release('v1')
    calls = []
    monkeypatch.setattr(sync, 'expected_asset_name', lambda *_: 'addon.zip')
    monkeypatch.setattr(sync, 'build_release_asset', lambda *_args, **_kwargs: pytest.fail('must not rebuild'))

    def run(args, cwd=None):
        calls.append(tuple(args))
        return completed(args)

    assert sync.publish_release(run, 'fork', item, False, fork_state({'addon.zip'}, draft=True)) is True
    assert ('gh', 'release', 'edit', 'v1', '--repo', 'fork', '--draft=false') in calls


def test_existing_fork_tag_rejects_unbackported_upstream_history(monkeypatch):
    item = release('v1')
    monkeypatch.setattr(sync, 'local_tag_commit', lambda *_: 'tag-commit')
    monkeypatch.setattr(sync, 'is_ancestor', lambda _run, commit, ref='HEAD': ref != 'outside')
    monkeypatch.setattr(sync, 'addon_version_at', lambda *_: '1.0')

    with pytest.raises(sync.SyncError, match='unbackported upstream history'):
        sync.validate_existing_fork_tag(lambda args, cwd=None: completed(args), item, 'upstream-commit')


def test_existing_fork_tag_accepts_fork_only_backport_commit(monkeypatch):
    item = release('v1')
    validated = []
    run = runner_for({('git', 'show', '-s', '--format=%(trailers:key=Upstream-Commit,valueonly)', 'tag-commit'):
                      completed('show', stdout='upstream-commit\n')})

    def ancestors(_run, commit, ref='HEAD'):
        return (commit, ref) in {('tag-commit', 'origin/master'), ('upstream-commit', 'origin/master')}

    monkeypatch.setattr(sync, 'local_tag_commit', lambda *_: 'tag-commit')
    monkeypatch.setattr(sync, 'is_ancestor', ancestors)
    monkeypatch.setattr(sync, 'addon_version_at', lambda *_: '1.0')
    monkeypatch.setattr(sync, 'validate_nexus_compatibility_at', lambda *_: validated.append(True))

    sync.validate_existing_fork_tag(run, item, 'upstream-commit')

    assert validated == [True]


def test_replace_addon_version_preserves_xml_formatting():
    xml_text = '<?xml version="1.0"?>\n<addon id="plugin.test" name="Test" version="1.0~beta1">\n  <x/>\n</addon>\n'

    replaced = sync.replace_addon_version(xml_text, '1.0~beta1+cp1')

    assert replaced == xml_text.replace('1.0~beta1', '1.0~beta1+cp1')
    assert '\n  <x/>\n' in replaced
    with pytest.raises(sync.SyncError, match='root version'):
        sync.replace_addon_version('<addon id="plugin.test"/>', '1.0')


def test_prepare_merge_resolves_controlled_conflicts_and_removes_upstream_workflows(monkeypatch, tmp_path):
    repo = tmp_path / 'repo'
    workflow = repo / '.github' / 'workflows'
    scripts = repo / 'scripts'
    workflow.mkdir(parents=True)
    scripts.mkdir(parents=True)
    (workflow / 'upstream-only.yml').write_text('base workflow\n', encoding='utf-8')
    (scripts / 'package.py').write_text('base package\n', encoding='utf-8')
    (scripts / 'sync_upstream_release.py').write_text('base sync\n', encoding='utf-8')
    (repo / 'content.txt').write_text('base\n', encoding='utf-8')

    def git(*args, check=True):
        result = subprocess.run(('git', '-c', 'user.email=test@example.invalid', '-c', 'user.name=Test') + args,
                                cwd=repo, text=True, capture_output=True)
        if check and result.returncode:
            raise AssertionError('git %s failed: %s' % (args, result.stderr))
        return result

    subprocess.run(('git', 'init', '-q', '-b', 'master'), cwd=repo, check=True, capture_output=True)
    git('add', 'content.txt', 'scripts/package.py', 'scripts/sync_upstream_release.py',
        '.github/workflows/upstream-only.yml')
    git('commit', '-qm', 'base')
    git('checkout', '-q', '-b', 'upstream')
    (workflow / 'upstream-only.yml').write_text('upstream workflow\n', encoding='utf-8')
    (scripts / 'package.py').write_text('upstream package\n', encoding='utf-8')
    (scripts / 'sync_upstream_release.py').write_text('upstream sync\n', encoding='utf-8')
    (repo / 'content.txt').write_text('upstream\n', encoding='utf-8')
    git('add', 'content.txt', 'scripts/package.py', 'scripts/sync_upstream_release.py',
        '.github/workflows/upstream-only.yml')
    git('commit', '-qm', 'upstream changes')
    upstream_commit = git('rev-parse', 'HEAD').stdout.strip()
    git('checkout', '-q', 'master')
    (workflow / 'upstream-only.yml').unlink()
    (scripts / 'package.py').write_text('fork package\n', encoding='utf-8')
    git('add', 'scripts/package.py', '.github/workflows/upstream-only.yml')
    git('commit', '-qm', 'fork controls files')

    def run(args, cwd=None):
        return subprocess.run(args, cwd=cwd or repo, text=True, capture_output=True, check=False)

    monkeypatch.chdir(repo)
    sync.prepare_merge(run, release('v1'), upstream_commit)

    assert not (workflow / 'upstream-only.yml').exists()
    assert (scripts / 'package.py').read_text(encoding='utf-8') == 'fork package\n'
    assert (scripts / 'sync_upstream_release.py').read_text(encoding='utf-8') == 'base sync\n'
    assert (repo / 'content.txt').read_text(encoding='utf-8') == 'upstream\n'
    assert sync.conflicted_paths(run) == []


def test_prepare_merge_lets_upstream_win_only_the_addon_version(monkeypatch, tmp_path):
    repo = tmp_path / 'repo'
    repo.mkdir()

    def git(*args, check=True):
        result = subprocess.run(('git', '-c', 'user.email=test@example.invalid', '-c', 'user.name=Test') + args,
                                cwd=repo, text=True, capture_output=True)
        if check and result.returncode:
            raise AssertionError('git %s failed: %s' % (args, result.stderr))
        return result

    def write_addon(version, adaptive, extra=''):
        (repo / 'plugin.video.youtube').mkdir(exist_ok=True)
        (repo / 'plugin.video.youtube' / 'addon.xml').write_text(
            '<?xml version="1.0"?>\n'
            '<addon id="plugin.video.youtube" name="YouTube" version="%s">\n'
            '  <requires>\n'
            '    <import addon="inputstream.adaptive" version="%s"/>\n'
            '%s'
            '  </requires>\n'
            '</addon>\n' % (version, adaptive, extra), encoding='utf-8')

    subprocess.run(('git', 'init', '-q', '-b', 'master'), cwd=repo, check=True, capture_output=True)
    write_addon('1.0.0', '21.0.0')
    git('add', 'plugin.video.youtube/addon.xml')
    git('commit', '-qm', 'base upstream')
    git('checkout', '-q', '-b', 'upstream')
    write_addon('1.0.1', '21.0.0')
    git('commit', '-qam', 'upstream release')
    upstream_commit = git('rev-parse', 'HEAD').stdout.strip()
    git('checkout', '-q', 'master')
    write_addon('1.0.0+cp1', '20.3.14', '    <import addon="inputstream.ffmpegdirect" version="20.5.0"/>\n')
    git('commit', '-qam', 'fork patch release')

    def run(args, cwd=None):
        return subprocess.run(args, cwd=cwd or repo, text=True, capture_output=True, check=False)

    monkeypatch.chdir(repo)
    sync.prepare_merge(run, release('v1.0.1'), upstream_commit)

    merged = (repo / 'plugin.video.youtube' / 'addon.xml').read_text(encoding='utf-8')
    assert 'version="1.0.1"' in merged
    assert 'inputstream.adaptive" version="20.3.14"' in merged
    assert 'inputstream.ffmpegdirect" version="20.5.0"' in merged
    assert '<<<<<<<' not in merged
    assert sync.conflicted_paths(run) == []


def test_parse_validated_releases_round_trip_and_rejects_invalid():
    entries = [sync.ValidatedRelease('v1', 'commit', 'tree')]
    payload = json.dumps([entry._asdict() for entry in entries])

    assert sync.parse_validated_releases(payload) == entries
    with pytest.raises(sync.SyncError, match='invalid'):
        sync.parse_validated_releases('not json')


def test_publish_validated_sync_uses_exact_validated_entry(monkeypatch):
    baseline = release('v0', '2025-12-31T00:00:00Z')
    item = release('v1')
    entry = sync.ValidatedRelease('v1', 'commit-v1', 'tree')
    events = []
    payload = json.dumps([entry._asdict()])
    monkeypatch.setattr(sync, 'ensure_ready', lambda *_: None)
    monkeypatch.setattr(sync, 'ensure_upstream_tags', lambda *_: None)
    monkeypatch.setattr(sync, 'upstream_releases', lambda *_: [baseline, item])
    monkeypatch.setattr(sync, 'upstream_commit', lambda _run, tag: 'commit-' + tag)
    monkeypatch.setattr(sync, 'fork_release_state', lambda *_: None)
    monkeypatch.setattr(sync, 'fork_tag_exists', lambda *_: False)
    monkeypatch.setattr(sync, 'upstream_commit_incorporated', lambda _run, commit: commit == 'commit-v0')
    def merged(_run, _item, actual):
        events.append(('merge', actual))
        return ['README.md']

    def published(*_args, **kwargs):
        events.append(('publish', kwargs.get('controlled_paths')))
        return True

    monkeypatch.setattr(sync, 'merge_validated_release', merged)
    monkeypatch.setattr(sync, 'tag_and_push', lambda *_args, **kwargs: events.append('push'))
    monkeypatch.setattr(sync, 'publish_release', published)

    assert sync.publish_validated_sync(payload, run=lambda args, cwd=None: completed(args)) == 1
    assert events == [('merge', entry), 'push', ('publish', ['README.md'])]


def test_publish_validated_sync_rejects_a_moved_upstream_tag(monkeypatch):
    item = release('v1')
    entry = sync.ValidatedRelease('v1', 'validated-commit', 'tree')
    payload = json.dumps([entry._asdict()])
    monkeypatch.setattr(sync, 'ensure_ready', lambda *_: None)
    monkeypatch.setattr(sync, 'ensure_upstream_tags', lambda *_: None)
    monkeypatch.setattr(sync, 'upstream_releases', lambda *_: [item])
    monkeypatch.setattr(sync, 'upstream_commit', lambda *_: 'moved-commit')

    with pytest.raises(sync.SyncError, match='moved after validation'):
        sync.publish_validated_sync(payload, run=lambda args, cwd=None: completed(args))


def test_true_merge_chain_handles_sequential_upstream_edits(monkeypatch, tmp_path):
    repo = tmp_path / 'repo'
    repo.mkdir()

    def git(*args, check=True):
        result = subprocess.run(('git', '-c', 'user.email=test@example.invalid', '-c', 'user.name=Test') + args,
                                cwd=repo, text=True, capture_output=True)
        if check and result.returncode:
            raise AssertionError('git %s failed: %s' % (args, result.stderr))
        return result

    def commit_file(name, content, message):
        (repo / name).write_text(content, encoding='utf-8')
        git('add', name)
        git('commit', '-qm', message)
        return git('rev-parse', 'HEAD').stdout.strip()

    subprocess.run(('git', 'init', '-q', '-b', 'master'), cwd=repo, check=True, capture_output=True)
    (repo / 'changed.txt').write_text('one\n', encoding='utf-8')
    git('add', 'changed.txt')
    git('commit', '-qm', 'upstream beta15')
    beta15 = git('rev-parse', 'HEAD').stdout.strip()
    commit_file('fork.txt', 'fork\n', 'fork Nexus patch')
    git('checkout', '-q', '-b', 'upstream', beta15)
    beta16 = commit_file('changed.txt', 'two\n', 'upstream beta16')
    beta17 = commit_file('changed.txt', 'three\n', 'upstream beta17')
    git('update-ref', 'refs/upstream-master', beta17)
    git('checkout', '-q', 'master')

    def run(args, cwd=None):
        return subprocess.run(args, cwd=cwd or repo, text=True, capture_output=True, check=False)

    monkeypatch.chdir(repo)
    sync.prepare_merge(run, release('v16'), beta16)
    git('commit', '-qm', 'Backport upstream release v16\n\nUpstream-Commit: ' + beta16)
    sync.prepare_merge(run, release('v17'), beta17)
    git('commit', '-qm', 'Backport upstream release v17\n\nUpstream-Commit: ' + beta17)

    assert (repo / 'changed.txt').read_text(encoding='utf-8') == 'three\n'
    assert (repo / 'fork.txt').read_text(encoding='utf-8') == 'fork\n'
    assert sync.upstream_commit_trailer(run, 'HEAD') == beta17
    assert sync.upstream_commit_incorporated(run, beta16)
    assert len(git('rev-list', '--parents', '-n', '1', 'HEAD').stdout.split()) == 3


def test_merge_tree_uncontrolled_conflict_leaves_worktree_unchanged(monkeypatch, tmp_path):
    repo = tmp_path / 'repo'
    repo.mkdir()

    def git(*args, check=True):
        result = subprocess.run(('git', '-c', 'user.email=test@example.invalid', '-c', 'user.name=Test') + args,
                                cwd=repo, text=True, capture_output=True)
        if check and result.returncode:
            raise AssertionError('git %s failed: %s' % (args, result.stderr))
        return result

    subprocess.run(('git', 'init', '-q', '-b', 'master'), cwd=repo, check=True, capture_output=True)
    (repo / 'conflicted.txt').write_text('base\n', encoding='utf-8')
    git('add', 'conflicted.txt')
    git('commit', '-qm', 'base')
    git('checkout', '-q', '-b', 'upstream')
    (repo / 'conflicted.txt').write_text('upstream\n', encoding='utf-8')
    git('commit', '-qam', 'upstream')
    upstream = git('rev-parse', 'HEAD').stdout.strip()
    git('checkout', '-q', 'master')
    (repo / 'conflicted.txt').write_text('fork\n', encoding='utf-8')
    git('commit', '-qam', 'fork')
    before_status = git('status', '--porcelain').stdout

    def run(args, cwd=None):
        return subprocess.run(args, cwd=cwd or repo, text=True, capture_output=True, check=False)

    monkeypatch.chdir(repo)
    with pytest.raises(sync.SyncError, match='conflicts: conflicted.txt'):
        sync.prepare_merge(run, release('v1'), upstream)

    assert (repo / 'conflicted.txt').read_text(encoding='utf-8') == 'fork\n'
    assert git('status', '--porcelain').stdout == before_status


def test_controlled_conflict_is_not_reported_or_normalized_when_real_conflict_aborts(monkeypatch):
    run = runner_for({
        ('git', 'merge', '--no-ff', '--no-commit', 'upstream-commit'): completed('merge', 1, stderr='conflict'),
        ('git', 'diff', '--name-only', '--diff-filter=U'): completed(
            'diff', stdout='content.txt\n.github/workflows/ci.yml\n'),
    })
    normalized = []
    monkeypatch.setattr(sync, 'normalize_fork_controlled_paths', lambda *_: normalized.append(True))

    with pytest.raises(sync.SyncError) as error:
        sync.prepare_merge(run, release('v1'), 'upstream-commit')

    assert 'content.txt' in str(error.value)
    assert '.github/workflows/ci.yml' not in str(error.value)
    assert normalized == []


def test_merge_validated_release_recreates_exact_tree(monkeypatch):
    run = runner_for({('git', 'write-tree'): completed('write-tree', stdout='validated-tree\n')})
    events = []
    monkeypatch.setattr(sync, 'validate_static_release_state', lambda *_: events.append('static'))
    monkeypatch.setattr(sync, 'normalize_fork_controlled_paths', lambda *_: events.append('normalize'))
    entry = sync.ValidatedRelease('v1', 'upstream-commit', 'validated-tree')

    sync.merge_validated_release(run, release('v1'), entry)

    assert events == ['normalize', 'static']
    assert ('git', 'merge', '--no-ff', '--no-commit', 'upstream-commit') in [call[0] for call in run.calls]
    assert run.calls[-1][0] == (
        'git', 'commit', '--allow-empty', '-m', 'Backport upstream release v1\n\nUpstream-Commit: upstream-commit')


def test_merge_validated_release_rejects_tree_mismatch_before_commit(monkeypatch):
    run = runner_for({('git', 'write-tree'): completed('write-tree', stdout='other-tree\n')})
    monkeypatch.setattr(sync, 'validate_static_release_state', lambda *_: None)
    monkeypatch.setattr(sync, 'normalize_fork_controlled_paths', lambda *_: None)
    entry = sync.ValidatedRelease('v1', 'upstream-commit', 'validated-tree')

    with pytest.raises(sync.SyncError, match='does not match the validated tree'):
        sync.merge_validated_release(run, release('v1'), entry)

    commands = [call[0] for call in run.calls]
    assert ('git', 'merge', '--abort') in commands
    assert not any(command[:2] == ('git', 'commit') for command in commands)


def test_publish_validated_sync_does_not_publish_when_push_is_rejected(monkeypatch):
    baseline = release('v0', '2025-12-31T00:00:00Z')
    item = release('v1')
    entry = sync.ValidatedRelease('v1', 'commit-v1', 'tree')
    payload = json.dumps([entry._asdict()])
    events = []
    push = ('git', 'push', '--atomic', 'origin', 'HEAD:refs/heads/master', 'refs/tags/v1:refs/tags/v1')
    run = runner_for({('git', 'rev-parse', 'HEAD'): completed('rev-parse', stdout='head\n'),
                      ('git', 'rev-parse', '--verify', 'refs/tags/v1^{commit}'): completed('tag', 1),
                      push: completed('push', 1, stderr='denied')})
    monkeypatch.setattr(sync, 'ensure_ready', lambda *_: None)
    monkeypatch.setattr(sync, 'ensure_upstream_tags', lambda *_: None)
    monkeypatch.setattr(sync, 'upstream_releases', lambda *_: [baseline, item])
    monkeypatch.setattr(sync, 'upstream_commit', lambda _run, tag: 'commit-' + tag)
    monkeypatch.setattr(sync, 'fork_release_state', lambda *_: None)
    monkeypatch.setattr(sync, 'fork_tag_exists', lambda *_: False)
    monkeypatch.setattr(sync, 'upstream_commit_incorporated', lambda _run, commit: commit == 'commit-v0')
    monkeypatch.setattr(sync, 'merge_validated_release', lambda *_: None)
    monkeypatch.setattr(sync, 'publish_release', lambda *_args, **_kwargs: events.append('publish'))

    with pytest.raises(sync.SyncError, match='denied'):
        sync.publish_validated_sync(payload, run=run)

    assert events == []
    assert push in [call[0] for call in run.calls]


def test_isolated_python_ignores_shadowing_modules_in_scripts(tmp_path):
    scripts = tmp_path / 'scripts'
    scripts.mkdir()
    shutil.copy2(os.path.join(ROOT, 'scripts', 'sync_upstream_release.py'), scripts / 'sync_upstream_release.py')
    shutil.copy2(os.path.join(ROOT, 'scripts', 'package.py'), scripts / 'package.py')
    marker = tmp_path / 'shadowed'
    (scripts / 'json.py').write_text('open(%r, "w").write("shadowed")\n' % str(marker), encoding='utf-8')

    result = subprocess.run(('python3', '-I', 'scripts/sync_upstream_release.py', '--help'),
                            cwd=tmp_path, text=True, capture_output=True, check=False)

    assert result.returncode == 0
    assert not marker.exists()


def test_explicit_tag_must_descend_from_incorporated_baseline(monkeypatch):
    releases = [release('v1'), release('v2', '2026-01-02T00:00:00Z')]
    monkeypatch.setattr(sync, 'upstream_releases', lambda *_: releases)
    monkeypatch.setattr(sync, 'upstream_commit', lambda _run, tag: tag)
    monkeypatch.setattr(sync, 'upstream_commit_incorporated', lambda _run, commit: commit == 'v1')
    monkeypatch.setattr(sync, 'is_ancestor',
                        lambda _run, commit, ref='HEAD': (commit, ref) in {('v1', 'v2'), ('v1', 'v1')})

    selected, baseline = sync.choose_releases(lambda args, cwd=None: completed(args), 'upstream', 'v2')

    assert [item.tag for item in selected] == ['v2']
    assert baseline.tag == 'v1'


def test_explicit_old_line_tag_is_rejected(monkeypatch):
    releases = [release('v1'), release('v2', '2026-01-02T00:00:00Z')]
    monkeypatch.setattr(sync, 'upstream_releases', lambda *_: releases)
    monkeypatch.setattr(sync, 'upstream_commit', lambda _run, tag: tag)
    monkeypatch.setattr(sync, 'upstream_commit_incorporated', lambda _run, commit: commit == 'v2')
    monkeypatch.setattr(sync, 'is_ancestor', lambda *_args, **_kwargs: False)

    with pytest.raises(sync.SyncError, match='refusing to downgrade'):
        sync.choose_releases(lambda args, cwd=None: completed(args), 'upstream', 'v1')


def test_validate_sync_reports_releases_validated_before_a_later_failure(monkeypatch, tmp_path):
    old = release('v1')
    good = release('v2', '2026-01-02T00:00:00Z')
    bad = release('v3', '2026-01-03T00:00:00Z')
    output_path = tmp_path / 'github-output'
    monkeypatch.setenv('GITHUB_OUTPUT', str(output_path))
    monkeypatch.setattr(sync, 'ensure_ready', lambda *_: None)
    monkeypatch.setattr(sync, 'ensure_upstream_tags', lambda *_: None)
    monkeypatch.setattr(sync, 'upstream_releases', lambda *_: [old, good, bad])
    monkeypatch.setattr(sync, 'upstream_commit', lambda _run, tag: tag)
    monkeypatch.setattr(sync, 'upstream_commit_incorporated', lambda _run, commit: commit == 'v1')
    monkeypatch.setattr(sync, 'is_ancestor', lambda _run, commit, ref='HEAD': commit == 'v1')
    monkeypatch.setattr(sync, 'fork_release_state',
                        lambda _run, _repo, tag: fork_state({'v1.zip'}) if tag == 'v1' else None)
    monkeypatch.setattr(sync, 'fork_tag_exists', lambda _run, tag: tag == 'v1')
    monkeypatch.setattr(sync, 'fetch_fork_tag', lambda *_: None)
    monkeypatch.setattr(sync, 'validate_existing_fork_tag', lambda *_: None)
    monkeypatch.setattr(sync, 'expected_asset_name', lambda *_: 'v1.zip')

    def merge(_run, item, _commit):
        if item.tag == 'v3':
            raise sync.SyncError('bad release')
        return None

    monkeypatch.setattr(sync, 'merge_release', merge)
    monkeypatch.setattr(sync, 'validated_entry',
                        lambda _run, item, commit, ref='HEAD':
                        sync.ValidatedRelease(item.tag, commit, 'tree-' + item.tag))

    with pytest.raises(sync.SyncError, match='bad release'):
        sync.validate_sync(run=lambda args, cwd=None: completed(args))

    lines = output_path.read_text(encoding='utf-8').splitlines()
    assert 'count=1' in lines
    payload = next(line.removeprefix('releases=') for line in lines if line.startswith('releases='))
    entries = json.loads(payload)
    assert [entry['tag'] for entry in entries] == ['v2']


def test_sync_workflow_runs_after_master_pushes_and_on_schedule():
    workflow_path = os.path.join(ROOT, '.github', 'workflows', 'sync-upstream-release.yml')
    with open(workflow_path, encoding='utf-8') as handle:
        workflow = handle.read()

    assert '  push:\n    branches: [master]\n' in workflow
    assert '  schedule:\n' in workflow
    assert '  workflow_dispatch:\n' in workflow


def test_workflow_publish_job_can_use_outputs_from_a_failed_validation_job():
    workflow_path = os.path.join(ROOT, '.github', 'workflows', 'sync-upstream-release.yml')
    with open(workflow_path, encoding='utf-8') as handle:
        workflow = handle.read()

    publish_condition = next(line.split('if:', 1)[1].strip() for line in workflow.splitlines()
                             if line.strip().startswith('if:') and 'needs.validate.outputs.count' in line)
    assert '!cancelled()' in publish_condition
    assert "needs.validate.outputs.count != ''" in publish_condition
    assert "needs.validate.outputs.count != '0'" in publish_condition


def test_github_asset_name_matches_platform_normalization():
    assert sync.github_asset_name('plugin.video.youtube-8.0.0~beta15.zip') == 'plugin.video.youtube-8.0.0.beta15.zip'
    assert sync.github_asset_name('name with spaces.zip') == 'name.with.spaces.zip'
    assert sync.github_asset_name('many!!! separators.zip') == 'many.separators.zip'
    assert sync.github_asset_name('..hidden.zip') == 'default.hidden.zip'
    assert sync.github_asset_name('café.zip') == 'cafe.zip'
    with pytest.raises(sync.SyncError, match='no usable characters'):
        sync.github_asset_name('！！！')


def test_expected_asset_name_uses_github_normalized_name():
    run = runner_for({('git', 'show', 'refs/tags/v1:plugin.video.youtube/addon.xml'):
                      completed('show', stdout='<addon id="plugin.video.youtube" version="8.0.0~beta15"/>')})

    assert sync.expected_asset_name(run, 'v1') == 'plugin.video.youtube-8.0.0.beta15.zip'


def test_publish_release_recognizes_github_normalized_asset_without_reupload(monkeypatch):
    item = release('v1')
    run = runner_for({('git', 'show', 'refs/tags/v1:plugin.video.youtube/addon.xml'):
                      completed('show', stdout='<addon id="plugin.video.youtube" version="8.0.0~beta15"/>')})
    monkeypatch.setattr(sync, 'build_release_asset', lambda *_args, **_kwargs: pytest.fail('must not rebuild'))

    assert sync.publish_release(run, 'fork', item, False,
                                fork_state({'plugin.video.youtube-8.0.0.beta15.zip'})) is False


def test_build_release_asset_uses_github_normalized_filename(tmp_path):
    repo = tmp_path / 'repo'
    addon = repo / 'plugin.video.youtube'
    scripts = repo / 'scripts'
    addon.mkdir(parents=True)
    scripts.mkdir()
    shutil.copy2(os.path.join(ROOT, 'scripts', 'package.py'), scripts / 'package.py')
    (addon / 'addon.xml').write_text('<addon id="plugin.video.youtube" version="8.0.0~beta15"/>', encoding='utf-8')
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

    assert os.path.basename(target) == 'plugin.video.youtube-8.0.0.beta15.zip'
    assert os.path.exists(target)


def test_existing_fork_tag_rejects_upstream_release_without_true_ancestry(monkeypatch):
    item = release('v1')

    def ancestors(_run, commit, ref='HEAD'):
        return (commit, ref) == ('tag-commit', 'origin/master')

    monkeypatch.setattr(sync, 'local_tag_commit', lambda *_: 'tag-commit')
    monkeypatch.setattr(sync, 'is_ancestor', ancestors)
    monkeypatch.setattr(sync, 'upstream_commit_trailer', lambda *_: 'upstream-commit')

    with pytest.raises(sync.SyncError, match='not true-merged'):
        sync.validate_existing_fork_tag(lambda args, cwd=None: completed(args), item, 'upstream-commit')


def test_publish_checkout_uses_workflow_capable_token_with_github_token_fallback():
    workflow_path = os.path.join(ROOT, '.github', 'workflows', 'sync-upstream-release.yml')
    with open(workflow_path, encoding='utf-8') as handle:
        workflow = handle.read()

    assert 'token: ${{ secrets.UPSTREAM_SYNC_TOKEN || secrets.GITHUB_TOKEN }}' in workflow
    assert 'GH_TOKEN: ${{ secrets.UPSTREAM_SYNC_TOKEN || secrets.GITHUB_TOKEN }}' in workflow


def test_merge_validated_release_preserves_true_upstream_parent(monkeypatch, tmp_path):
    repo = tmp_path / 'repo'
    repo.mkdir()

    def git(*args, check=True):
        result = subprocess.run(('git', '-c', 'user.email=test@example.invalid', '-c', 'user.name=Test') + args,
                                cwd=repo, text=True, capture_output=True)
        if check and result.returncode:
            raise AssertionError('git %s failed: %s' % (args, result.stderr))
        return result

    subprocess.run(('git', 'init', '-q', '-b', 'master'), cwd=repo, check=True, capture_output=True)
    (repo / 'changed.txt').write_text('base\n', encoding='utf-8')
    git('add', 'changed.txt')
    git('commit', '-qm', 'base')
    git('checkout', '-q', '-b', 'upstream')
    (repo / 'changed.txt').write_text('upstream\n', encoding='utf-8')
    git('commit', '-qam', 'upstream release')
    upstream_commit = git('rev-parse', 'HEAD').stdout.strip()
    git('checkout', '-q', 'master')
    (repo / 'fork.txt').write_text('fork\n', encoding='utf-8')
    git('add', 'fork.txt')
    git('commit', '-qm', 'fork patch')
    pre_merge_head = git('rev-parse', 'HEAD').stdout.strip()

    def run(args, cwd=None):
        return subprocess.run(args, cwd=cwd or repo, text=True, capture_output=True, check=False)

    monkeypatch.chdir(repo)
    item = release('v1')
    sync.prepare_merge(run, item, upstream_commit)
    validated_tree = git('write-tree').stdout.strip()
    sync.abort_merge(run)
    assert git('rev-parse', 'HEAD').stdout.strip() == pre_merge_head

    monkeypatch.setattr(sync, 'validate_static_release_state', lambda *_: None)
    entry = sync.ValidatedRelease('v1', upstream_commit, validated_tree)
    sync.merge_validated_release(run, item, entry)

    parents = git('show', '-s', '--format=%P', 'HEAD').stdout.split()
    assert parents[0] == pre_merge_head
    assert parents[1] == upstream_commit
    assert git('write-tree').stdout.strip() == validated_tree


def test_fork_owned_release_files_are_controlled():
    for path in ('README.md', 'docs/FORK.md', 'scripts/package.py', 'tests/test_package.py',
                 'tests/test_patch_release.py', 'tests/test_sync_upstream_release.py'):
        assert path in sync.FORK_CONTROLLED_PATHS


def test_incorporation_accepts_explicit_fork_merge_without_trailer():
    commit = 'upstream-commit'
    fork_merge = 'fork-merge'
    output = '%s fork-parent %s\nother-merge fork-parent upstream-side-branch\n' % (fork_merge, commit)
    run = runner_for({
        ('git', 'merge-base', '--is-ancestor', commit, 'HEAD'): completed('ancestor'),
        ('git', 'log', '--format=%H %P', '--min-parents=2', 'HEAD', '--not', 'refs/upstream-master'):
        completed('log', stdout=output),
    })

    assert sync.upstream_commit_incorporated(run, commit)


def test_true_ancestry_without_explicit_fork_merge_is_not_an_incorporated_release():
    commit = 'upstream-commit'
    run = runner_for({
        ('git', 'merge-base', '--is-ancestor', commit, 'HEAD'): completed('ancestor'),
        ('git', 'log', '--format=%H %P', '--min-parents=2', 'HEAD', '--not', 'refs/upstream-master'):
        completed('log', stdout='fork-merge fork-parent some-side-branch\n'),
    })

    assert not sync.upstream_commit_incorporated(run, commit)


def test_manual_merge_without_trailer_is_boundary_but_incidental_older_release_is_not(monkeypatch, tmp_path):
    repo = tmp_path / 'repo'
    repo.mkdir()

    def git(*args, check=True):
        result = subprocess.run(('git', '-c', 'user.email=test@example.invalid', '-c', 'user.name=Test') + args,
                                cwd=repo, text=True, capture_output=True)
        if check and result.returncode:
            raise AssertionError('git %s failed: %s' % (args, result.stderr))
        return result

    subprocess.run(('git', 'init', '-q', '-b', 'master'), cwd=repo, check=True, capture_output=True)
    (repo / 'version.txt').write_text('base\n', encoding='utf-8')
    git('add', 'version.txt')
    git('commit', '-qm', 'base')
    git('checkout', '-q', '-b', 'upstream')
    (repo / 'version.txt').write_text('beta17\n', encoding='utf-8')
    git('commit', '-qam', 'upstream beta17')
    beta17 = git('rev-parse', 'HEAD').stdout.strip()
    (repo / 'version.txt').write_text('beta18\n', encoding='utf-8')
    git('commit', '-qam', 'upstream beta18')
    beta18 = git('rev-parse', 'HEAD').stdout.strip()
    git('update-ref', 'refs/upstream-master', beta18)
    git('checkout', '-q', 'master')
    (repo / 'fork.txt').write_text('fork\n', encoding='utf-8')
    git('add', 'fork.txt')
    git('commit', '-qm', 'fork patch')
    git('merge', '--no-ff', '-m', 'manual upstream beta18 merge', beta18)

    def run(args, cwd=None):
        return subprocess.run(args, cwd=cwd or repo, text=True, capture_output=True, check=False)

    monkeypatch.chdir(repo)
    assert sync.upstream_commit_incorporated(run, beta18)
    assert not sync.upstream_commit_incorporated(run, beta17)
