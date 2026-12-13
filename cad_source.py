"""Compatibility shim for cad_core.source_jobs."""
import sys as _sys
from cad_core import source_jobs as _impl

_sys.modules[__name__] = _impl
