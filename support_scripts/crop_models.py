"""Moved to core/crop_models.py (shared with the web site). This module is an
alias: importing it gives the core module itself, so every name - private
ones too - and any monkeypatching reach the one real copy."""
import sys

try:
    from ..core import crop_models as _module
except ImportError:  # imported as a top-level package (tests, tools)
    from core import crop_models as _module

sys.modules[__name__] = _module
