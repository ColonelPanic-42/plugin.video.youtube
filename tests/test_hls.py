from resources.lib.youtube import hls

MASTER = """#EXTM3U
#EXT-X-INDEPENDENT-SEGMENTS
#EXT-X-MEDIA:URI="https://manifest.googlevideo.com/hls_playlist/itag/233/index.m3u8",TYPE=AUDIO,GROUP-ID="233",DEFAULT=YES,AUTOSELECT=YES
#EXT-X-STREAM-INF:BANDWIDTH=290000,CODECS="mp4a.40.5,avc1.42c00b",RESOLUTION=256x144,FRAME-RATE=30
https://manifest.googlevideo.com/hls_playlist/itag/91/index.m3u8
#EXT-X-STREAM-INF:BANDWIDTH=4500000,CODECS="mp4a.40.2,avc1.4d4020",RESOLUTION=1280x720,FRAME-RATE=60
/hls_playlist/itag/300/index.m3u8
#EXT-X-STREAM-INF:BANDWIDTH=3000000,CODECS="mp4a.40.2,avc1.4d401f",RESOLUTION=1280x720,FRAME-RATE=60
/hls_playlist/itag/298/index.m3u8
#EXT-X-STREAM-INF:BANDWIDTH=6800000,CODECS="mp4a.40.2,avc1.640028",RESOLUTION=1920x1080,FRAME-RATE=30
itag/301/index.m3u8
#EXT-X-STREAM-INF:BANDWIDTH=130000,CODECS="mp4a.40.5"
audio/index.m3u8
"""
BASE = 'https://manifest.googlevideo.com/api/manifest/hls_variant/id/x/file/index.m3u8'


def test_variants_best_first_one_per_quality():
    assert hls.variants(MASTER, BASE) == [
        (1080, 30, 'https://manifest.googlevideo.com/api/manifest/hls_variant/id/x/file/itag/301/index.m3u8', 6800000),
        (720, 60, 'https://manifest.googlevideo.com/hls_playlist/itag/300/index.m3u8', 4500000),  # the higher bandwidth
        (144, 30, 'https://manifest.googlevideo.com/hls_playlist/itag/91/index.m3u8', 290000),
    ]


def test_variants_of_a_playlist_without_any():
    assert hls.variants('#EXTM3U\n', BASE) == []


def test_first_audio_is_the_first_separate_audio_rendition():
    assert hls.first_audio(MASTER, BASE) == 'https://manifest.googlevideo.com/hls_playlist/itag/233/index.m3u8'
    muxed = '#EXTM3U\n#EXT-X-STREAM-INF:BANDWIDTH=1,RESOLUTION=256x144\nvideo.m3u8\n'
    assert hls.first_audio(muxed, BASE) is None


def test_preferred_audio_keeps_the_original_and_makes_addresses_absolute():
    master = '\n'.join([
        '#EXTM3U',
        '#EXT-X-MEDIA:URI="ar.m3u8",TYPE=AUDIO,GROUP-ID="a",LANGUAGE="ar",NAME="Arabic - dubbed-auto",DEFAULT=NO',
        '#EXT-X-MEDIA:URI="en.m3u8",TYPE=AUDIO,GROUP-ID="a",LANGUAGE="en-US",NAME="English - original",DEFAULT=NO',
        '#EXT-X-STREAM-INF:BANDWIDTH=100000,RESOLUTION=256x144,AUDIO="a"',
        'video.m3u8',
    ])
    kept = hls.preferred_audio(master, BASE)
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
    kept = hls.preferred_audio(master, BASE, audio_pref='kodi', ui_lang='de')
    assert 'de.m3u8' in kept and 'en.m3u8' not in kept
    kept = hls.preferred_audio(master, BASE, audio_pref='kodi', ui_lang='fr')
    assert 'en.m3u8' in kept and 'de.m3u8' not in kept


