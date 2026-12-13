"""Compatibility shim for core.solver_diagnostics."""
import sys as _sys
from core import solver_diagnostics as _impl

_sys.modules[__name__] = _impl
