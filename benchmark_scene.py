"""Compatibility shim for core.benchmark_scene."""
import sys as _sys
from core import benchmark_scene as _impl

_sys.modules[__name__] = _impl
