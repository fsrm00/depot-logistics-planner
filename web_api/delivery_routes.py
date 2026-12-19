"""HTTP route dispatcher and public facade for /api/delivery/*."""
from __future__ import annotations

from typing import Any

from delivery_input.xlsx import index_to_col
from services.daily_planning_service import DailyPlanningWorkspace
from services.delivery_compiler import (
    DeliveryApiError,
    _count,
    _is_number,
    _now,
    _require,
    _safe_draft_name,
)
from services.delivery_demo import (
    ARCHIVE_MAP_PREFIXES,
    ARCHIVE_MAP_SUBDIRS,
    DEFAULT_ROUTING_MODE,
    DEMO_BOM_ROWS,
    DEMO_BOM_SHEET,
    DEMO_DAY_SPECS,
    DEMO_PLAN_SHEET,
    DEMO_PROCESS_ROWS,
    DRAFT_DIR,
    DRAFT_SUFFIX,
    DRAFT_VERSION,
    MAX_DRAFT_CHARS,
    MAX_MAP_PROJECT_BYTES,
    MAX_MAP_PROJECT_FILES,
    MAX_MAP_PROJECTS,
    MAX_NAMES_PER_PROJECT,
    MAX_SNAPSHOTS,
    MAX_SOURCE_BYTES,
    OVERRIDE_KEYS,
    SKIP_MAP_SUBDIRS,
    SOURCE_MODES,
    VERSION,
    _DAY_START_COLUMN,
    _DAY_WIDTH,
    _write_demo_workbook,
    demo_bom_sheet,
    demo_defaults,
    demo_mapping_payload,
    demo_plan_sheet,
)
from services.delivery_workspace_service import DeliveryWorkspaceService


class DeliveryWorkspace(DeliveryWorkspaceService):
    def _facade_attr(self, name: str, default: Any) -> Any:
        return globals().get(name, default)

    def dispatch(self, route: str, data: dict[str, Any] | None = None) -> dict[str, Any]:
        data = data if isinstance(data, dict) else {}
        if route.startswith('daily/'):
            if self.daily_planning is None:
                self.daily_planning = DailyPlanningWorkspace(self)
            return self.daily_planning.dispatch(route.removeprefix('daily/'), data)
        if route == 'presets':
            return self.presets()
        if route == 'load':
            return self.load(data)
        if route == 'preprocess':
            return self.preprocess(data)
        if route == 'filter-day':
            return self.filter_day(data)
        if route == 'save-draft':
            return self.save_draft(data)
        if route == 'rename-draft':
            return self.rename_draft(data)
        if route == 'delete-draft':
            return self.delete_draft(data)
        if route == 'build-snapshot':
            return self.build_snapshot(data)
        if route == 'map-route':
            return self.map_route(data)
        if route == 'snapshot':
            return self.get_snapshot(data.get('snapshot_id'))
        if route == 'rename-snapshot':
            return self.rename_snapshot(data)
        if route == 'delete-snapshot':
            return self.delete_snapshot(data)
        if route == 'snapshots':
            return {'version': VERSION, 'snapshots': self.list_snapshots()}
        if route == 'pick-file':
            return self.pick_file(data)
        raise DeliveryApiError('UNKNOWN_DELIVERY_ENDPOINT', f'未知接口：{route}', status=404)


__all__ = [
    'ARCHIVE_MAP_PREFIXES',
    'ARCHIVE_MAP_SUBDIRS',
    'DEFAULT_ROUTING_MODE',
    'DEMO_BOM_ROWS',
    'DEMO_BOM_SHEET',
    'DEMO_DAY_SPECS',
    'DEMO_PLAN_SHEET',
    'DEMO_PROCESS_ROWS',
    'DRAFT_DIR',
    'DRAFT_SUFFIX',
    'DRAFT_VERSION',
    'DeliveryApiError',
    'DeliveryWorkspace',
    'DeliveryWorkspaceService',
    'MAX_DRAFT_CHARS',
    'MAX_MAP_PROJECTS',
    'MAX_MAP_PROJECT_BYTES',
    'MAX_MAP_PROJECT_FILES',
    'MAX_NAMES_PER_PROJECT',
    'MAX_SNAPSHOTS',
    'MAX_SOURCE_BYTES',
    'OVERRIDE_KEYS',
    'SKIP_MAP_SUBDIRS',
    'SOURCE_MODES',
    'VERSION',
    '_DAY_START_COLUMN',
    '_DAY_WIDTH',
    '_count',
    '_is_number',
    '_now',
    '_require',
    '_safe_draft_name',
    '_write_demo_workbook',
    'demo_bom_sheet',
    'demo_defaults',
    'demo_mapping_payload',
    'demo_plan_sheet',
    'index_to_col',
]
