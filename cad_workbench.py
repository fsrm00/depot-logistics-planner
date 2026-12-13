"""Compatibility shim for services.cad_workbench_service."""
import sys as _sys
from services import cad_workbench_service as _impl

_sys.modules[__name__] = _impl
