"""Compatibility shim for core.editor_commands."""
import sys as _sys
from core import editor_commands as _impl

_sys.modules[__name__] = _impl
