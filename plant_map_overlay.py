"""Compatibility shim for services.plant_map_overlay_service."""
import sys as _sys
from services import plant_map_overlay_service as _impl

_sys.modules[__name__] = _impl
