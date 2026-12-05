"""ISO 11783 (ISOBUS TASKDATA) reading - see agriculture.PyAgriculture.

Messages go through :data:`translate`; each client sets it (the plugin to
Qt's translator for the "Agriculture" context, the web to gettext).
"""
from collections.abc import Callable

translate: Callable[[str], str] = lambda text: text  # noqa: E731


def set_translate(func: Callable[[str], str]) -> None:
    global translate
    translate = func
