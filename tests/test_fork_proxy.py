"""Fork-only direct-media proxy bypass tests."""
import http.server

import pytest
from test_proxy import _serve, _Target, _use

from resources.lib.youtube import http as yt_http
from resources.lib.youtube import proxy


@pytest.fixture
def target():
    server = _serve(http.server.ThreadingHTTPServer(('127.0.0.1', 0), _Target))
    yield server.server_address[1]
    server.shutdown()


def test_request_direct_bypasses_the_configured_proxy(monkeypatch, target):
    _use(monkeypatch, proxy.HTTP, 1)  # nowhere valid: reaching the target proves the proxy went unused
    assert yt_http.request_direct('http://127.0.0.1:%d/' % target) == (200, b'target saw 127.0.0.1:%d' % target)
