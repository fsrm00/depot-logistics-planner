"""Compatibility shim for core.vrptw_validation."""
import sys as _sys
from core import vrptw_validation as _impl

_sys.modules[__name__] = _impl
