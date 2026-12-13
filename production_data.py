"""Compatibility shim for persistence.production_repo."""
import sys as _sys
from persistence import production_repo as _impl

_sys.modules[__name__] = _impl
