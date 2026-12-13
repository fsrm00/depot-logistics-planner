"""Compatibility shim for core.consolidation_search."""
import sys as _sys
from core import consolidation_search as _impl

_sys.modules[__name__] = _impl
