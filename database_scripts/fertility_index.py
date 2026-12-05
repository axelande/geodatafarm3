"""Moved to core/fertility_index.py (shared with the web site). This module is
an alias: importing it gives the core module itself."""
import sys

try:
    from ..core import fertility_index as _module
except ImportError:  # imported as a top-level package (tests, tools)
    from core import fertility_index as _module

sys.modules[__name__] = _module
