"""Compatibility shim for cad_core.terrain."""
import sys as _sys
from cad_core import terrain as _impl

_sys.modules[__name__] = _impl
