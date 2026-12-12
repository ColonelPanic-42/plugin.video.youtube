#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-3.0-only
"""Synchronize published upstream releases into the Nexus backport fork.

The script is intentionally driven by fork tags and GitHub releases rather than by mutable state files. Upstream
release tags are fetched into refs/upstream-tags/* so they never collide with tags created in the fork.
"""

import argparse
import glob
import json
import os
import shutil
import subprocess
import sys
import tempfile
import xml.etree.ElementTree as ET
from datetime import datetime
from typing import NamedTuple

UPSTREAM_REPO = 'anxdpanic/plugin.video.youtube'
UPSTREAM_URL = 'https://github.com/anxdpanic/plugin.video.youtube.git'
FORK_REPO = 'ColonelPanic-42/plugin.video.youtube'
UPSTREAM_REMOTE = 'upstream'
UPSTREAM_TAG_REFS = 'refs/upstream-tags'
ADDON_XML = 'plugin.video.youtube/addon.xml'
# These files are owned by the fork, not upstream. Keeping them out of merges prevents upstream workflow changes from
# entering this fork (which GITHUB_TOKEN could not push anyway) and keeps release packaging on trusted fork code.
FORK_CONTROLLED_PATHS = ('.github/workflows', '.gitea', 'scripts/package.py')

VALIDATION_COMMANDS = (
    # Run the add-on checker first: Python compilation and tests create __pycache__ directories that it warns about.
    ('python3', '-m', 'kodi_addon_checker', '--branch', 'nexus', 'plugin.video.youtube'),
    ('python3', '-m', 'compileall', '-q', 'plugin.video.youtube'),
    ('python3', '-m', 'ruff', 'check', '.'),
    ('python3', '-m', 'pytest', '-q'),
)


class SyncError(RuntimeError):
    """An expected synchronization failure, safe to show in workflow logs."""


class Release(NamedTuple):
    tag: str
    title: str
    body: str
    prerelease: bool
    published_at: datetime


class ForkRelease(NamedTuple):
    assets: frozenset
    draft: bool


def default_runner(args, cwd=None):
    return subprocess.run(args, cwd=cwd, text=True, capture_output=True, check=False)


def _describe(args):
    return ' '.join(str(part) for part in args)


def run_checked(run, args, cwd=None):
    result = run(args, cwd)
    if result.returncode != 0:
        detail = (result.stderr or result.stdout or '').strip()
        raise SyncError('`%s` failed%s' % (_describe(args), ': ' + detail if detail else ''))
    return result.stdout


def succeeded(run, args, cwd=None):
    return run(args, cwd).returncode == 0


def parse_time(value):
    return datetime.fromisoformat(value.replace('Z', '+00:00'))


def parse_releases(payload):
    """Published (not draft) GitHub releases, oldest first."""
    releases = []
    for item in payload:
        if item.get('draft'):
            continue
        try:
            tag = item['tag_name']
            releases.append(Release(tag=tag,
                                    title=item.get('name') or tag,
                                    body=item.get('body') or '',
                                    prerelease=bool(item.get('prerelease')),
                                    published_at=parse_time(item['published_at'])))
        except (KeyError, TypeError, ValueError) as exc:
            raise SyncError('upstream release response has an invalid entry: %s' % exc) from exc
    return sorted(releases, key=lambda release: release.published_at)


def newest_ancestor(releases, is_ancestor):
    """The newest release for which `is_ancestor` is true, or None."""
    ancestors = [release for release in releases if is_ancestor(release)]
    return ancestors[-1] if ancestors else None


def releases_from_baseline(releases, baseline):
    """The baseline and every release after it. The baseline is retained so a missing fork release can be
    bootstrapped; already-published releases are skipped later."""
    return releases[releases.index(baseline):]


def addon_metadata(xml_text):
    root = ET.fromstring(xml_text)
    return root.get('id') or '', root.get('version') or ''


def addon_version(xml_text):
    return addon_metadata(xml_text)[1]


def addon_version_at(run, ref):
    xml_text = run_checked(run, ('git', 'show', '%s:%s' % (ref, ADDON_XML)))
    return addon_version(xml_text)


def addon_version_in_worktree():
    with open(ADDON_XML, encoding='utf-8') as handle:
        return addon_version(handle.read())


def expected_asset_name(run, tag):
    xml_text = run_checked(run, ('git', 'show', 'refs/tags/%s:%s' % (tag, ADDON_XML)))
    addon_id, version = addon_metadata(xml_text)
    if not addon_id or not version:
        raise SyncError('add-on id or version is missing at refs/tags/%s' % tag)
    return '%s-%s.zip' % (addon_id, version)


