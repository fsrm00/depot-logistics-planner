"""Compatibility shim for web_api.library_routes."""
import sys as _sys
from web_api import library_routes as _impl

_sys.modules[__name__] = _impl
