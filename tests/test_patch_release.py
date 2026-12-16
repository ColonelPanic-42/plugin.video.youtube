import importlib.util
import json
import os
import subprocess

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


def write_addon_xml(path, version):
    addon_dir = path / 'plugin.video.youtube'
    addon_dir.mkdir(exist_ok=True)
    addon_xml = addon_dir / 'addon.xml'
    addon_xml.write_text('<addon id="plugin.video.youtube" version="%s" name="YouTube">\n'
                         '  <extension point="xbmc.addon.metadata"><summary>Test</summary></extension>\n'
                         '</addon>\n' % version, encoding='utf-8')
    return addon_xml


def validated_payload(plan, head='a' * 40, tree='b' * 40):
    return json.dumps(patch.ValidatedPatchRelease(plan.action, plan.base_version, plan.version, plan.tag,
                                                  plan.previous_tag, head, tree)._asdict(),
                      separators=(',', ':'))


def test_validate_patch_tree_hides_github_output_from_untrusted_validation(monkeypatch):
    monkeypatch.setenv('GITHUB_OUTPUT', '/tmp/github-output')
    visible = []
    monkeypatch.setattr(sync, 'validate_nexus_compatibility_in_worktree', lambda: None)
    monkeypatch.setattr(sync, 'validate',
                        lambda run, commands: visible.append(('GITHUB_OUTPUT' not in os.environ, commands)))

    patch.validate_patch_tree(lambda *args: completed())

    assert visible == [(True, sync.LOCAL_VALIDATION_COMMANDS)]
    assert sync.ADDON_CHECKER_COMMAND not in sync.LOCAL_VALIDATION_COMMANDS
    assert sync.VALIDATION_COMMANDS == (sync.ADDON_CHECKER_COMMAND,) + sync.LOCAL_VALIDATION_COMMANDS
    assert os.environ['GITHUB_OUTPUT'] == '/tmp/github-output'


def test_validate_patch_release_reports_the_exact_version_bump_tree(tmp_path, monkeypatch):
    addon_xml = write_addon_xml(tmp_path, '8.0.0~beta17')
    output_path = tmp_path / 'github-output'
    monkeypatch.setenv('GITHUB_OUTPUT', str(output_path))
    monkeypatch.chdir(tmp_path)
    plan = patch.PatchReleasePlan('bump', '8.0.0~beta17', '8.0.0~beta17+cp1',
                                  'v8.0.0-beta17+cp1', 'v8.0.0-beta17')
    events = []
    monkeypatch.setattr(sync, 'ensure_ready', lambda run, branch: events.append('ready'))
    monkeypatch.setattr(patch, 'plan_patch_release', lambda run, repo: plan)
    monkeypatch.setattr(patch, 'validate_patch_tree', lambda run: events.append('validate'))
    monkeypatch.setattr(patch, 'head_commit', lambda run: 'a' * 40)
    calls = []

    def runner(args, cwd):
        calls.append(tuple(args))
        if tuple(args) == ('git', 'write-tree'):
            return completed(stdout='b' * 40 + '\n')
        return completed()

    assert patch.validate_patch_release(runner, 'fork/repo') is True

    assert 'version="8.0.0~beta17+cp1"' in addon_xml.read_text(encoding='utf-8')
    assert events == ['ready', 'validate']
    assert ('git', 'add', '--', sync.ADDON_XML) in calls
    output = output_path.read_text(encoding='utf-8')
    assert 'count=1\n' in output
    payload_line = next(line for line in output.splitlines() if line.startswith('patch='))
    validated = patch.parse_validated_patch_release(payload_line[len('patch='):])
    assert validated.plan == plan
    assert validated.head == 'a' * 40
    assert validated.tree == 'b' * 40


