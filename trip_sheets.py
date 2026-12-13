"""Compatibility shim for core.trip_sheets."""
import sys as _sys
from core import trip_sheets as _impl

_sys.modules[__name__] = _impl
