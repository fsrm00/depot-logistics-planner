"""Compatibility shim for core.domain_model."""
import sys as _sys
from core import domain_model as _impl

_sys.modules[__name__] = _impl
