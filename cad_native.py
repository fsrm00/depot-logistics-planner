"""Compatibility shim for cad_core.native."""
import sys as _sys
from cad_core import native as _impl

_sys.modules[__name__] = _impl
