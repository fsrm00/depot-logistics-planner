"""Compatibility shim for cad_core.script_pipeline."""
import sys as _sys
from cad_core import script_pipeline as _impl

_sys.modules[__name__] = _impl