def ensure_ready(run, branch):
    current = run_checked(run, ('git', 'branch', '--show-current')).strip()
    if current != branch:
        raise SyncError('expected to be on %s, not %s' % (branch, current or '(detached HEAD)'))
    if run_checked(run, ('git', 'status', '--porcelain')).strip():
        raise SyncError('the working tree is not clean')


def ensure_upstream_tags(run, upstream_url):
    if succeeded(run, ('git', 'remote', 'get-url', UPSTREAM_REMOTE)):
        run_checked(run, ('git', 'remote', 'set-url', UPSTREAM_REMOTE, upstream_url))
    else:
        run_checked(run, ('git', 'remote', 'add', UPSTREAM_REMOTE, upstream_url))
    run_checked(run, ('git', 'fetch', '--no-tags', UPSTREAM_REMOTE,
                      '+refs/tags/*:%s/*' % UPSTREAM_TAG_REFS, '+refs/heads/master:refs/upstream-master'))


def upstream_commit(run, tag):
    return run_checked(run, ('git', 'rev-parse', '--verify', '%s/%s^{commit}' % (UPSTREAM_TAG_REFS, tag))).strip()


def local_tag_commit(run, tag):
    result = run(('git', 'rev-parse', '--verify', 'refs/tags/%s^{commit}' % tag), None)
    return result.stdout.strip() if result.returncode == 0 else ''


def is_ancestor(run, commit, ref='HEAD'):
    result = run(('git', 'merge-base', '--is-ancestor', commit, ref), None)
    if result.returncode == 0:
        return True
    if result.returncode == 1:
        return False
    detail = (result.stderr or result.stdout or '').strip()
    raise SyncError('`git merge-base` failed%s' % (': ' + detail if detail else ''))


def fork_tag_exists(run, tag):
    return succeeded(run, ('git', 'ls-remote', '--exit-code', '--refs', 'origin', 'refs/tags/%s' % tag))


def fork_release_state(run, fork_repo, tag):
    """State for an existing fork release, or None only when GitHub says it is absent."""
    result = run(('gh', 'release', 'view', tag, '--repo', fork_repo, '--json', 'assets,isDraft'), None)
    if result.returncode != 0:
        detail = (result.stderr or result.stdout or '').strip()
        if 'release not found' in detail.lower():
            return None
        raise SyncError('could not read fork release %s%s' % (tag, ': ' + detail if detail else ''))
    try:
        payload = json.loads(result.stdout)
        return ForkRelease(assets=frozenset(asset['name'] for asset in payload.get('assets', [])),
                           draft=bool(payload.get('isDraft')))
    except (KeyError, TypeError, json.JSONDecodeError) as exc:
        raise SyncError('could not parse state for fork release %s' % tag) from exc


def fork_release_exists(run, fork_repo, tag):
    return fork_release_state(run, fork_repo, tag) is not None


def upstream_releases(run, upstream_repo):
    output = run_checked(run, ('gh', 'api', 'repos/%s/releases?per_page=100' % upstream_repo))
    try:
        payload = json.loads(output)
    except json.JSONDecodeError as exc:
        raise SyncError('could not parse the upstream release response') from exc
    return parse_releases(payload)


def validate(run):
    for command in VALIDATION_COMMANDS:
        run_checked(run, command)


def validate_nexus_compatibility(addon_xml, router_source):
    root = ET.fromstring(addon_xml)
    requirement = root.find("./requires/import[@addon='inputstream.adaptive']")
    if requirement is None:
        raise SyncError('the Nexus InputStream Adaptive requirement is missing')
    try:
        version = tuple(int(part) for part in requirement.get('version', '').split('.'))
    except ValueError as exc:
        raise SyncError('the InputStream Adaptive requirement is not a numeric version') from exc
    if not (20, 3, 14) <= version < (21, 0, 0):
        raise SyncError('the InputStream Adaptive requirement does not accept Kodi 20')
    if 'MANIFEST_TYPES' not in router_source or ".manifest_type'" not in router_source:
        raise SyncError('the Kodi 20 InputStream Adaptive manifest-type backport is missing')


def validate_nexus_compatibility_in_worktree():
    with open(ADDON_XML, encoding='utf-8') as handle:
        addon_xml = handle.read()
    with open('plugin.video.youtube/resources/lib/youtube/router.py', encoding='utf-8') as handle:
        router_source = handle.read()
    validate_nexus_compatibility(addon_xml, router_source)


