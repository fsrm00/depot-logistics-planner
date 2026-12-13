"""Compatibility shim for cad_core.corridor."""
import sys as _sys
from cad_core import corridor as _impl

_sys.modules[__name__] = _impl
