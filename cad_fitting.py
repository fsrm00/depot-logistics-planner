"""Compatibility shim for cad_core.fitting."""
import sys as _sys
from cad_core import fitting as _impl

_sys.modules[__name__] = _impl
