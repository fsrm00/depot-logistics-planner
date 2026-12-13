"""Compatibility shim for services.plan_projection_service."""
import sys as _sys
from services import plan_projection_service as _impl

_sys.modules[__name__] = _impl