def test_validate_patch_release_is_idempotent_for_an_already_released_head(tmp_path, monkeypatch):
    output_path = tmp_path / 'github-output'
    monkeypatch.setenv('GITHUB_OUTPUT', str(output_path))
    monkeypatch.setattr(sync, 'ensure_ready', lambda run, branch: None)
    monkeypatch.setattr(patch, 'plan_patch_release', lambda run, repo: None)
    calls = []

    def runner(args, cwd):
        calls.append(tuple(args))
        return completed()

    assert patch.validate_patch_release(runner) is False
    assert calls == [('git', 'fetch', 'origin', '+refs/tags/*:refs/tags/*')]
    assert output_path.read_text(encoding='utf-8') == 'count=0\n'


def test_parse_validated_patch_release_rejects_incomplete_or_unsafe_entries():
    plan = patch.PatchReleasePlan('bump', '1.0', '1.0+cp1', 'v1.0+cp1', 'v1.0')
    valid = json.loads(validated_payload(plan))
    assert patch.parse_validated_patch_release(json.dumps(valid)).plan == plan

    for mutation in (
        lambda item: item.pop('tree'),
        lambda item: item.update(action='execute'),
        lambda item: item.update(head='z' * 40),
        lambda item: item.update(tag='bad tag'),
    ):
        broken = dict(valid)
        mutation(broken)
        with pytest.raises(sync.SyncError, match='validated patch release'):
            patch.parse_validated_patch_release(json.dumps(broken))


def test_publish_validated_patch_recreates_tree_then_commits_tags_pushes_and_releases(tmp_path, monkeypatch):
    addon_xml = write_addon_xml(tmp_path, '8.0.0~beta17')
    monkeypatch.chdir(tmp_path)
    plan = patch.PatchReleasePlan('bump', '8.0.0~beta17', '8.0.0~beta17+cp1',
                                  'v8.0.0-beta17+cp1', 'v8.0.0-beta17')
    payload = validated_payload(plan)
    events = []
    monkeypatch.setattr(sync, 'ensure_ready', lambda run, branch: events.append('ready'))
    monkeypatch.setattr(patch, 'plan_patch_release', lambda run, repo: plan)
    monkeypatch.setattr(patch, 'head_commit', lambda run: 'a' * 40)
    monkeypatch.setattr(patch, 'write_tree', lambda run: 'b' * 40)
    monkeypatch.setattr(patch, 'validate_patch_tree',
                        lambda run: pytest.fail('write-capable publication must not execute validation'))
    monkeypatch.setattr(patch, 'patch_release_notes', lambda run, plan, fork, upstream: ('notes', True))
    asset = tmp_path / 'plugin.video.youtube-8.0.0~beta17+cp1.zip'
    asset.write_bytes(b'zip')
    monkeypatch.setattr(sync, 'build_release_asset',
                        lambda run, tag, output: events.append(('package', tag)) or str(asset))
    monkeypatch.setattr(patch, 'create_or_complete_release',
                        lambda run, repo, plan, asset, notes, prerelease: events.append('github-release'))
    calls = []

    def runner(args, cwd):
        calls.append(tuple(args))
        return completed()

    assert patch.publish_validated_patch_release(payload, runner, 'fork/repo', 'upstream/repo') is True

    assert 'version="8.0.0~beta17+cp1"' in addon_xml.read_text(encoding='utf-8')
    assert events == ['ready', ('package', plan.tag), 'github-release']
    command_names = [call[:2] for call in calls]
    assert ('git', 'fetch') in command_names
    assert ('git', 'commit') in command_names
    assert ('git', 'tag') in command_names
    push_index = next(index for index, call in enumerate(calls) if call[:2] == ('git', 'push'))
    assert '--atomic' in calls[push_index]
    assert 'HEAD:refs/heads/master' in calls[push_index]
    assert 'refs/tags/v8.0.0-beta17+cp1:refs/tags/v8.0.0-beta17+cp1' in calls[push_index]