def test_probe_segment_is_absolute_midstream_and_after_its_tags():
    playlist = '\n'.join(['#EXTM3U', '#EXT-X-TARGETDURATION:6', '#EXTINF:6.0,', 'first.ts',
                          '#EXTINF:6.0,', '#EXT-X-BYTERANGE:1000@0', 'media/middle.ts',
                          '#EXTINF:6.0,', 'last.ts'])
    assert hls.probe_segment(playlist, 'https://example.com/hls/index.m3u8') == 'https://example.com/hls/media/middle.ts'
    assert hls.probe_segment('#EXTM3U\n', 'https://example.com/index.m3u8') is None
    assert hls.probe_segment('#EXTM3U\n#EXTINF:6.0,\n', 'https://example.com/index.m3u8') is None


def test_keep_variant_keeps_the_audio_and_only_that_variant():
    kept = hls.keep_variant(MASTER, BASE, 'https://manifest.googlevideo.com/hls_playlist/itag/300/index.m3u8')
    lines = kept.splitlines()
    assert lines[:3] == MASTER.splitlines()[:3]  # header and the audio rendition
    assert [line for line in lines if line.startswith('#EXT-X-STREAM-INF')] == [
        '#EXT-X-STREAM-INF:BANDWIDTH=4500000,CODECS="mp4a.40.2,avc1.4d4020",RESOLUTION=1280x720,FRAME-RATE=60']
    assert lines[-1] == 'https://manifest.googlevideo.com/hls_playlist/itag/300/index.m3u8'


def test_keep_variant_makes_its_uri_absolute():
    kept = hls.keep_variant(MASTER, BASE, hls.variants(MASTER, BASE)[0][2])
    assert kept.splitlines()[-1] == 'https://manifest.googlevideo.com/api/manifest/hls_variant/id/x/file/itag/301/index.m3u8'


def test_keep_variant_makes_a_relative_audio_uri_absolute():
    master = MASTER.replace('URI="https://manifest.googlevideo.com/hls_playlist/itag/233/index.m3u8"',
                            'URI="audio/index.m3u8"')
    kept = hls.keep_variant(master, BASE, hls.variants(master, BASE)[0][2])
    audio = next(line for line in kept.splitlines() if line.startswith('#EXT-X-MEDIA:'))
    assert 'URI="https://manifest.googlevideo.com/api/manifest/hls_variant/id/x/file/audio/index.m3u8"' in audio


def test_variants_prefer_the_average_bandwidth():
    playlist = '\n'.join(['#EXTM3U',
                          '#EXT-X-STREAM-INF:BANDWIDTH=3000000,AVERAGE-BANDWIDTH=1800000,RESOLUTION=1280x720',
                          'https://example.com/720.m3u8'])
    assert hls.variants(playlist, BASE) == [(720, 0, 'https://example.com/720.m3u8', 1800000)]


def test_cap_variants_drops_only_video_above_the_cap():
    kept = hls.cap_variants(MASTER, BASE, 720)
    assert 'itag/301' not in kept  # 1080p
    assert 'itag/300' in kept and 'itag/298' in kept  # both 720p60 variants stay adaptive
    assert 'itag/91' in kept and 'audio/index.m3u8' in kept  # 144p and the resolution-less audio variant
    assert 'itag/301/index.m3u8' not in kept
    lines = kept.splitlines()
    assert '/hls_playlist/itag/300/index.m3u8' not in lines  # kept variant addresses are absolute
    assert 'https://manifest.googlevideo.com/hls_playlist/itag/300/index.m3u8' in lines


def test_cap_variants_keeps_the_lowest_height_when_none_fit():
    kept = hls.cap_variants(MASTER, BASE, 100)
    assert 'itag/91' in kept
    assert 'itag/300' not in kept and 'itag/298' not in kept and 'itag/301' not in kept
    assert 'audio/index.m3u8' in kept


def test_cap_variants_uses_the_short_side_and_accepts_no_cap():
    vertical = '\n'.join(['#EXTM3U',
                          '#EXT-X-STREAM-INF:BANDWIDTH=1000000,RESOLUTION=1080x1920',
                          'vertical.m3u8'])
    assert 'vertical.m3u8' in hls.cap_variants(vertical, BASE, 1080)
    uncapped = hls.cap_variants(MASTER, BASE, 0)
    assert 'itag/300' in uncapped and 'itag/301' in uncapped
