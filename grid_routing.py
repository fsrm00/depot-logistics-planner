"""Compatibility shim for core.grid_routing."""
import sys as _sys
from core import grid_routing as _impl

_sys.modules[__name__] = _impl
