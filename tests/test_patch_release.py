import importlib.util
import json
import os
import subprocess
import zipfile

import pytest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
_spec = importlib.util.spec_from_file_location('patch_release', os.path.join(ROOT, 'scripts', 'patch_release.py'))
patch = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(patch)
sync = patch.sync


def completed(stdout='', returncode=0, stderr=''):
    return subprocess.CompletedProcess((), returncode, stdout=stdout, stderr=stderr)


def test_patch_version_parsing_and_tag_encoding_boundaries():
    assert patch.split_patch_version('8.0.0~beta17') == ('8.0.0~beta17', 0)
    assert patch.split_patch_version('8.0.0~beta17+cp12') == ('8.0.0~beta17', 12)
    assert patch.patched_version('8.0.0~beta17', 1) == '8.0.0~beta17+cp1'
    assert patch.tag_for_version('8.0.0~beta17+cp1') == 'v8.0.0-beta17+cp1'
    assert patch.previous_patch_tag('8.0.0~beta17', 1) == 'v8.0.0-beta17'
    assert patch.previous_patch_tag('8.0.0~beta17', 3) == 'v8.0.0-beta17+cp2'
    with pytest.raises(sync.SyncError, match='malformed patch suffix'):
        patch.split_patch_version('8.0.0~beta17+cp0')
    with pytest.raises(sync.SyncError, match='start at 1'):
        patch.patched_version('8.0.0~beta17', 0)


def configure_plan(monkeypatch, version, head, tags, complete=False):
    monkeypatch.setattr(sync, 'addon_version_in_worktree', lambda: version)
    monkeypatch.setattr(sync, 'local_tag_commit', lambda run, tag: tags.get(tag, ''))
    monkeypatch.setattr(patch, 'head_commit', lambda run: head)
    monkeypatch.setattr(patch, 'release_complete', lambda run, repo, tag: complete)


def test_plan_bumps_to_cp1_after_user_commits_on_an_upstream_release(monkeypatch):
    configure_plan(monkeypatch, '8.0.0~beta17', 'new-head', {'v8.0.0-beta17': 'base-head'})

    plan = patch.plan_patch_release(lambda *args: completed())

    assert plan == patch.PatchReleasePlan('bump', '8.0.0~beta17', '8.0.0~beta17+cp1',
                                          'v8.0.0-beta17+cp1', 'v8.0.0-beta17')


def test_plan_increments_an_existing_patch_after_further_user_commits(monkeypatch):
    configure_plan(monkeypatch, '8.0.0~beta17+cp1', 'new-head', {'v8.0.0-beta17+cp1': 'patch-head'})

    plan = patch.plan_patch_release(lambda *args: completed())

    assert plan == patch.PatchReleasePlan('bump', '8.0.0~beta17', '8.0.0~beta17+cp2',
                                          'v8.0.0-beta17+cp2', 'v8.0.0-beta17+cp1')


def test_plan_recovers_an_untagged_patch_version_without_incrementing(monkeypatch):
    configure_plan(monkeypatch, '8.0.0~beta17+cp3', 'batched-head', {})

    plan = patch.plan_patch_release(lambda *args: completed())

    assert plan == patch.PatchReleasePlan('publish-current', '8.0.0~beta17', '8.0.0~beta17+cp3',
                                          'v8.0.0-beta17+cp3', 'v8.0.0-beta17+cp2')


def test_plan_skips_or_repairs_a_tagged_patch_head(monkeypatch):
    configure_plan(monkeypatch, '8.0.0~beta17+cp1', 'patch-head',
                   {'v8.0.0-beta17+cp1': 'patch-head'}, complete=True)
    assert patch.plan_patch_release(lambda *args: completed()) is None

    configure_plan(monkeypatch, '8.0.0~beta17+cp1', 'patch-head',
                   {'v8.0.0-beta17+cp1': 'patch-head'}, complete=False)
    plan = patch.plan_patch_release(lambda *args: completed())
    assert plan.action == 'publish-current'
    assert plan.version == '8.0.0~beta17+cp1'


def test_plan_requires_the_upstream_base_tag_before_patching(monkeypatch):
    configure_plan(monkeypatch, '8.0.0~beta17', 'new-head', {})

    with pytest.raises(sync.SyncError, match='upstream base release tag'):
        patch.plan_patch_release(lambda *args: completed())


