"""Compatibility shim for services.plant_workspace_service."""
import sys as _sys
from services import plant_workspace_service as _impl

_sys.modules[__name__] = _impl
