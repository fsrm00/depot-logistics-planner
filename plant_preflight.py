"""Compatibility shim for services.plant_preflight_service."""
import sys as _sys
from services import plant_preflight_service as _impl

_sys.modules[__name__] = _impl
