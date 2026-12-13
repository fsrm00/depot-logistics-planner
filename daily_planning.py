"""Compatibility shim for services.daily_planning_service."""
import sys as _sys
from services import daily_planning_service as _impl

_sys.modules[__name__] = _impl
