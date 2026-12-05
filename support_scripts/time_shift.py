"""Moved to core/time_shift.py (shared with the web site's text import)."""
try:
    from ..core.time_shift import STRATEGIES, TimeShiftMatcher, match_source_indexes, shift_import_attributes  # noqa: F401
except ImportError:  # imported as a top-level package (tests, tools)
    from core.time_shift import STRATEGIES, TimeShiftMatcher, match_source_indexes, shift_import_attributes  # noqa: F401
