"""Compatibility shim for web_api.delivery_routes."""
import sys as _sys
from web_api import delivery_routes as _impl

_sys.modules[__name__] = _impl