def validate_nexus_compatibility_at(run, ref):
    addon_xml = run_checked(run, ('git', 'show', '%s:%s' % (ref, ADDON_XML)))
    router_source = run_checked(run, ('git', 'show',
                                      '%s:plugin.video.youtube/resources/lib/youtube/router.py' % ref))
    validate_nexus_compatibility(addon_xml, router_source)


def validate_static_release_state(run, commit):
    upstream_version = addon_version_at(run, commit)
    worktree_version = addon_version_in_worktree()
    if worktree_version != upstream_version:
        raise SyncError('add-on version in the merged tree (%s) does not match the upstream release (%s)' %
                        (worktree_version, upstream_version))
    validate_nexus_compatibility_in_worktree()


def validate_release_state(run, commit):
    validate_static_release_state(run, commit)
    validate(run)


def is_fork_controlled(path):
    return any(path == controlled or path.startswith(controlled.rstrip('/') + '/')
               for controlled in FORK_CONTROLLED_PATHS)


def conflicted_paths(run):
    output = run_checked(run, ('git', 'diff', '--name-only', '--diff-filter=U'))
    return [line for line in output.splitlines() if line]


def remove_filesystem_path(path):
    if os.path.islink(path) or os.path.isfile(path):
        os.unlink(path)
    elif os.path.isdir(path):
        shutil.rmtree(path)


def normalize_fork_controlled_paths(run):
    """Reset fork-owned paths to HEAD in both index and worktree after a merge.

    `git reset HEAD -- path` also removes newly-added upstream files in those paths from the index. Deleting and
    restoring the worktree then removes any such files physically while restoring files owned by the fork.
    """
    for path in FORK_CONTROLLED_PATHS:
        run_checked(run, ('git', 'reset', '-q', 'HEAD', '--', path))
        if os.path.lexists(path):
            remove_filesystem_path(path)
        head_files = run_checked(run, ('git', 'ls-tree', '-r', '--name-only', 'HEAD', '--', path))
        if head_files.strip():
            run_checked(run, ('git', 'checkout', '-q', 'HEAD', '--', path))


def unmerged_stages(run, path):
    output = run_checked(run, ('git', 'ls-files', '-u', '--', path))
    return {int(line.split('\t', 1)[0].split()[2]) for line in output.splitlines() if line}


def resolve_fork_controlled_conflicts(run, paths):
    for path in paths:
        stages = unmerged_stages(run, path)
        if 2 in stages:
            run_checked(run, ('git', 'checkout', '--ours', '--', path))
            run_checked(run, ('git', 'add', '--', path))
        else:
            # Modify/delete conflicts for files the fork deliberately deleted have no stage-2 entry.
            run_checked(run, ('git', 'rm', '-f', '-q', '--ignore-unmatch', '--', path))


def abort_merge(run):
    run(('git', 'merge', '--abort'), None)


def prepare_merge(run, release, commit):
    result = run(('git', 'merge', '--no-commit', '--no-ff', commit), None)
    if result.returncode != 0:
        conflicts = conflicted_paths(run)
        if not conflicts or not all(is_fork_controlled(path) for path in conflicts):
            abort_merge(run)
            detail = (result.stderr or result.stdout or '').strip()
            raise SyncError('upstream release %s did not merge cleanly%s; no release was published' %
                            (release.tag, ': ' + detail if detail else ''))
        resolve_fork_controlled_conflicts(run, conflicts)
    normalize_fork_controlled_paths(run)


def merge_release(run, release, commit):
    prepare_merge(run, release, commit)
    try:
        validate_release_state(run, commit)
    except Exception:
        abort_merge(run)
        raise
    run_checked(run, ('git', 'commit', '-m', 'Merge upstream release %s' % release.tag))


def validate_bootstrap(run, commit):
    if not is_ancestor(run, commit):
        raise SyncError('bootstrap expected the upstream release commit to already be merged')
    validate_release_state(run, commit)


