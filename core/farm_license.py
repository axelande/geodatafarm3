"""GeoDataFarm Pro, licensed per farm.

One Lemon Squeezy activation per farm, whatever computer, plugin or web page
it is used from: the activation lives in the farm's own database
(``public.pro_license``, one row), so everyone who opens the farm - in QGIS
on any machine, or on geodatafarm.com - sees the same licence, and the key
uses one activation slot (instance name ``farm:<farm name>``) however many
places it is used.

Shared by the plugin (database_scripts/crop_simulation.py) and the web site.
Every function takes a runner (core/sql_runner.py) and, where the network is
needed, a :class:`~core.license_client.LicenseClient`.

Validation: a licence checked within :data:`VALIDATE_EVERY_S` is trusted
without asking Lemon Squeezy again (a farm opened in several places must not
hammer the API); a network failure is forgiven for
:data:`OFFLINE_GRACE_S` after the last good check; a *rejected* licence
(refunded, expired, deactivated) fails closed at once.
"""
from datetime import datetime, timezone

from .license_client import LicenseError
from .sql_runner import ident

TABLE = 'pro_license'
VALIDATE_EVERY_S = 24 * 60 * 60
OFFLINE_GRACE_S = 14 * 24 * 60 * 60
# last_validated is the database server's now(); the age is measured with
# this computer's clock, which may run a little behind. A check "from the
# future" within this margin still counts (a stamp further ahead does not -
# the table is writable by the farm's users).
CLOCK_SKEW_S = 10 * 60
CHECKOUT_URL = ("https://geodatafarm.lemonsqueezy.com/checkout/buy/"
                "d4ac5d92-d55b-4798-b764-8faff5493c69?media=0&logo=0&discount=0")

_T = 'public.' + ident(TABLE)


def instance_name(farm_name):
    """The activation's name at Lemon Squeezy: the farm, not a machine."""
    return 'farm:{}'.format(farm_name)


def ensure_table(db):
    db.run(
        "CREATE TABLE IF NOT EXISTS " + _T + " ("
        " id smallint PRIMARY KEY DEFAULT 1 CHECK (id = 1),"
        " license_key text NOT NULL, instance_id text NOT NULL,"
        " instance_name text, activated_at timestamptz NOT NULL DEFAULT now(),"
        " activated_by text, last_validated timestamptz)")


def read(db):
    """The farm's licence as a dict, or None."""
    ensure_table(db)
    rows = db.rows("SELECT license_key, instance_id, instance_name, activated_at,"  # nosec B608
                   " activated_by, last_validated FROM " + _T + " WHERE id = 1")
    if not rows:
        return None
    keys = ('license_key', 'instance_id', 'instance_name', 'activated_at',
            'activated_by', 'last_validated')
    return dict(zip(keys, rows[0]))


def store(db, license_key, instance_id, name, by='', validated=True):
    """Saves the farm's licence. ``validated=False`` for a key whose state
    isn't known (e.g. moved from a computer's settings) - the next
    :func:`check` then asks Lemon Squeezy."""
    ensure_table(db)
    db.run(
        "INSERT INTO " + _T + " (id, license_key, instance_id, instance_name,"  # nosec B608
        " activated_at, activated_by, last_validated)"
        " VALUES (1, %s, %s, %s, now(), %s, CASE WHEN %s THEN now() END)"
        " ON CONFLICT (id) DO UPDATE SET license_key = EXCLUDED.license_key,"
        " instance_id = EXCLUDED.instance_id, instance_name = EXCLUDED.instance_name,"
        " activated_at = EXCLUDED.activated_at, activated_by = EXCLUDED.activated_by,"
        " last_validated = EXCLUDED.last_validated",
        (license_key, instance_id, name, by, bool(validated)))


def forget(db):
    ensure_table(db)
    db.run("DELETE FROM " + _T + " WHERE id = 1")  # nosec B608


def activate(db, client, license_key, farm_name, by=''):
    """Activates ``license_key`` for the farm and stores it.

    A key the farm already holds is not activated again (that would spend a
    second slot on the same farm). Returns ``(True, '')`` or ``(False,
    error)``; raises :class:`LicenseError` when Lemon Squeezy can't be
    reached."""
    license_key = (license_key or '').strip()
    if not license_key:
        return False, 'empty'
    current = read(db)
    if current and current['license_key'] == license_key:
        return True, ''
    payload = client.activate(license_key, instance_name(farm_name))
    if not payload.get('activated'):
        return False, payload.get('error') or ''
    instance = payload.get('instance') or {}
    store(db, license_key, instance.get('id', ''), instance.get('name')
          or instance_name(farm_name), by)
    return True, ''


def deactivate(db, client):
    """Frees the farm's activation slot (e.g. to move the key to another
    farm) and forgets the licence. Forgets it even if Lemon Squeezy can't be
    reached - the slot can be freed from the customer portal."""
    current = read(db)
    if current:
        try:
            client.deactivate(current['license_key'], current['instance_id'])
        except LicenseError:
            pass
    forget(db)


def _age_s(when, now):
    if when is None:
        return None
    if when.tzinfo is None:
        when = when.replace(tzinfo=timezone.utc)
    return (now - when).total_seconds()


def check(db, client, now=None):
    """Whether the farm is licensed now: ``(bool, error text)``.

    Trusts a check younger than :data:`VALIDATE_EVERY_S`; otherwise asks
    Lemon Squeezy, forgiving an unreachable server for
    :data:`OFFLINE_GRACE_S` after the last good check."""
    now = now or datetime.now(timezone.utc)
    current = read(db)
    if not current:
        return False, ''
    age = _age_s(current['last_validated'], now)
    if age is not None and -CLOCK_SKEW_S <= age <= VALIDATE_EVERY_S:
        return True, ''
    try:
        payload = client.validate(current['license_key'], current['instance_id'])
    except LicenseError:
        return age is not None and -CLOCK_SKEW_S <= age <= OFFLINE_GRACE_S, ''
    if payload.get('valid'):
        db.run("UPDATE " + _T + " SET last_validated = now() WHERE id = 1")  # nosec B608
        return True, ''
    db.run("UPDATE " + _T + " SET last_validated = NULL WHERE id = 1")  # nosec B608
    return False, payload.get('error') or ''
