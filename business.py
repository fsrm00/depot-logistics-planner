"""Compatibility shim for core.business_model."""
import sys as _sys
from core import business_model as _impl

_sys.modules[__name__] = _impl