def test_patch_release_notes_combine_generated_prs_and_upstream_notes():
    commands = {
        ('gh', 'api', 'repos/fork/repo/releases/generate-notes',
         '-f', 'tag_name=v8.0.0-beta17+cp1', '-f', 'previous_tag_name=v8.0.0-beta17'):
        completed(stdout=json.dumps({'body': '## What\'s Changed\n\n* Fix playback by @user'})),
        ('gh', 'release', 'view', 'v8.0.0-beta17', '--repo', 'upstream/repo',
         '--json', 'body,isPrerelease'):
        completed(stdout=json.dumps({'body': 'Upstream beta notes', 'isPrerelease': True})),
    }

    def runner(args, cwd):
        assert cwd is None
        return commands[tuple(args)]

    plan = patch.PatchReleasePlan('bump', '8.0.0~beta17', '8.0.0~beta17+cp1',
                                  'v8.0.0-beta17+cp1', 'v8.0.0-beta17')
    notes, prerelease = patch.patch_release_notes(runner, plan, 'fork/repo', 'upstream/repo')

    assert prerelease is True
    assert notes.index('## Fork patch `+cp1`') < notes.index('* Fix playback by @user')
    assert notes.index('* Fix playback by @user') < notes.index('## Upstream `v8.0.0-beta17`')
    assert notes.endswith('Upstream beta notes')


def test_patch_release_notes_reject_malformed_github_payloads():
    def generated_bad(args, cwd):
        return completed(stdout='{}')

    plan = patch.PatchReleasePlan('bump', '1.0', '1.0+cp1', 'v1.0+cp1', 'v1.0')
    with pytest.raises(sync.SyncError, match='generated release notes'):
        patch.patch_release_notes(generated_bad, plan, 'fork/repo', 'upstream/repo')

    def upstream_bad(args, cwd):
        if args[1] == 'api':
            return completed(stdout=json.dumps({'body': 'notes'}))
        return completed(stdout=json.dumps({'body': 12, 'isPrerelease': False}))

    with pytest.raises(sync.SyncError, match='upstream release notes'):
        patch.patch_release_notes(upstream_bad, plan, 'fork/repo', 'upstream/repo')


def test_create_or_complete_release_creates_prerelease_with_notes(tmp_path, monkeypatch):
    asset = tmp_path / 'plugin.video.youtube-8.0.0~beta17+cp1.zip'
    asset.write_bytes(b'zip')
    notes = tmp_path / 'notes.md'
    notes.write_text('notes', encoding='utf-8')
    monkeypatch.setattr(sync, 'fork_release_state', lambda run, repo, tag: None)
    calls = []

    def runner(args, cwd):
        calls.append(tuple(args))
        return completed()

    plan = patch.PatchReleasePlan('bump', '8.0.0~beta17', '8.0.0~beta17+cp1',
                                  'v8.0.0-beta17+cp1', 'v8.0.0-beta17')
    patch.create_or_complete_release(runner, 'fork/repo', plan, str(asset), str(notes), True)

    command = calls[0]
    assert command[:4] == ('gh', 'release', 'create', plan.tag)
    assert str(asset) in command
    assert '--prerelease' in command
    assert '--notes-file' in command


def test_create_or_complete_release_uploads_only_a_missing_asset(tmp_path, monkeypatch):
    asset = tmp_path / 'plugin.video.youtube-8.0.0~beta17+cp1.zip'
    asset.write_bytes(b'zip')
    notes = tmp_path / 'notes.md'
    notes.write_text('notes', encoding='utf-8')
    monkeypatch.setattr(sync, 'fork_release_state', lambda run, repo, tag: sync.ForkRelease(frozenset(), False))
    calls = []

    def runner(args, cwd):
        calls.append(tuple(args))
        return completed()

    plan = patch.PatchReleasePlan('publish-current', '8.0.0~beta17', '8.0.0~beta17+cp1',
                                  'v8.0.0-beta17+cp1', 'v8.0.0-beta17')
    patch.create_or_complete_release(runner, 'fork/repo', plan, str(asset), str(notes), True)

    assert calls == [('gh', 'release', 'upload', plan.tag, str(asset), '--repo', 'fork/repo')]


