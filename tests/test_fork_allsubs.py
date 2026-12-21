"""Fork-only account-subscription regression tests."""
from test_allsubs import FakePages

from resources.lib.youtube import allsubs, auth


def test_an_expired_account_token_adds_no_account_subscriptions():
    assert allsubs.account_ids(FakePages(error=auth.AuthError('invalid_grant'))) == []
