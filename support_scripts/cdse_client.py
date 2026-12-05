"""Moved to core/cdse_client.py (shared with the web site)."""
try:
    from ..core.cdse_client import *  # noqa: F401,F403
except ImportError:  # imported as a top-level package (tests, tools)
    from core.cdse_client import *  # noqa: F401,F403
