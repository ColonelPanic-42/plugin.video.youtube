#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-3.0-only
"""Publish an intermediate fork patch release for unreleased commits on master.

The release version is the synchronized upstream version plus a resetting ``+cpN`` suffix. Git tags encode
``~`` as ``-`` because git refs cannot contain tilde. Re-running the script is safe: an already-tagged tree is
only completed when its GitHub release or asset is missing, and a release-commit push does not recurse because
its head exactly matches the release tag.
"""

import argparse
import glob
import importlib.util
import json
import os
import re
import subprocess
import sys
import tempfile
from typing import NamedTuple

_scripts_dir = os.path.dirname(os.path.abspath(__file__))
_spec = importlib.util.spec_from_file_location('sync_upstream_release',
                                               os.path.join(_scripts_dir, 'sync_upstream_release.py'))
sync = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(sync)

FORK_REPO = 'ColonelPanic-42/plugin.video.youtube'
UPSTREAM_REPO = 'anxdpanic/plugin.video.youtube'
BRANCH = 'master'
PATCH_VERSION_RE = re.compile(r'^(?P<base>.+)\+cp(?P<number>[1-9][0-9]*)$')


class PatchReleasePlan(NamedTuple):
    action: str  # 'bump' or 'publish-current'
    base_version: str
    version: str
    tag: str
    previous_tag: str


def default_runner(args, cwd=None):
    return subprocess.run(args, cwd=cwd, text=True, capture_output=True, check=False)


def split_patch_version(version):
    """(upstream base version, patch number); number zero means no patch suffix."""
    match = PATCH_VERSION_RE.match(version)
    if match:
        return match.group('base'), int(match.group('number'))
    if '+cp' in version:
        raise sync.SyncError('add-on version has a malformed patch suffix: %s' % version)
    return version, 0


def patched_version(base, number):
    if number < 1:
        raise sync.SyncError('patch numbers start at 1')
    return '%s+cp%d' % (base, number)


def tag_for_version(version):
    """The git-safe tag for an add-on version ('~' is not allowed in git refs)."""
    return 'v' + version.replace('~', '-')


def previous_patch_tag(base_version, number):
    if number <= 1:
        return tag_for_version(base_version)
    return tag_for_version(patched_version(base_version, number - 1))


def head_commit(run):
    return sync.run_checked(run, ('git', 'rev-parse', 'HEAD')).strip()


def release_complete(run, fork_repo, tag):
    state = sync.fork_release_state(run, fork_repo, tag)
    return (state is not None and not state.draft and
            sync.expected_asset_name(run, tag) in state.assets)


def plan_patch_release(run, fork_repo=FORK_REPO):
    """Return the release required at HEAD, or None when HEAD is already released."""
    version = sync.addon_version_in_worktree()
    base_version, number = split_patch_version(version)
    current_tag = tag_for_version(version)
    current_tag_commit = sync.local_tag_commit(run, current_tag)
    head = head_commit(run)

    if number and current_tag_commit == head:
        if release_complete(run, fork_repo, current_tag):
            return None
        return PatchReleasePlan('publish-current', base_version, version, current_tag,
                                previous_patch_tag(base_version, number))
    if number and not current_tag_commit:
        # This both recovers an interrupted release commit and batches any commits made since that interruption.
        return PatchReleasePlan('publish-current', base_version, version, current_tag,
                                previous_patch_tag(base_version, number))
    if not current_tag_commit:
        raise sync.SyncError('upstream base release tag %s is missing; synchronize it before patch releases' %
                             current_tag)
    if not number and head == current_tag_commit:
        return None

    next_number = number + 1
    next_version = patched_version(base_version, next_number)
    return PatchReleasePlan('bump', base_version, next_version, tag_for_version(next_version), current_tag)


def generated_notes(run, fork_repo, tag, previous_tag):
    command = ('gh', 'api', 'repos/%s/releases/generate-notes' % fork_repo,
               '-f', 'tag_name=%s' % tag, '-f', 'previous_tag_name=%s' % previous_tag)
    payload = json.loads(sync.run_checked(run, command))
    body = payload.get('body')
    if not isinstance(body, str):
        raise sync.SyncError('GitHub generated release notes were malformed')
    return body.strip()


def upstream_notes(run, upstream_repo, base_version):
    base_tag = tag_for_version(base_version)
    output = sync.run_checked(run, ('gh', 'release', 'view', base_tag, '--repo', upstream_repo,
                                    '--json', 'body,isPrerelease'))
    payload = json.loads(output)
    body = payload.get('body')
    if not isinstance(body, str) or not isinstance(payload.get('isPrerelease'), bool):
        raise sync.SyncError('upstream release notes for %s were malformed' % base_tag)
    return body.strip(), payload['isPrerelease']


