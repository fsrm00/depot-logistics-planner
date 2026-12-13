"""Compatibility shim for cad_core.agent_repair."""
import sys as _sys
from cad_core import agent_repair as _impl

_sys.modules[__name__] = _impl
