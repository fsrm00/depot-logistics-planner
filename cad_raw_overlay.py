"""Compatibility shim for cad_core.overlay_board."""
import sys as _sys
from cad_core import overlay_board as _impl

_sys.modules[__name__] = _impl
