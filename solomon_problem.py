"""Compatibility shim for core.solomon_problem."""
import sys as _sys
from core import solomon_problem as _impl

_sys.modules[__name__] = _impl