def tag_and_push(run, tag, branch, push_branch):
    head = run_checked(run, ('git', 'rev-parse', 'HEAD')).strip()
    existing = local_tag_commit(run, tag)
    if existing and existing != head:
        # The fork does not yet have this remote tag, so a same-named local tag is a stale upstream tag.
        run_checked(run, ('git', 'tag', '-d', tag))
        existing = ''
    if not existing:
        run_checked(run, ('git', 'tag', '-a', tag, '-m', 'Nexus backport of upstream %s' % tag))
    tag_ref = f'refs/tags/{tag}:refs/tags/{tag}'
    if push_branch:
        run_checked(run, ('git', 'push', '--atomic', 'origin', f'HEAD:refs/heads/{branch}', tag_ref))
    else:
        run_checked(run, ('git', 'push', 'origin', tag_ref))


def fetch_fork_tag(run, tag):
    """Make the authoritative fork tag available locally, replacing any same-named upstream tag."""
    run_checked(run, ('git', 'fetch', 'origin', f'+refs/tags/{tag}:refs/tags/{tag}'))


def validate_existing_fork_tag(run, release, upstream_release_commit):
    """Reject accidental upstream tags before reusing a same-named fork tag for recovery.

    A valid automated tag is a fork-only commit on origin/master, descends from the upstream release commit, and is
    not itself part of upstream master (every upstream commit becomes an ancestor of fork master after a merge, so the
    upstream-master exclusion is essential).
    """
    tag_commit = local_tag_commit(run, release.tag)
    if not tag_commit:
        raise SyncError('fork tag %s could not be resolved locally' % release.tag)
    if not is_ancestor(run, upstream_release_commit, tag_commit):
        raise SyncError('fork tag %s does not contain its upstream release commit' % release.tag)
    if not is_ancestor(run, tag_commit, 'origin/master'):
        raise SyncError('fork tag %s is not part of origin/master' % release.tag)
    if is_ancestor(run, tag_commit, 'refs/upstream-master'):
        raise SyncError('fork tag %s points to unbackported upstream history' % release.tag)
    if addon_version_at(run, tag_commit) != addon_version_at(run, upstream_release_commit):
        raise SyncError('fork tag %s add-on version does not match its upstream release' % release.tag)
    validate_nexus_compatibility_at(run, tag_commit)


def build_release_asset(run, tag, destination_root='dist-releases'):
    """Package the exact fork tag in a temporary worktree and return the copied zip path."""
    os.makedirs(destination_root, exist_ok=True)
    with tempfile.TemporaryDirectory() as temp_dir:
        worktree = os.path.join(temp_dir, 'source')
        run_checked(run, ('git', 'worktree', 'add', '--detach', worktree, 'refs/tags/%s' % tag))
        try:
            run_checked(run, ('python3', 'scripts/package.py', '--output', 'dist'), cwd=worktree)
            archives = glob.glob(os.path.join(worktree, 'dist', 'plugin.video.youtube-*.zip'))
            if len(archives) != 1:
                raise SyncError('expected one packaged zip for %s, found %d' % (tag, len(archives)))
            destination = os.path.join(os.path.abspath(destination_root), os.path.basename(archives[0]))
            shutil.copy2(archives[0], destination)
            return destination
        finally:
            run(('git', 'worktree', 'remove', '--force', worktree), None)


def release_notes(release):
    return ('Nexus backport of upstream `%s`, built and validated in this fork.\n\n---\n\n%s' %
            (release.tag, release.body))


def create_release(run, fork_repo, release, asset):
    with tempfile.NamedTemporaryFile('w', encoding='utf-8', delete=False) as notes:
        notes.write(release_notes(release))
        notes_path = notes.name
    try:
        command = ['gh', 'release', 'create', release.tag, asset, '--repo', fork_repo,
                   '--title', release.title, '--notes-file', notes_path]
        if release.prerelease:
            command.append('--prerelease')
        run_checked(run, command)
    finally:
        os.unlink(notes_path)


def publish_release(run, fork_repo, release, dry_run, state):
    expected_asset = None if state is None else expected_asset_name(run, release.tag)
    if state is not None and expected_asset in state.assets:
        if not state.draft:
            print('%s already has a fork release; skipping' % release.tag)
            return False
        if dry_run:
            print('would publish existing draft release %s' % release.tag)
            return True
        run_checked(run, ('gh', 'release', 'edit', release.tag, '--repo', fork_repo, '--draft=false'))
        print('published existing draft release %s' % release.tag)
        return True
    if dry_run:
        print('would publish fork release %s' % release.tag)
        return True
    with tempfile.TemporaryDirectory() as asset_directory:
        asset = build_release_asset(run, release.tag, destination_root=asset_directory)
        if state is None:
            create_release(run, fork_repo, release, asset)
            print('published fork release %s' % release.tag)
        else:
            run_checked(run, ('gh', 'release', 'upload', release.tag, asset, '--repo', fork_repo))
            if state.draft:
                run_checked(run, ('gh', 'release', 'edit', release.tag, '--repo', fork_repo, '--draft=false'))
            print('added missing asset to fork release %s' % release.tag)
    return True


