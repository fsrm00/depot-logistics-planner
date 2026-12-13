"""Compatibility shim for persistence.map_repo."""
import sys as _sys
from persistence import map_repo as _impl

_sys.modules[__name__] = _impl
