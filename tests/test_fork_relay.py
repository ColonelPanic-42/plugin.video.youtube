"""Fork-only relay regression tests."""
import urllib.parse

from resources.lib.youtube import relay


def test_relay_address_repeats_the_media_extension_for_ffmpeg():
    address = relay.url('https://rr1.googlevideo.com/videoplayback/file/seg.ts?id=1', 61152)
    path = urllib.parse.urlsplit(address).path
    assert path.endswith('/media.ts')
    assert relay.upstream_of(path) == 'https://rr1.googlevideo.com/videoplayback/file/seg.ts?id=1'
