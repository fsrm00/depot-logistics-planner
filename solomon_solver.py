"""Compatibility shim for services.solomon_solver_service."""
import sys as _sys
from services import solomon_solver_service as _impl

_sys.modules[__name__] = _impl