def mainline_releases_from_baseline(run, releases, baseline):
    """The baseline plus later releases whose commits descend from it.

    This skips maintenance releases published for older upstream lines after the baseline. Such releases are not
    upgrades for this fork and must not block later mainline releases.
    """
    selected = [baseline]
    baseline_commit = upstream_commit(run, baseline.tag)
    for candidate in releases[releases.index(baseline) + 1:]:
        candidate_commit = upstream_commit(run, candidate.tag)
        if is_ancestor(run, baseline_commit, candidate_commit):
            selected.append(candidate)
        else:
            print('skipping %s: it does not descend from the %s mainline' % (candidate.tag, baseline.tag))
    return selected


def choose_releases(run, upstream_repo, explicit_tag):
    releases = upstream_releases(run, upstream_repo)
    if explicit_tag:
        matching = [release for release in releases if release.tag == explicit_tag]
        if not matching:
            raise SyncError('upstream has no published release tagged %s' % explicit_tag)
        return matching, None
    if not releases:
        raise SyncError('upstream has no published releases')
    baseline = newest_ancestor(releases, lambda release: is_ancestor(run, upstream_commit(run, release.tag)))
    if baseline is None:
        raise SyncError('no upstream release is an ancestor of this fork; cannot choose a synchronization baseline')
    return mainline_releases_from_baseline(run, releases, baseline), baseline


def sync(run=default_runner, upstream_repo=UPSTREAM_REPO, fork_repo=FORK_REPO, branch='master',
         upstream_url=UPSTREAM_URL, explicit_tag=None, dry_run=False):
    ensure_ready(run, branch)
    ensure_upstream_tags(run, upstream_url)
    targets, baseline = choose_releases(run, upstream_repo, explicit_tag)
    if baseline:
        print('upstream synchronization baseline: %s' % baseline.tag)
    print('candidate upstream releases: %s' % ', '.join(release.tag for release in targets))
    published = 0
    for release in targets:
        state = fork_release_state(run, fork_repo, release.tag)
        if state is not None:
            print('%s already has a fork release; checking its asset' % release.tag)
            if not dry_run:
                if not fork_tag_exists(run, release.tag):
                    raise SyncError('fork release %s exists without its tag; manual repair is required' % release.tag)
                fetch_fork_tag(run, release.tag)
                validate_existing_fork_tag(run, release, upstream_commit(run, release.tag))
            if publish_release(run, fork_repo, release, dry_run=dry_run, state=state):
                published += 1
            continue
        if dry_run:
            print('would synchronize and publish %s' % release.tag)
            published += 1
            continue
        commit = upstream_commit(run, release.tag)
        if fork_tag_exists(run, release.tag):
            print('%s already has a fork tag; validating it before publishing any missing release' % release.tag)
            fetch_fork_tag(run, release.tag)
            validate_existing_fork_tag(run, release, commit)
        elif is_ancestor(run, commit):
            print('%s is already merged; bootstrapping its fork tag and release' % release.tag)
            validate_bootstrap(run, commit)
            tag_and_push(run, release.tag, branch, push_branch=False)
        else:
            print('merging upstream release %s' % release.tag)
            merge_release(run, release, commit)
            tag_and_push(run, release.tag, branch, push_branch=True)
        if publish_release(run, fork_repo, release, dry_run=False, state=None):
            published += 1
    if not published:
        print('upstream releases are already synchronized')
    return published


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument('--upstream-repo', default=UPSTREAM_REPO)
    parser.add_argument('--fork-repo', default=FORK_REPO)
    parser.add_argument('--branch', default='master')
    parser.add_argument('--tag', help='synchronize one upstream release tag instead of discovering pending releases')
    parser.add_argument('--dry-run', action='store_true',
                        help='show what would be synchronized without changing anything')
    args = parser.parse_args(argv)
    try:
        sync(explicit_tag=args.tag, dry_run=args.dry_run,
             upstream_repo=args.upstream_repo, fork_repo=args.fork_repo, branch=args.branch)
    except SyncError as exc:
        print('error: %s' % exc, file=sys.stderr)
        return 1
    return 0


if __name__ == '__main__':
    sys.exit(main())
