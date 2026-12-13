"""Delivery-input data model shared by the parsers, mapping and compiler."""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any


@dataclass
class Anomaly:
    """A retained source anomaly: never repaired by guessing."""

    code: str
    message: str
    refs: list[str] = field(default_factory=list)
    severity: str = 'warning'

    def as_dict(self) -> dict[str, Any]:
        return {'code': self.code, 'message': self.message, 'refs': list(self.refs), 'severity': self.severity}


@dataclass
class DayBlock:
    index: int
    label_raw: str
    label_number: int | None
    start_col: str
    end_col: str
    width: int
    date_raw: str | None
    date_iso: str | None
    date_kind: str  # serial | text | formula_cache_broken | empty | invalid
    formula: str | None
    slots: list[str]
    anomalies: list[Anomaly] = field(default_factory=list)


@dataclass
class ScopeCell:
    ref: str
    text: str
    day_index: int
    day_label: str
    end_day_index: int
    end_day_label: str
    cars: list[int]
    unknown_car_marker: bool
    annotations: list[str]
    parse_status: str  # cars | cars_with_unknown | move_event | free_text
    merge_ref: str | None
    start_col: str = ''
    end_col: str = ''
    start_hour: int = 1
    end_hour: int = 1
    start_slot_label: str | None = None
    end_slot_label: str | None = None
    duration_hours: int = 1
    daily_slices: list[dict[str, Any]] = field(default_factory=list)


@dataclass
class ProcessRow:
    plan_sheet: str
    row: int
    serial_raw: str | None
    name: str
    workstation: str | None
    work_item: str | None
    car_type_raw: str | None
    owner_raw: str | None
    region_title: str | None
    scopes: list[ScopeCell] = field(default_factory=list)
    anomalies: list[Anomaly] = field(default_factory=list)


@dataclass
class PlanSheet:
    name: str
    visible: bool
    day_blocks: list[DayBlock]
    processes: list[ProcessRow]
    regions: list[dict[str, Any]]
    anomalies: list[Anomaly]

    def as_dict(self) -> dict[str, Any]:
        return {
            'name': self.name,
            'visible': self.visible,
            'day_blocks': [_day_dict(block) for block in self.day_blocks],
            'processes': [
                {
                    'plan_sheet': proc.plan_sheet,
                    'row': proc.row,
                    'serial_raw': proc.serial_raw,
                    'name': proc.name,
                    'workstation': proc.workstation,
                    'work_item': proc.work_item,
                    'car_type_raw': proc.car_type_raw,
                    'owner_raw': proc.owner_raw,
                    'region_title': proc.region_title,
                    'scopes': [_scope_dict(scope) for scope in proc.scopes],
                    'anomalies': [item.as_dict() for item in proc.anomalies],
                }
                for proc in self.processes
            ],
            'regions': self.regions,
            'anomalies': [item.as_dict() for item in self.anomalies],
        }


def _day_dict(block: DayBlock) -> dict[str, Any]:
    return {
        'index': block.index,
        'label_raw': block.label_raw,
        'label_number': block.label_number,
        'start_col': block.start_col,
        'end_col': block.end_col,
        'width': block.width,
        'date_raw': block.date_raw,
        'date_iso': block.date_iso,
        'date_kind': block.date_kind,
        'formula': block.formula,
        'slots': list(block.slots),
        'anomalies': [item.as_dict() for item in block.anomalies],
    }


def _scope_dict(scope: ScopeCell) -> dict[str, Any]:
    return {
        'ref': scope.ref,
        'text': scope.text,
        'day_index': scope.day_index,
        'day_label': scope.day_label,
        'end_day_index': scope.end_day_index,
        'end_day_label': scope.end_day_label,
        'cars': list(scope.cars),
        'unknown_car_marker': scope.unknown_car_marker,
        'annotations': list(scope.annotations),
        'parse_status': scope.parse_status,
        'merge_ref': scope.merge_ref,
        'start_col': scope.start_col,
        'end_col': scope.end_col,
        'start_hour': scope.start_hour,
        'end_hour': scope.end_hour,
        'start_slot_label': scope.start_slot_label,
        'end_slot_label': scope.end_slot_label,
        'duration_hours': scope.duration_hours,
        'daily_slices': list(scope.daily_slices),
    }


@dataclass
class BomNode:
    sheet: str
    row: int
    level: int
    code: str | None
    name: str
    qty_raw: str | None
    qty: float | None
    unit: str | None
    item_type: str | None
    remark: str | None
    parent_code: str | None
    l2_code: str | None
    l2_name: str | None
    path: list[str]
    anomalies: list[Anomaly] = field(default_factory=list)

    @property
    def key(self) -> tuple[str, int]:
        return (self.sheet, self.row)

    def as_dict(self) -> dict[str, Any]:
        return {
            'sheet': self.sheet,
            'row': self.row,
            'level': self.level,
            'code': self.code,
            'name': self.name,
            'qty_raw': self.qty_raw,
            'qty': self.qty,
            'unit': self.unit,
            'item_type': self.item_type,
            'remark': self.remark,
            'parent_code': self.parent_code,
            'l2_code': self.l2_code,
            'l2_name': self.l2_name,
            'path': list(self.path),
            'anomalies': [item.as_dict() for item in self.anomalies],
        }
