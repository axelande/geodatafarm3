"""login_guard (database_scripts/login_guard.py): failed logins are counted
against the server's lock-out (fail2ban: 5 wrong attempts in 10 minutes),
and the message says what went wrong and how many tries are left. Pure
tests with a fake QSettings, no database."""
from unittest import mock

import psycopg2

from ..database_scripts import login_guard as lg


class FakeSettings(dict):
    def value(self, key, default=None):
        return self.get(key, default)

    def setValue(self, key, value):
        self[key] = value

    def remove(self, key):
        self.pop(key, None)


WRONG = psycopg2.OperationalError(
    'connection to server at "geodatafarm.com" (1.2.3.4), port 5432 failed: FATAL:  '
    'password authentication failed for user "anders"')
TIMEOUT = psycopg2.OperationalError(
    'connection to server at "geodatafarm.com" (1.2.3.4), port 5432 failed: '
    'Connection timed out (0x0000274C/10060)')
NO_DB = psycopg2.OperationalError('FATAL:  database "nofarm" does not exist')


def test_the_kind_of_failure():
    assert lg.kind(WRONG) == lg.BAD_LOGIN
    assert lg.kind(TIMEOUT) == lg.NO_ANSWER
    assert lg.kind(NO_DB) == lg.NO_FARM
    assert lg.kind(psycopg2.OperationalError('something else')) == lg.OTHER


def test_failures_count_down_within_the_window_and_then_expire():
    s = FakeSettings()
    t0 = 1_000_000.0
    assert lg.tries_left(s, t0) == lg.MAX_TRIES
    left = [lg.record_failure(s, t0 + i) for i in range(lg.MAX_TRIES)]
    assert left == list(range(lg.MAX_TRIES - 1, -1, -1))
    assert lg.record_failure(s, t0 + 10) == 0                     # never below 0
    assert lg.tries_left(s, t0 + lg.WINDOW_MIN * 60 + 20) == lg.MAX_TRIES
    lg.record_failure(s, t0)
    lg.clear(s)
    assert lg.tries_left(s, t0) == lg.MAX_TRIES


def test_garbage_in_the_setting_is_ignored():
    s = FakeSettings({lg.KEY: "x,,12abc"})
    assert lg.tries_left(s, 5.0) == lg.MAX_TRIES


def test_messages_name_the_tries_left_and_the_lock_out():
    with mock.patch.object(lg, 'translate', side_effect=lambda context, t: t):
        two = lg.message(WRONG, 'hortegarden', 2)
        last = lg.message(WRONG, 'hortegarden', 0)
        blocked = lg.message(TIMEOUT, 'hortegarden', 0)
        offline = lg.message(TIMEOUT, 'hortegarden', 3)
        nofarm = lg.message(NO_DB, 'nofarm', 5)
    assert '"hortegarden"' in two and '2 of 5 attempts left' in two and lg.RESET_URL in two
    assert 'last attempt' in last and '10 minutes' in last
    assert 'blocks your internet address' in blocked and 'internet connection' not in blocked
    assert 'internet connection' in offline
    assert 'no farm called "nofarm"' in nofarm
