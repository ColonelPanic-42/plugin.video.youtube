# YouTube (plugin.video.youtube)

## Nexus backport fork

This is a fork of [anxdpanic/plugin.video.youtube](https://github.com/anxdpanic/plugin.video.youtube), maintained to
backport the rewritten plugin to Kodi 20 (Nexus). It tracks upstream releases with the minimum compatibility changes
needed for Nexus; it is not the upstream project and is not intended for submission to the official Kodi repository.

A Kodi video add-on that browses YouTube with the TV layout: the TV sidebar, shelves,
subscriptions, library and search, full video information, and DASH/HLS playback through
InputStream Adaptive. It targets Kodi 20 (Nexus) and later.

## Screenshots

| | |
|---|---|
| ![Main menu](plugin.video.youtube/resources/screenshots/screenshot-01.jpg) | ![Search results](plugin.video.youtube/resources/screenshots/screenshot-02.jpg) |
| The main menu in Kodi's video window | Search results |
| ![TV interface](plugin.video.youtube/resources/screenshots/screenshot-03.jpg) | ![TV interface sidebar](plugin.video.youtube/resources/screenshots/screenshot-04.jpg) |
| The TV interface: the focused video's details over its channel art, with shelves below | The TV interface with its sidebar open |
| ![Settings](plugin.video.youtube/resources/screenshots/screenshot-05.jpg) | |
| Playback settings | |

## Features

- **Two ways to browse:** the add-on's folders in Kodi's own video window, using the skin's views,
  or the TV interface, a full-screen window laid out like the YouTube TV app.
- **Menus:** the TV guide entries (Search, Home, Shorts, Subscriptions, Library and topics),
  channel pages, playlists, related videos and paging.
- **Sign-in:** TV device code, with multiple accounts and an optional "Who's watching?" prompt.
- **Playback:** a DASH manifest built from direct stream URLs, HLS for live streams, captions
  plus auto-translated tracks, and the Shorts feed as a playlist.
- **Customisation:** show, hide or reorder main-menu items, pin channels, hide Shorts or
  watched videos, and set preferred quality, codec, HDR and audio track.

## Paths from earlier versions

The add-on also accepts the plugin paths earlier versions of plugin.video.youtube used, so existing
`.strm` files, favourites and keymaps keep working:

| Path | Opens |
|---|---|
| `/play/?video_id=ID` (`&seek=` or `&start=` seconds) | the video |
| `/play/?playlist_id=ID` (`&order=default\|reverse\|shuffle`, `&video_id=` first video) | the playlist, playing |
| `/channel/UC…/` | the channel |
| `/playlist/ID/`, `/channel/…/playlist/ID/` | the playlist |
| `/channel/mine/playlists/`, `/special/saved_playlists/` | your playlists |
| `/special/related_videos/?video_id=ID` | related videos |
| `/special/recommendations/` | Home |
| `/special/my_subscriptions/` | the Subscriptions feed |
| `/subscriptions/list/` | subscribed channels |
| `/search/?q=…`, `/kodion/search/query/?q=…` | search results |
| `/kodion/search/input/`, `/kodion/search/list/`, `/kodion/search/remove/?q=…` | new search, search history, remove a search |
| `/kodion/playback_history/` | your YouTube history |
| `/kodion/watch_later/list/` | Watch later |
| `/uri2addon/?uri=LINK` (a YouTube link, as phone remotes like Yatse share it) | the video, playlist or channel it points at |

## Development

```sh
pip install -r requirements-dev.txt
ruff check .
pytest
```

To build an installable zip for Kodi's **Install from zip file**:

```sh
python scripts/package.py
```

## Release automation

`Sync Upstream Release` polls upstream once per hour and can also be run manually from the Actions tab. It uses only the
built-in `GITHUB_TOKEN`. A manual run can be a dry run or can name one upstream tag.

The workflow has two isolated jobs. The read-only validation job merges each pending upstream release, verifies that the
Nexus backport still passes compilation, lint, tests and `kodi-addon-checker --branch nexus`, and reports the exact
validated tree. The write-capable publishing job recreates only those exact trees, compares their git tree hashes, then
pushes `master` and the matching tag atomically. The workflow starts the synchronizer with Python's isolated `-I` mode
so merged files in `scripts/` cannot shadow standard-library modules. It builds the zip from that fork tag using the
fork-controlled copy of `scripts/package.py` and publishes a release with the upstream title, notes and prerelease flag.
If the release content is already incorporated but the fork tag or release is missing, the workflow validates and
backfills the missing pieces; this also bootstraps the first release for the already-synced upstream baseline.

Upstream changes are applied as squash commits recording an `Upstream-Commit:` trailer rather than as merge commits that
retain upstream parents. This is deliberate: `GITHUB_TOKEN` cannot push commits that write `.github/workflows`, and
GitHub checks the pushed history, not merely the final tree. The merge therefore uses the previous incorporated upstream
release as an explicit three-way merge base. `.github/workflows`, `.gitea`, `scripts/package.py` and
`scripts/sync_upstream_release.py` are owned by this fork and are reset to the fork version during synchronization, so
upstream changes to them are not adopted.

A merge conflict outside those fork-controlled paths, version mismatch or validation failure aborts before anything is
pushed or published, leaving the conflict for manual resolution. Controlled-path conflicts resolve in the fork's favor.
When resolving a release manually, ensure the first-parent commit on `master` contains `Upstream-Commit: <upstream sha>`
for that release (or that the upstream commit is a true ancestor); otherwise the automation will not recognize the
release as incorporated and may try to apply it again. An ordinary PR merge commit or a squash commit with an edited
message is not enough without that trailer.

A failure after a successful push is recoverable: the next run validates the fork tag before reusing it and creates or
repairs the missing release asset, including completing a draft release left by an interrupted upload. Asset names are
compared in the normalized form GitHub stores after upload, since GitHub rewrites characters such as `~` to `.`. If
one release in a batch fails validation, earlier releases validated in the same run are still published while the
workflow itself fails, so the bad release remains visible for manual attention without blocking the good earlier releases.

Operational caveats:

- GitHub scheduled workflows are best-effort polling, not instant webhook delivery. GitHub may delay or drop scheduled
  runs, disable them after prolonged repository inactivity, or silently stop dispatching them; changing the cron value
  re-registers a stopped schedule. Use the manual Actions run if an immediate sync is needed.
- The workflow pushes directly to `master`; branch protection that blocks the GitHub Actions bot must be adjusted or
  the workflow will fail without publishing.
- Pushes made with `GITHUB_TOKEN` do not trigger the separate CI workflow, so validation is deliberately performed
  inside the sync workflow before anything is pushed.
- Validation is static and unit-test validation, not a fresh Kodi 20 runtime playback test for every upstream release.

## License

GPL-3.0-only. See [LICENSE](LICENSE).