def test_publish_patch_release_commits_tags_pushes_then_creates_release(tmp_path, monkeypatch):
    addon_dir = tmp_path / 'plugin.video.youtube'
    addon_dir.mkdir()
    addon_xml = addon_dir / 'addon.xml'
    addon_xml.write_text('<addon id="plugin.video.youtube" version="8.0.0~beta17" name="YouTube">\n'
                         '  <extension point="xbmc.addon.metadata"><summary>Test</summary></extension>\n'
                         '</addon>\n', encoding='utf-8')
    monkeypatch.chdir(tmp_path)
    plan = patch.PatchReleasePlan('bump', '8.0.0~beta17', '8.0.0~beta17+cp1',
                                  'v8.0.0-beta17+cp1', 'v8.0.0-beta17')
    events = []
    monkeypatch.setattr(sync, 'ensure_ready', lambda run, branch: events.append('ready'))
    monkeypatch.setattr(patch, 'plan_patch_release', lambda run, repo: plan)
    monkeypatch.setattr(patch, 'validate_patch_tree', lambda run: events.append('validate'))
    monkeypatch.setattr(patch, 'patch_release_notes', lambda run, plan, fork, upstream: ('notes', True))
    asset = tmp_path / 'plugin.video.youtube-8.0.0~beta17+cp1.zip'
    asset.write_bytes(b'zip')
    monkeypatch.setattr(patch, 'package_patch_release', lambda run, output: str(asset))
    monkeypatch.setattr(patch, 'create_or_complete_release',
                        lambda run, repo, plan, asset, notes, prerelease: events.append('github-release'))
    calls = []

    def runner(args, cwd):
        calls.append(tuple(args))
        return completed()

    assert patch.publish_patch_release(runner, 'fork/repo', 'upstream/repo') is True

    assert 'version="8.0.0~beta17+cp1"' in addon_xml.read_text(encoding='utf-8')
    assert events == ['ready', 'validate', 'github-release']
    command_names = [call[:2] for call in calls]
    assert ('git', 'fetch') in command_names
    assert ('git', 'commit') in command_names
    assert ('git', 'tag') in command_names
    push_index = next(index for index, call in enumerate(calls) if call[:2] == ('git', 'push'))
    assert '--atomic' in calls[push_index]
    assert 'HEAD:refs/heads/master' in calls[push_index]
    assert 'refs/tags/v8.0.0-beta17+cp1:refs/tags/v8.0.0-beta17+cp1' in calls[push_index]


def test_publish_patch_release_is_idempotent_for_an_already_released_head(monkeypatch):
    monkeypatch.setattr(sync, 'ensure_ready', lambda run, branch: None)
    monkeypatch.setattr(patch, 'plan_patch_release', lambda run, repo: None)
    calls = []

    def runner(args, cwd):
        calls.append(tuple(args))
        return completed()

    assert patch.publish_patch_release(runner) is False
    assert calls == [('git', 'fetch', 'origin', '+refs/tags/*:refs/tags/*')]


def test_patch_workflow_triggers_only_on_master_and_serializes_releases():
    with open(os.path.join(ROOT, '.github', 'workflows', 'patch-release.yml'), encoding='utf-8') as handle:
        workflow = handle.read()

    assert 'branches: [master]' in workflow
    assert 'workflow_dispatch:' in workflow
    assert 'group: patch-release' in workflow
    assert 'cancel-in-progress: false' in workflow
    assert 'contents: write' in workflow
    assert 'python3 -I scripts/patch_release.py' in workflow


def test_package_patch_release_produces_one_zip(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)

    def runner(args, cwd):
        if tuple(args[:3]) == ('python3', 'scripts/package.py', '--output'):
            output = args[3]
            os.makedirs(output, exist_ok=True)
            with zipfile.ZipFile(os.path.join(output, 'plugin.video.youtube-8.0.0-beta17+cp1.zip'), 'w') as archive:
                archive.writestr('plugin.video.youtube/addon.xml', '<addon/>')
            return completed()
        raise AssertionError(args)

    packaged = patch.package_patch_release(runner, str(tmp_path / 'package'))

    assert os.path.basename(packaged) == 'plugin.video.youtube-8.0.0-beta17+cp1.zip'
    assert zipfile.is_zipfile(packaged)
