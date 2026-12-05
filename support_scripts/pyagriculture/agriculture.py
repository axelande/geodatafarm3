"""The ISO 11783 TASKDATA reader now lives in core/pyagriculture (shared with
the web site's import). This module keeps the plugin's import path and
plugs in the plugin's translator."""
try:
    from ...core import pyagriculture as _core_pkg
    from ...core.pyagriculture.agriculture import *  # noqa: F401,F403
    from ...core.pyagriculture.agriculture import NO_VALUE_OBJECT_ID, PyAgriculture  # noqa: F401
except ImportError:  # imported as a top-level package (tests, tools)
    from core import pyagriculture as _core_pkg
    from core.pyagriculture.agriculture import *  # noqa: F401,F403
    from core.pyagriculture.agriculture import NO_VALUE_OBJECT_ID, PyAgriculture  # noqa: F401

from .. import TR

_core_pkg.set_translate(TR('Agriculture').tr)