def patch_release_notes(run, plan, fork_repo=FORK_REPO, upstream_repo=UPSTREAM_REPO):
    generated = generated_notes(run, fork_repo, plan.tag, plan.previous_tag)
    upstream_body, prerelease = upstream_notes(run, upstream_repo, plan.base_version)
    base_tag = tag_for_version(plan.base_version)
    patch_label = plan.version[len(plan.base_version):]
    notes = ('## Fork patch `%s`\n\n%s\n\n---\n\n## Upstream `%s`\n\n%s' %
             (patch_label, generated or '_No pull requests found._', base_tag,
              upstream_body or '_No upstream release notes._'))
    return notes, prerelease


def write_patch_version(version):
    with open(sync.ADDON_XML, encoding='utf-8') as handle:
        xml_text = handle.read()
    with open(sync.ADDON_XML, 'w', encoding='utf-8') as handle:
        handle.write(sync.replace_addon_version(xml_text, version))


def validate_patch_tree(run):
    sync.validate_nexus_compatibility_in_worktree()
    sync.validate(run)


def package_patch_release(run, package_dir):
    sync.run_checked(run, ('python3', 'scripts/package.py', '--output', package_dir))
    archives = glob.glob(os.path.join(package_dir, 'plugin.video.youtube-*.zip'))
    if len(archives) != 1:
        raise sync.SyncError('expected one packaged patch zip, found %d' % len(archives))
    return archives[0]


def create_or_complete_release(run, fork_repo, plan, asset, notes_path, prerelease):
    state = sync.fork_release_state(run, fork_repo, plan.tag)
    if state is None:
        command = ['gh', 'release', 'create', plan.tag, asset, '--repo', fork_repo,
                   '--title', plan.tag, '--notes-file', notes_path]
        if prerelease:
            command.append('--prerelease')
        sync.run_checked(run, command)
        print('published patch release %s' % plan.tag)
        return
    expected_asset = sync.github_asset_name(os.path.basename(asset))
    if expected_asset not in state.assets:
        sync.run_checked(run, ('gh', 'release', 'upload', plan.tag, asset, '--repo', fork_repo))
        print('added missing asset to patch release %s' % plan.tag)
    if state.draft:
        sync.run_checked(run, ('gh', 'release', 'edit', plan.tag, '--repo', fork_repo, '--draft=false'))
        print('published existing draft patch release %s' % plan.tag)


def publish_patch_release(run=default_runner, fork_repo=FORK_REPO, upstream_repo=UPSTREAM_REPO,
                          branch=BRANCH, dry_run=False):
    sync.ensure_ready(run, branch)
    sync.run_checked(run, ('git', 'fetch', 'origin', '+refs/tags/*:refs/tags/*'))
    plan = plan_patch_release(run, fork_repo)
    if plan is None:
        print('HEAD is already released; no patch release is needed')
        return False
    print('patch release plan: %s %s (%s)' % (plan.action, plan.version, plan.tag))
    if dry_run:
        return True

    if plan.action == 'bump':
        write_patch_version(plan.version)
    validate_patch_tree(run)
    notes, prerelease = patch_release_notes(run, plan, fork_repo, upstream_repo)
    with tempfile.TemporaryDirectory() as workspace:
        asset = package_patch_release(run, os.path.join(workspace, 'package'))
        notes_path = os.path.join(workspace, 'release-notes.md')
        with open(notes_path, 'w', encoding='utf-8') as notes_file:
            notes_file.write(notes)
        if plan.action == 'bump':
            sync.run_checked(run, ('git', 'add', '--', sync.ADDON_XML))
            sync.run_checked(run, ('git', 'commit', '-m', 'Release patch %s' % plan.version,
                                   '-m', 'Patch-Base: %s' % plan.base_version))
            sync.run_checked(run, ('git', 'tag', '-a', plan.tag, '-F', notes_path))
            sync.run_checked(run, ('git', 'push', '--atomic', 'origin', 'HEAD:refs/heads/%s' % branch,
                                   'refs/tags/%s:refs/tags/%s' % (plan.tag, plan.tag)))
        elif not sync.local_tag_commit(run, plan.tag):
            sync.run_checked(run, ('git', 'tag', '-a', plan.tag, '-F', notes_path))
            sync.run_checked(run, ('git', 'push', 'origin', 'refs/tags/%s:refs/tags/%s' % (plan.tag, plan.tag)))
        create_or_complete_release(run, fork_repo, plan, asset, notes_path, prerelease)
    return True


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument('--fork-repo', default=FORK_REPO)
    parser.add_argument('--upstream-repo', default=UPSTREAM_REPO)
    parser.add_argument('--branch', default=BRANCH)
    parser.add_argument('--dry-run', action='store_true')
    args = parser.parse_args(argv)
    try:
        publish_patch_release(fork_repo=args.fork_repo, upstream_repo=args.upstream_repo,
                              branch=args.branch, dry_run=args.dry_run)
    except sync.SyncError as exc:
        print('error: %s' % exc, file=sys.stderr)
        return 1
    return 0


if __name__ == '__main__':
    sys.exit(main())
