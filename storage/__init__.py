"""Compatibility shim for core.storage_codec."""
import sys as _sys
from core import storage_codec as _impl

_sys.modules[__name__] = _impl
