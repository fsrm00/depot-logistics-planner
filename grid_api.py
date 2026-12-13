"""Compatibility shim for services.grid_service."""
import sys as _sys
from services import grid_service as _impl

_sys.modules[__name__] = _impl
