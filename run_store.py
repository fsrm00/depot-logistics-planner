"""Compatibility shim for persistence.run_repo."""
import sys as _sys
from persistence import run_repo as _impl

_sys.modules[__name__] = _impl
