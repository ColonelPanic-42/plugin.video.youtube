# SPDX-License-Identifier: GPL-3.0-only
# Copyright (C) 2026 plugin.video.youtube
"""Fork-specific continuation paging helpers."""
from . import pages


def all_pages(more_pages, ep, items, token):
    """Follow a continuation to its end through `more_pages`, stopping if YouTube's continuation tokens loop.
    Used only where choosing from a listing requires it all, so normal listings keep their bounded page count."""
    seen_tokens = {token}

    def batch(page):
        more, next_token = pages.list_batch(page)
        repeated = next_token in seen_tokens
        seen_tokens.add(next_token)
        return more, None if repeated else next_token

    return more_pages(ep, items, token, batch=batch, count=10 ** 9)
