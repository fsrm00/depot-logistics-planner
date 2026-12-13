"""Compatibility shim for web_api.drawing_routes."""
import sys as _sys
from web_api import drawing_routes as _impl

_sys.modules[__name__] = _impl
