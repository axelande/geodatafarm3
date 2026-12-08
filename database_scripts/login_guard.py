"""Failed logins to the GeoDataFarm server, and the lock-out that follows.

The server (fail2ban, jail "postgresql") blocks an address for a while after
MAX_TRIES failed logins within WINDOW_MIN minutes. A blocked address gets no
answer at all, so the next connection just times out. The plugin cannot ask
the server how many tries are left, so it counts its own failures here, in
QSettings - per computer: others behind the same address count too, so the
number shown is "at most".

Postgres says the same for a wrong user name as for a wrong password (it
does not tell which), so the message names both.
"""
from __future__ import annotations

import time

from qgis.PyQt.QtCore import QCoreApplication

# QCoreApplication.translate with the context written out at every call, so
# pylupdate finds the strings (it cannot see through a TR() helper outside a
# class, and `pylupdate5 -noobsolete` would then drop their translations).
translate = QCoreApplication.translate

MAX_TRIES = 5
WINDOW_MIN = 10
KEY = "geodatafarm/login_failures"
RESET_URL = "https://geodatafarm.com/account/password/forgot/"

BAD_LOGIN = "bad_login"  # the user name or the password (Postgres does not say which)
NO_FARM = "no_farm"
NO_ANSWER = "no_answer"
OTHER = "other"


def kind(exc: Exception) -> str:
    """What a failed connection (psycopg2.OperationalError) was about."""
    text = str(exc).lower()
    if "password authentication failed" in text:
        return BAD_LOGIN
    if "does not exist" in text and "database" in text:
        return NO_FARM
    if any(s in text for s in ("timeout expired", "timed out", "10060", "could not connect",
                               "no route to host", "network is unreachable")):
        return NO_ANSWER
    return OTHER


def _recent(settings, now: float) -> list[float]:
    stored = settings.value(KEY, "") or ""
    times = []
    for part in str(stored).split(","):
        try:
            t = float(part)
        except ValueError:
            continue
        if now - t < WINDOW_MIN * 60:
            times.append(t)
    return times


def tries_left(settings, now: float | None = None) -> int:
    now = time.time() if now is None else now
    return max(0, MAX_TRIES - len(_recent(settings, now)))


def record_failure(settings, now: float | None = None) -> int:
    """Count one failed login; returns the tries left."""
    now = time.time() if now is None else now
    times = _recent(settings, now) + [now]
    settings.setValue(KEY, ",".join(f"{t:.0f}" for t in times))
    return max(0, MAX_TRIES - len(times))


def clear(settings) -> None:
    settings.remove(KEY)


def message(exc: Exception, farm: str, left: int) -> str:
    """The text shown after a failed connection, with the tries left."""
    what = kind(exc)
    if what == BAD_LOGIN:
        text = translate(
            'LoginGuard',
            'Could not log in to "{farm}": the user name or the password is wrong.'
        ).format(farm=farm)
        if left > 0:
            text += '\n' + translate(
                'LoginGuard',
                '{left} of {max} attempts left - after {max} wrong attempts within '
                '{min} minutes the server blocks your internet address for a while.'
            ).format(left=left, max=MAX_TRIES, min=WINDOW_MIN)
        else:
            text += '\n' + translate(
                'LoginGuard',
                'That was the last attempt: the server now blocks your internet '
                'address for a while. Wait at least {min} minutes before trying again.'
            ).format(min=WINDOW_MIN)
        return text + '\n' + translate(
            'LoginGuard', 'Forgot the password? Set a new one at {url}').format(url=RESET_URL)
    if what == NO_FARM:
        return translate(
            'LoginGuard',
            'There is no farm called "{farm}" on the server - check the spelling of the '
            'farm name.'
        ).format(farm=farm)
    if what == NO_ANSWER:
        if left <= 0:
            return translate(
                'LoginGuard',
                'The GeoDataFarm server does not answer. There were {max} wrong attempts '
                'from this computer within {min} minutes, so the server most likely '
                'blocks your internet address for a while - wait and try again later.'
            ).format(max=MAX_TRIES, min=WINDOW_MIN)
        return translate(
            'LoginGuard',
            'The GeoDataFarm server does not answer. Check your internet connection. If '
            'there were several wrong passwords from your internet address recently, the '
            'server blocks it for a while - wait and try again later.')
    return translate('LoginGuard', 'Could not connect to the GeoDataFarm server:') + f'\n{exc}'
