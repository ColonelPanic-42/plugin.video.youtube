"""Fork-only HLS probing and rendition rewriting tests (kept separate from upstream's test_hls.py)."""
from test_hls import BASE, MASTER

from resources.lib.youtube import hls, hlsfallback


def test_first_audio_is_the_first_separate_audio_rendition():
    assert hlsfallback.first_audio(MASTER, BASE) == 'https://manifest.googlevideo.com/hls_playlist/itag/233/index.m3u8'
    muxed = '#EXTM3U\n#EXT-X-STREAM-INF:BANDWIDTH=1,RESOLUTION=256x144\nvideo.m3u8\n'
    assert hlsfallback.first_audio(muxed, BASE) is None


def test_preferred_audio_keeps_the_original_and_makes_addresses_absolute():
    master = '\n'.join([
        '#EXTM3U',
        '#EXT-X-MEDIA:URI="ar.m3u8",TYPE=AUDIO,GROUP-ID="a",LANGUAGE="ar",NAME="Arabic - dubbed-auto",DEFAULT=NO',
        '#EXT-X-MEDIA:URI="en.m3u8",TYPE=AUDIO,GROUP-ID="a",LANGUAGE="en-US",NAME="English - original",DEFAULT=NO',
        '#EXT-X-STREAM-INF:BANDWIDTH=100000,RESOLUTION=256x144,AUDIO="a"',
        'video.m3u8',
    ])
    kept = hlsfallback.preferred_audio(master, BASE)
    assert 'ar.m3u8' not in kept
    assert 'URI="https://manifest.googlevideo.com/api/manifest/hls_variant/id/x/file/en.m3u8"' in kept
    assert '\nhttps://manifest.googlevideo.com/api/manifest/hls_variant/id/x/file/video.m3u8\n' in kept


def test_preferred_audio_follows_kodis_language_when_asked():
    master = '\n'.join([
        '#EXTM3U',
        '#EXT-X-MEDIA:URI="en.m3u8",TYPE=AUDIO,GROUP-ID="a",LANGUAGE="en-US",NAME="English - original"',
        '#EXT-X-MEDIA:URI="de.m3u8",TYPE=AUDIO,GROUP-ID="a",LANGUAGE="de-DE",NAME="German - dubbed-auto"',
        '#EXT-X-STREAM-INF:BANDWIDTH=100000,RESOLUTION=256x144,AUDIO="a"',
        'video.m3u8',
    ])
    kept = hlsfallback.preferred_audio(master, BASE, audio_pref='kodi', ui_lang='de')
    assert 'de.m3u8' in kept and 'en.m3u8' not in kept
    kept = hlsfallback.preferred_audio(master, BASE, audio_pref='kodi', ui_lang='fr')
    assert 'en.m3u8' in kept and 'de.m3u8' not in kept


def test_probe_segment_is_absolute_midstream_and_after_its_tags():
    playlist = '\n'.join(['#EXTM3U', '#EXT-X-TARGETDURATION:6', '#EXTINF:6.0,', 'first.ts',
                          '#EXTINF:6.0,', '#EXT-X-BYTERANGE:1000@0', 'media/middle.ts',
                          '#EXTINF:6.0,', 'last.ts'])
    assert hlsfallback.probe_segment(playlist, 'https://example.com/hls/index.m3u8') == 'https://example.com/hls/media/middle.ts'
    assert hlsfallback.probe_segment('#EXTM3U\n', 'https://example.com/index.m3u8') is None
    assert hlsfallback.probe_segment('#EXTM3U\n#EXTINF:6.0,\n', 'https://example.com/index.m3u8') is None


def test_keep_variant_makes_a_relative_audio_uri_absolute():
    master = MASTER.replace('URI="https://manifest.googlevideo.com/hls_playlist/itag/233/index.m3u8"',
                            'URI="audio/index.m3u8"')
    kept = hlsfallback.keep_variant(master, BASE, hls.variants(master, BASE)[0][2])
    audio = next(line for line in kept.splitlines() if line.startswith('#EXT-X-MEDIA:'))
    assert 'URI="https://manifest.googlevideo.com/api/manifest/hls_variant/id/x/file/audio/index.m3u8"' in audio


def test_cap_variants_drops_only_video_above_the_cap():
    kept = hlsfallback.cap_variants(MASTER, BASE, 720)
    assert 'itag/301' not in kept  # 1080p
    assert 'itag/300' in kept and 'itag/298' in kept  # both 720p60 variants stay adaptive
    assert 'itag/91' in kept and 'audio/index.m3u8' in kept  # 144p and the resolution-less audio variant
    assert 'itag/301/index.m3u8' not in kept
    lines = kept.splitlines()
    assert '/hls_playlist/itag/300/index.m3u8' not in lines  # kept variant addresses are absolute
    assert 'https://manifest.googlevideo.com/hls_playlist/itag/300/index.m3u8' in lines


def test_cap_variants_keeps_the_lowest_height_when_none_fit():
    kept = hlsfallback.cap_variants(MASTER, BASE, 100)
    assert 'itag/91' in kept
    assert 'itag/300' not in kept and 'itag/298' not in kept and 'itag/301' not in kept
    assert 'audio/index.m3u8' in kept


def test_cap_variants_uses_the_short_side_and_accepts_no_cap():
    vertical = '\n'.join(['#EXTM3U',
                          '#EXT-X-STREAM-INF:BANDWIDTH=1000000,RESOLUTION=1080x1920',
                          'vertical.m3u8'])
    assert 'vertical.m3u8' in hlsfallback.cap_variants(vertical, BASE, 1080)
    uncapped = hlsfallback.cap_variants(MASTER, BASE, 0)
    assert 'itag/300' in uncapped and 'itag/301' in uncapped


def test_media_playlists_probe_the_smallest_variant_and_separate_audio():
    assert hlsfallback.media_playlists(MASTER, BASE) == [
        'https://manifest.googlevideo.com/hls_playlist/itag/91/index.m3u8',
        'https://manifest.googlevideo.com/hls_playlist/itag/233/index.m3u8',
    ]


def test_media_playlists_probe_the_playlist_itself_without_video_variants():
    playlist = '#EXTM3U\n#EXTINF:6.0,\nsegment.ts\n'
    assert hlsfallback.media_playlists(playlist, 'https://example.com/audio.m3u8') == ['https://example.com/audio.m3u8']
