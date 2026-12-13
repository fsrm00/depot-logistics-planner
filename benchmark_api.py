"""Compatibility shim for services.benchmark_service."""
import sys as _sys
from services import benchmark_service as _impl

_sys.modules[__name__] = _impl
