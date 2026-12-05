"""Moved to core/pyagriculture/sorting_utils.py (shared with the web site)."""
try:
    from ...core.pyagriculture.sorting_utils import *  # noqa: F401,F403
    from ...core.pyagriculture.sorting_utils import etree_to_dict, find_by_key  # noqa: F401
except ImportError:  # imported as a top-level package (tests, tools)
    from core.pyagriculture.sorting_utils import *  # noqa: F401,F403
    from core.pyagriculture.sorting_utils import etree_to_dict, find_by_key  # noqa: F401
