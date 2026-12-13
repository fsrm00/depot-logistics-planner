"""Compatibility shim forwarding to persistence.local_store."""
import sys as _sys
import persistence.local_store as _impl

_sys.modules[__name__] = _impl
