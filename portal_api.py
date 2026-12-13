"""Compatibility shim for services.portal_service."""
import sys as _sys
from services import portal_service as _impl

_sys.modules[__name__] = _impl
