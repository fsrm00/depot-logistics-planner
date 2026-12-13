"""Compatibility shim for core.grid_validation."""
import sys as _sys
from core import grid_validation as _impl

_sys.modules[__name__] = _impl