def test_publish_validated_patch_retries_after_the_version_bump_was_pushed(tmp_path, monkeypatch):
    write_addon_xml(tmp_path, '8.0.0~beta17+cp1')
    monkeypatch.chdir(tmp_path)
    original_plan = patch.PatchReleasePlan('bump', '8.0.0~beta17', '8.0.0~beta17+cp1',
                                           'v8.0.0-beta17+cp1', 'v8.0.0-beta17')
    payload = validated_payload(original_plan, head='a' * 40, tree='b' * 40)
    pushed_head = 'c' * 40
    events = []
    monkeypatch.setattr(sync, 'ensure_ready', lambda run, branch: events.append('ready'))
    monkeypatch.setattr(patch, 'head_commit', lambda run: pushed_head)
    monkeypatch.setattr(sync, 'local_tag_commit', lambda run, tag: pushed_head)
    monkeypatch.setattr(patch, 'write_tree', lambda run: 'b' * 40)
    monkeypatch.setattr(patch, 'plan_patch_release',
                        lambda *_: pytest.fail('a pushed-tag retry must not compare the pre-bump plan'))
    monkeypatch.setattr(patch, 'patch_release_notes', lambda run, plan, fork, upstream: ('notes', True))
    asset = tmp_path / 'plugin.video.youtube-8.0.0~beta17+cp1.zip'
    asset.write_bytes(b'zip')
    monkeypatch.setattr(sync, 'build_release_asset',
                        lambda run, tag, output: events.append(('package', tag)) or str(asset))
    monkeypatch.setattr(patch, 'create_or_complete_release',
                        lambda run, repo, plan, asset_path, notes, prerelease:
                        events.append(('release', plan.tag, prerelease)))
    calls = []

    def runner(args, cwd):
        calls.append(tuple(args))
        return completed()

    assert patch.publish_validated_patch_release(payload, runner, 'fork/repo', 'upstream/repo') is True

    assert events == ['ready', ('package', original_plan.tag), ('release', original_plan.tag, True)]
    assert not any(call[:2] in {('git', 'commit'), ('git', 'push')} for call in calls)


def test_publish_retry_recomputes_metadata_controlling_notes_and_prerelease(tmp_path, monkeypatch):
    write_addon_xml(tmp_path, '8.0.0~beta17+cp1')
    monkeypatch.chdir(tmp_path)
    original_plan = patch.PatchReleasePlan('bump', '8.0.0~beta17', '8.0.0~beta17+cp1',
                                           'v8.0.0-beta17+cp1', 'v8.0.0-beta17')
    pushed_head = 'c' * 40
    monkeypatch.setattr(sync, 'ensure_ready', lambda run, branch: None)
    monkeypatch.setattr(patch, 'head_commit', lambda run: pushed_head)
    monkeypatch.setattr(sync, 'local_tag_commit', lambda run, tag: pushed_head)
    monkeypatch.setattr(patch, 'write_tree', lambda run: 'b' * 40)
    monkeypatch.setattr(patch, 'patch_release_notes',
                        lambda *_: pytest.fail('forged metadata must be rejected before notes are generated'))

    valid = validated_payload(original_plan, head='a' * 40, tree='b' * 40)
    for field, value in (('base_version', '8.0.0~beta16'), ('previous_tag', 'v8.0.0-beta16'),
                         ('tag', 'v8.0.0-beta16+cp1')):
        forged = json.loads(valid)
        forged[field] = value
        with pytest.raises(sync.SyncError, match='metadata does not match'):
            patch.publish_validated_patch_release(json.dumps(forged), lambda *args: completed(),
                                                  'fork/repo', 'upstream/repo')


def test_publish_validated_patch_rejects_a_tree_or_head_mismatch(tmp_path, monkeypatch):
    write_addon_xml(tmp_path, '1.0')
    monkeypatch.chdir(tmp_path)
    plan = patch.PatchReleasePlan('bump', '1.0', '1.0+cp1', 'v1.0+cp1', 'v1.0')
    monkeypatch.setattr(sync, 'ensure_ready', lambda run, branch: None)
    monkeypatch.setattr(patch, 'plan_patch_release', lambda run, repo: plan)
    monkeypatch.setattr(patch, 'head_commit', lambda run: 'c' * 40)

    with pytest.raises(sync.SyncError, match='changed between patch validation'):
        patch.publish_validated_patch_release(validated_payload(plan), lambda *args: completed())

    monkeypatch.setattr(patch, 'head_commit', lambda run: 'a' * 40)
    monkeypatch.setattr(patch, 'write_tree', lambda run: 'd' * 40)
    with pytest.raises(sync.SyncError, match='does not match the validated tree'):
        patch.publish_validated_patch_release(validated_payload(plan), lambda *args: completed())


