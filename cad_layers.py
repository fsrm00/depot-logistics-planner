"""Compatibility shim for cad_core.layers."""
import sys as _sys
from cad_core import layers as _impl

_sys.modules[__name__] = _impl
