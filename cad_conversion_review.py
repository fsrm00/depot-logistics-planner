"""Compatibility shim for cad_core.conversion_review."""
import sys as _sys
from cad_core import conversion_review as _impl

_sys.modules[__name__] = _impl
