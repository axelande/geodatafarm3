"""Client for the Hjälpredan lookup on api.geodatafarm.com.

The spraying journal's ``adapted_buffer_m`` is the one number on
Jordbruksverket's form whose row says "använd hjälpredan"
(:mod:`support_scripts.journal_fields`). The tables behind it are
Kemikalieinspektionen's, and they were transcribed cell by cell into the
GeoDataFarm API (``geodatafarm_mobile/api``, module ``hjalpredan``) - so
this plugin calls that rather than carrying a second copy. Two
transcriptions of 1062 cells diverge sooner or later, and the one number
they must never disagree about is a compliance number: the plugin and
the phone app have to give an inspector the same answer.

The endpoints take no session. Nothing about a farm goes in or comes out
- the inputs are a temperature, a wind speed and a few equipment
settings, and the answer is published in a booklet anyone can download.
That is also what makes this reachable from here at all: the plugin
stores only the *hash* of the farm password (see
database_scripts/create_new_farm.py), which is the one thing
``/api/login`` cannot accept, because it hashes what it is given.

Nothing here raises on a network failure. The Hjälpredan is a
convenience on top of a field the user can always fill in by hand, and a
journal entry must never be blocked by a server being unreachable -
:class:`HjalpredanError` is for a *rejected* input (the API answers 422
naming the tabulated range), which is worth showing the user because
they can fix it.
"""
from typing import Self

import requests

from .__init__ import TR

__author__ = 'Axel Horteborn'

BASE_URL = 'https://api.geodatafarm.com/api/hjalpredan'
# Short: this sits behind a button the user pressed and is waiting on. A
# slow answer is worse than no answer, because the field is typeable.
TIMEOUT_S = 15

try:
    from ..core.hjalpredan_inputs import *  # noqa: F401,F403
    from ..core.hjalpredan_inputs import (  # noqa: F401
        _missing_boom_columns, _number, _resolve_boom_columns, _wire)
except ImportError:  # imported as a top-level package (tests, tools)
    from core.hjalpredan_inputs import *  # noqa: F401,F403
    from core.hjalpredan_inputs import (  # noqa: F401
        _missing_boom_columns, _number, _resolve_boom_columns, _wire)


class HjalpredanError(Exception):
    """An input the Hjälpredan rejects - out of the tabulated range, or a
    column that does not exist. The message is the API's own, which names
    the range or the column set, so it is worth showing verbatim."""


class HjalpredanUnavailable(Exception):
    """The lookup could not be reached or did not answer usefully. Distinct
    from :class:`HjalpredanError` because the user can do nothing about
    it except type the distance in themselves."""


class HjalpredanClient:
    """Thin client for the two adapted-buffer-distance endpoints."""

    def __init__(self: Self, base_url: str = BASE_URL, timeout: int = TIMEOUT_S) -> None:
        translate = TR('HjalpredanClient')
        self.tr = translate.tr
        self.base_url = base_url.rstrip('/')
        self.timeout = timeout

    def options(self: Self) -> dict:
        """The tabulated steps and the edition, straight from the server.

        Worth preferring over this module's own constants wherever a list
        is shown to the user: the tables get revised, and a plugin build
        still offering a step the server has dropped would produce
        readings the server never gave.
        """
        return self._get('', {})

    def boom_sprayer(self: Self, temperature_c, wind_speed_ms, boom_height_cm,
                     sensitivity, used_dose=None, label_maximum_dose=None,
                     dose=None, spray_quality=None, drift_reduction_percent=None,
                     nearest_object=None) -> dict:
        """The adapted buffer distance for a lantbruksspruta med bom.

        Parameters are the journal's own values; the caller passes them
        as they were entered and this translates. ``dose`` is the class
        (quarter/half/full) when it is already known, otherwise pass
        ``used_dose`` with ``label_maximum_dose`` and let the server work
        the class out - the fraction is of the label's *highest* dose,
        not of the dose that was planned.
        """
        params = {
            'temperature_c': temperature_c,
            'wind_speed_ms': wind_speed_ms,
            'boom_height_cm': boom_height_cm,
            'sensitivity': sensitivity,
        }
        self._add_dose(params, dose, used_dose, label_maximum_dose)
        if spray_quality:
            params['spray_quality'] = spray_quality
        if drift_reduction_percent is not None:
            params['drift_reduction_percent'] = drift_reduction_percent
        if nearest_object:
            params['nearest_object'] = nearest_object
        return self._get('/boom-sprayer', params)

    def orchard_sprayer(self: Self, wind_speed_ms, foliage, sensitivity,
                        used_dose=None, label_maximum_dose=None, dose=None,
                        drift_reduction_percent=None, nearest_object=None) -> dict:
        """The adapted buffer distance for a fläktspruta i fruktodling.

        Note the different input list: no temperature and no boom height,
        and the wind speed is the one measured at 4 m inside the
        planting. That is the booklet's model, not a simplification.
        """
        params = {
            'wind_speed_ms': wind_speed_ms,
            'foliage': foliage,
            'sensitivity': sensitivity,
        }
        self._add_dose(params, dose, used_dose, label_maximum_dose)
        if drift_reduction_percent is not None:
            params['drift_reduction_percent'] = drift_reduction_percent
        if nearest_object:
            params['nearest_object'] = nearest_object
        return self._get('/orchard-sprayer', params)

    @staticmethod
    def _add_dose(params, dose, used_dose, label_maximum_dose):
        """Either the class outright, or the pair the server derives it
        from. Sending neither lets the server say so in its own words,
        which names both accepted forms."""
        if dose:
            params['dose'] = dose
        elif used_dose is not None and label_maximum_dose is not None:
            params['used_dose'] = used_dose
            params['label_maximum_dose'] = label_maximum_dose

    def _get(self: Self, path: str, params: dict) -> dict:
        try:
            response = requests.get(self.base_url + path, params=params,
                                    timeout=self.timeout)
        except requests.RequestException as e:
            raise HjalpredanUnavailable(self.tr(
                'Could not reach the Hjälpredan service: {}').format(e)) from e
        if response.status_code == 422:
            # The API's 422s are all inputs the caller can fix, and the
            # message names the tabulated range or the column set.
            raise HjalpredanError(_detail(response, self.tr(
                'The Hjälpredan rejected those values.')))
        if response.status_code != 200:
            raise HjalpredanUnavailable(self.tr(
                'The Hjälpredan service answered {}.').format(response.status_code))
        try:
            return response.json()
        except ValueError as e:
            raise HjalpredanUnavailable(self.tr(
                'The Hjälpredan service sent something that was not JSON.')) from e


def _detail(response, fallback):
    """FastAPI puts the reason in ``detail``; fall back if it did not."""
    try:
        payload = response.json()
    except ValueError:
        return fallback
    detail = payload.get('detail') if isinstance(payload, dict) else None
    if isinstance(detail, list):
        # FastAPI's own validation errors are a list of dicts.
        return '; '.join(str(item.get('msg', item)) for item in detail)
    return str(detail) if detail else fallback
