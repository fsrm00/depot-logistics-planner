"""Compatibility shim for core.consolidation_validation."""
import sys as _sys
from core import consolidation_validation as _impl

_sys.modules[__name__] = _impl
