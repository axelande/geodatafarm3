"""Create farm refuses an e-mail address typed only to get past the box.

Farm "huls" was made 2026-12-21 with your1@email.com: 3.6.1 only refused
exactly your@email.com, and the welcome mail and a forgotten password go to
that address."""
import pytest

from ..database_scripts.create_new_farm import looks_made_up


@pytest.mark.parametrize('email', [
    'your@email.com', 'your1@email.com', 'YourName@gmail.com',
    'anna@example.com', 'bo@example.org', 'bo@farm.test', '', 'no-at-sign',
])
def test_made_up_addresses_are_refused(email):
    assert looks_made_up(email)


@pytest.mark.parametrize('email', [
    'anna@email.com', 'a.gauthier@gldc.fr', 'young@farm.se', ' bo@farm.se ',
])
def test_real_addresses_are_accepted(email):
    assert not looks_made_up(email)