def test_repair_superseded_patch_completes_an_interrupted_cp1_before_cp2(tmp_path, monkeypatch):
    plan = patch.PatchReleasePlan('bump', '8.0.0~beta17', '8.0.0~beta17+cp2',
                                  'v8.0.0-beta17+cp2', 'v8.0.0-beta17+cp1')
    asset = tmp_path / 'cp1.zip'
    asset.write_bytes(b'zip')
    events = []
    monkeypatch.setattr(patch, 'release_complete', lambda run, repo, tag: False)
    monkeypatch.setattr(sync, 'build_release_asset',
                        lambda run, tag, output: events.append(('package', tag)) or str(asset))
    monkeypatch.setattr(patch, 'patch_release_notes',
                        lambda run, repair_plan, fork, upstream: events.append(('notes', repair_plan.version)) or
                        ('repair notes', True))
    monkeypatch.setattr(patch, 'create_or_complete_release',
                        lambda run, repo, repair_plan, asset_path, notes, prerelease:
                        events.append(('release', repair_plan.tag, os.path.basename(asset_path), prerelease)))

    assert patch.repair_superseded_patch(lambda *args: completed(), 'fork/repo', 'upstream/repo', plan,
                                         str(tmp_path)) is True

    assert events == [
        ('package', 'v8.0.0-beta17+cp1'),
        ('notes', '8.0.0~beta17+cp1'),
        ('release', 'v8.0.0-beta17+cp1', 'cp1.zip', True),
    ]


def test_repair_superseded_patch_skips_cp1_and_complete_previous_releases(monkeypatch):
    cp1 = patch.PatchReleasePlan('bump', '1.0', '1.0+cp1', 'v1.0+cp1', 'v1.0')
    assert patch.repair_superseded_patch(lambda *args: completed(), 'fork', 'upstream', cp1, 'unused') is False

    cp2 = patch.PatchReleasePlan('bump', '1.0', '1.0+cp2', 'v1.0+cp2', 'v1.0+cp1')
    monkeypatch.setattr(patch, 'release_complete', lambda run, repo, tag: True)
    monkeypatch.setattr(sync, 'build_release_asset',
                        lambda *_: pytest.fail('a complete previous patch must not be repackaged'))
    assert patch.repair_superseded_patch(lambda *args: completed(), 'fork', 'upstream', cp2, 'unused') is False


def test_patch_workflow_triggers_only_on_master_and_serializes_releases():
    with open(os.path.join(ROOT, '.github', 'workflows', 'patch-release.yml'), encoding='utf-8') as handle:
        workflow = handle.read()

    assert 'branches: [master]' in workflow
    assert 'workflow_dispatch:' in workflow
    assert 'group: patch-release' in workflow
    assert 'cancel-in-progress: false' in workflow
    validate_job = workflow.split('  validate:', 1)[1].split('  publish:', 1)[0]
    publish_job = workflow.split('  publish:', 1)[1]
    assert 'contents: read' in validate_job
    assert 'contents: write' in publish_job
    assert '--validate-only' in validate_job
    assert '--publish-validated' in publish_job
    assert 'requirements-dev.txt' not in publish_job

def test_patch_publication_uses_the_trusted_packager_for_tagged_trees():
    with open(os.path.join(ROOT, 'scripts', 'patch_release.py'), encoding='utf-8') as handle:
        source = handle.read()

    assert 'sync.build_release_asset' in source
    assert "('python3', 'scripts/package.py'" not in source
