"""Client for the plant-protection product lookup on www.geodatafarm.com/api/.

The spraying journal asks for the product and its registration number
(:mod:`support_scripts.journal_fields`), and both were free text until
now - typed off the can, with nothing to catch a transposed digit or a
product whose approval ran out two seasons ago.

The register behind this is Kemikalieinspektionen's. There is no API and
no bulk download; a person downloads their export by hand and an
importer on the GeoDataFarm web site turns it into a searchable register
(see ``geodatafarm_web``, ``apps/pesticides``). That is also why this is a
lookup rather than a copy: the register is a shared, dated artefact, and a
plugin carrying its own would drift from the web site's.

Per country, and it declares which ones it has. A farm in a country the
API has no register for gets no search and keeps typing, which is the
same graceful nothing the Hjälpredan does outside Sweden (see
:func:`supported_countries` and hjalpredan_client.applies_in).

Nothing here raises on a network failure. The product fields are
typeable, and a journal entry must never be blocked by a server being
unreachable.
"""
from typing import Self
from urllib.parse import quote

import requests

from .__init__ import TR

__author__ = 'Axel Horteborn'

# The web site since 2026-12 (the same paths as the old api.geodatafarm.com).
BASE_URL = 'https://www.geodatafarm.com/api/pesticide-register'
# Short, because a person is waiting on a search box.
TIMEOUT_S = 15
# Shorter still for the conditions check, which runs when Save is pressed:
# a slow server must not turn saving a journal entry into a wait, and the
# check is help, not a gate - see GeoDataFarm._warn_about_conditions.
CHECK_TIMEOUT_S = 5

# How many hits to ask for. The register holds ~600 usable products for
# Sweden and the purpose filter roughly halves that, so this is generous
# for anything a farmer would actually type - and the answer says whether
# it was truncated.
DEFAULT_LIMIT = 50

try:
    from ..core.pesticide_text import *  # noqa: F401,F403
    from ..core.pesticide_text import UNFILTERED_PURPOSES, _status_text  # noqa: F401
except ImportError:  # imported as a top-level package (tests, tools)
    from core.pesticide_text import *  # noqa: F401,F403
    from core.pesticide_text import UNFILTERED_PURPOSES, _status_text  # noqa: F401


class PesticideUnavailable(Exception):
    """The register could not be reached or did not answer usefully. The
    caller should carry on and let the user type - never fatal."""


class PesticideClient:
    """Thin client for the register's options and search endpoints."""

    def __init__(self: Self, base_url: str = BASE_URL, timeout: int = TIMEOUT_S) -> None:
        translate = TR('PesticideClient')
        self.tr = translate.tr
        self.base_url = base_url.rstrip('/')
        self.timeout = timeout

    def options(self: Self) -> dict:
        """Which countries have a register, out of which export, plus the
        vocabulary the filters accept.

        Worth calling before offering the search at all: a country whose
        ``generation`` is null has no import behind it, and a search box
        that always returns nothing is worse than no search box.
        """
        return self._get('', {})

    def search(self: Self, country: str, query: str = '', purpose: str = '',
               status: str = '', limit: int = DEFAULT_LIMIT) -> dict:
        """Products matching ``query``.

        Parameters
        ----------
        country: str
            The farm's country - see journal_fields.farm_country.
        query: str
            Free text, matched against the product name and the
            registration number.
        purpose: str
            One of the journal's own purpose choices. Usually already
            answered on the form, and it is what cuts the register down
            to a shortlist before the user types anything.
        status: str
            Comma-separated statuses, or 'any'. Left out, the API
            returns what may still be sprayed today - so a withdrawn
            product has to be asked for, which is the right default for
            a form being filled in now and the wrong one for reading an
            old entry back.
        """
        params = {'country': country, 'limit': limit}
        if query:
            params['q'] = query
        if purpose and purpose not in UNFILTERED_PURPOSES:
            params['purpose'] = purpose
        if status:
            params['status'] = status
        return self._get('/products', params)

    def conditions(self: Self, registration_number: str) -> dict:
        """The conditions of use behind one registration's decision.

        One row per approved use - crop, equipment, BBCH window,
        treatments per year, days to harvest, maximum dose - read out of
        Kemikalieinspektionen's "Villkor för användning" attachment by the
        web site (``geodatafarm_web``, ``apps/pesticides/pesticide_conditions.py``).
        The register export the search runs on carries none of this.

        ``available`` false in the answer means no decision has been
        fetched for that registration; it is not an error and the product
        is still perfectly pickable.
        """
        return self._get(
            f'/products/{quote(str(registration_number).strip())}/conditions',
            {})

    def check(self: Self, registration_number: str, rate=None, bbch=None) -> dict:
        """What a journal entry says that no approved use of this product
        allows.

        The rule lives on the server, not here, so that this plugin and
        the web site cannot disagree about a compliance statement - the
        same reason the Hjälpredan is served rather than copied. It warns
        only when the entry is outside *every* approved use; which row
        applies depends on the crop, and the API deliberately does not
        guess that. The answer's ``messages`` are ready sentences per
        language - see :func:`warning_lines`.

        ``rate`` and ``bbch`` are the journal's own strings, as typed.
        Only what was entered is sent; a dimension left blank is simply not
        checked.
        """
        params = {}
        if rate not in (None, ''):
            params['rate'] = str(rate)
        if bbch not in (None, ''):
            params['bbch'] = str(bbch)
        return self._get(
            f'/products/{quote(str(registration_number).strip())}/conditions/check',
            params)

    def _get(self: Self, path: str, params: dict) -> dict:
        try:
            response = requests.get(self.base_url + path, params=params,
                                    timeout=self.timeout)
        except requests.RequestException as e:
            raise PesticideUnavailable(self.tr(
                'Could not reach the product register: {}').format(e)) from e
        if response.status_code != 200:
            raise PesticideUnavailable(self.tr(
                'The product register answered {}.').format(response.status_code))
        try:
            return response.json()
        except ValueError as e:
            raise PesticideUnavailable(self.tr(
                'The product register sent something that was not JSON.')) from e
