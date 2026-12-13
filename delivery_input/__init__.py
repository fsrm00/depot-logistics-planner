"""Historical maintenance plan + BOM -> delivery input compiler.

Read-only over the original workbooks; explicit mapping only.

Modules
-------
- ``xlsx``          minimal read-only OOXML reader (no third-party dependency)
- ``model``         shared dataclasses
- ``plan_parser``   day blocks/dates/merges/car scopes -> day process records
- ``bom_parser``    dotted BOM hierarchy -> explicit node tree
- ``mapping``       strict explicit mapping configuration
- ``compiler``      day records + material demands + delivery candidates + gaps
- ``synthetic``     independent synthetic overlay -> plant_transport snapshot
- ``process_dict``  optional 工序清单 reader (hidden sheets explicitly ignored)
- ``mapping_assist`` read-only 工序<->BOM candidate suggestions + day pilots
- ``preprocessor``   deterministic fixed-template preprocessor (plan + BOM -> mapping + remark audit + tiers)
"""
from __future__ import annotations

__all__ = ['__version__']
__version__ = '1.0.0'
