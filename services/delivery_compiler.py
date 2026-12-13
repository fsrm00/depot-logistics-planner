"""Route 2C three-tier parameter validation, location binding, and ProblemSnapshot compiler."""
from __future__ import annotations

import re
from copy import deepcopy
from datetime import datetime
from pathlib import Path
from typing import Any
from uuid import uuid4

from delivery_input.compiler import compile_inputs
from delivery_input.preprocessor import load_template_rules
from delivery_input.synthetic import OverlayError, build_raw_snapshot
from plant_problem import PlantProblemError, compile_plant_problem
from services.delivery_demo import (
     _BAD_NAME_CHARS,
    _DRAFT_NAME_RE,
    DEFAULT_ROUTING_MODE,
    DRAFT_SUFFIX,
    VERSION,
)
from services.plant_map_overlay_service import (
    MapOverlayError,
    build_map_context,
    cached_map_call,
)

class DeliveryApiError(ValueError):
    """Structured API error: ``{issue: {code, message}}`` plus an HTTP status."""

    def __init__(self, code: str, message: str, status: int = 400, *, details: dict | None = None):
        super().__init__(message)
        self.code = code
        self.message = message
        self.status = status
        self.details = details or {}

    @property
    def issue(self) -> dict[str, Any]:
        payload: dict[str, Any] = {'code': self.code, 'message': self.message}
        if self.details:
            payload['details'] = deepcopy(self.details)
        return payload


def _require(payload: dict, key: str, kind: type | tuple[type, ...], where: str):
    if key not in payload:
        raise DeliveryApiError('MISSING_FIELD', f'{where}.{key} 必填', details={'where': where, 'field': key})
    value = payload[key]
    if not isinstance(value, kind):
        raise DeliveryApiError('BAD_FIELD', f'{where}.{key} 类型应为 {kind}', details={'where': where, 'field': key})
    return value


def _now() -> str:
    return datetime.now().astimezone().isoformat(timespec='seconds')


def _is_number(value: Any) -> bool:
    return type(value) in (int, float) and value == value and abs(value) != float('inf')


def _safe_draft_name(raw: Any) -> tuple[str, str]:
    """Return ``(display_name, file_stem)`` for a draft name, or raise.

    The name is user-facing (Chinese allowed) but never a path: separators,
    ``..``, absolute paths and control characters are rejected outright instead
    of being silently rewritten, so a typo cannot create a file elsewhere.
    """
    if not isinstance(raw, str):
        raise DeliveryApiError('DRAFT_NAME_INVALID', '草稿名称必须是字符串')
    name = raw.strip()
    if name.lower().endswith(DRAFT_SUFFIX):
        name = name[: -len(DRAFT_SUFFIX)].strip()
    if not name:
        raise DeliveryApiError('DRAFT_NAME_INVALID', '草稿名称不能为空')
    if len(name) > 80:
        raise DeliveryApiError('DRAFT_NAME_INVALID', '草稿名称不能超过 80 个字符')
    if name in ('.', '..'):
        raise DeliveryApiError('DRAFT_NAME_INVALID', '草稿名称不能是 . 或 ..')
    if '..' in name or '/' in name or '\\' in name:
        raise DeliveryApiError('DRAFT_NAME_INVALID', '草稿名称不能包含 .. 或路径分隔符')
    if any(char in name for char in _BAD_NAME_CHARS) or any(ord(char) < 32 for char in name):
        raise DeliveryApiError('DRAFT_NAME_INVALID', '草稿名称包含不允许的字符')
    if Path(name).is_absolute() or Path(name).name != name:
        raise DeliveryApiError('DRAFT_NAME_INVALID', '草稿名称只能是文件名，不能带目录')
    if not _DRAFT_NAME_RE.match(name):
        raise DeliveryApiError('DRAFT_NAME_INVALID', '草稿名称含不支持的字符（可用中文、字母、数字、括号、短横线）')
    return (name, name)



def _count(items) -> dict[str, int]:
    counts: dict[str, int] = {}
    for item in items:
        counts[str(item)] = counts.get(str(item), 0) + 1
    return counts


_SCOPE_SPLIT_RE = re.compile(r'[\s,，、;；/|]+')


def _split_scope_tokens(raw: Any) -> list[str]:
    if raw is None:
        return []
    if isinstance(raw, (list, tuple, set)):
        out: list[str] = []
        for item in raw:
            out.extend(_split_scope_tokens(item))
        return out
    text = str(raw).strip()
    if not text:
        return []
    return [tok.strip() for tok in _SCOPE_SPLIT_RE.split(text) if tok.strip()]


def _vehicle_allows_task(
    v_cfg: dict[str, Any] | None,
    tier_key: str,
    region_title: str,
    dest_name: str,
) -> bool:
    """Return True if a vehicle's optional allowed_tiers / allowed_zones permit this task."""
    if not isinstance(v_cfg, dict):
        return True
    tier_tokens = _split_scope_tokens(v_cfg.get('allowed_tiers'))
    if tier_tokens:
        t_upper = str(tier_key or '').strip().upper()
        t_prefix = t_upper.split('_', 1)[0] if t_upper else ''
        tier_ok = False
        for tok in tier_tokens:
            norm = tok.upper().rstrip('类').strip()
            if not norm:
                continue
            if norm == t_upper or norm == t_prefix or t_upper.startswith(norm + '_'):
                tier_ok = True
                break
        if not tier_ok:
            return False
    zone_tokens = _split_scope_tokens(v_cfg.get('allowed_zones'))
    if zone_tokens:
        haystack = f'{region_title or ""} {dest_name or ""}'.lower()
        if not any(tok.lower() in haystack for tok in zone_tokens):
            return False
    return True


class DeliveryCompilerMixin:
    """Snapshot compilation and Route 2C regime validation methods mixed into DeliveryWorkspace."""

    def _candidate_regions(self, case: dict) -> dict[str, list[dict]]:
        by_row = {record['row']: record for record in case['day_records']}
        regions: dict[str, list[dict]] = {}
        for candidate in case['delivery_candidates']:
            record = by_row.get(candidate['process_row'])
            region = (record or {}).get('region_title')
            regions.setdefault(region or '', []).append(candidate)
        return regions

    def _hourly_events_for_day(self, case: dict, day_pre: dict[str, Any] | None, params: dict[str, Any]) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
        if not isinstance(day_pre, dict):
            return [], []
        skip_vendor = params.get('skip_vendor_only_events', True) is not False
        active: list[dict[str, Any]] = []
        skipped: list[dict[str, Any]] = []
        for ev in day_pre.get('hourly_material_events') or []:
            out_cnt = ev.get('outbound_bom_line_count')
            ven_cnt = ev.get('vendor_excluded_count', 0)
            if skip_vendor and out_cnt == 0 and ven_cnt > 0:
                skipped.append({
                    'event_id': ev.get('event_id'),
                    'process_row': ev.get('process_row'),
                    'process_name': ev.get('process_name'),
                    'cars': ev.get('cars') or [],
                    'vendor_excluded_count': ven_cnt,
                    'reason': 'BOM 明细全部标注为厂家自带/提供，按规则不由物料库发料',
                })
                continue
            active.append(ev)
        return active, skipped

    def _blocking_gaps(self, case: dict, params: Any, day_pre: dict[str, Any] | None = None) -> list[dict[str, Any]]:
        gaps: list[dict[str, Any]] = []
        if not isinstance(params, dict):
            params = {}
        use_hourly_events = bool(params.get('use_hourly_events') and isinstance(day_pre, dict))
        candidates = case['delivery_candidates']
        if use_hourly_events:
            active_hev, skipped_hev = self._hourly_events_for_day(case, day_pre, params)
            if not active_hev:
                msg = (
                    '当天所有物料工序均为厂家自带件（不由物料库发料），无可生成的仓库配送任务'
                    if skipped_hev else '所选单日没有小时级物料配送事件；请换选有排程发料工序的日块，或在双向核对弹窗补排'
                )
                gaps.append({'code': 'no_outbound_material_tasks', 'field': 'days', 'message': msg})
                return gaps
        elif not candidates:
            gaps.append({'code': 'no_delivery_candidate', 'field': 'days',
                         'message': '所选单日没有已映射的配送候选；请先在第 2 步勾选精确同名候选并应用'})
            return gaps

        raw_overlay = params.get('overlay') if isinstance(params.get('overlay'), dict) else None
        if raw_overlay is not None:
            if raw_overlay.get('scenario_kind') != 'synthetic':
                gaps.append({'code': 'scenario_kind_not_synthetic', 'field': 'overlay.scenario_kind',
                             'message': '测试参数必须显式声明 scenario_kind=synthetic'})
            return gaps

        def missing(code: str, field: str, message: str, rows: list[int] | None = None) -> None:
            item = {'code': code, 'field': field, 'message': message}
            if rows:
                item['process_rows'] = rows
            gaps.append(item)

        regime = str(params.get('parameter_regime') or params.get('scenario_kind') or '')
        if regime not in ('synthetic', 'field_trial', 'field_verified'):
            missing('scenario_kind_not_synthetic', 'scenario_kind',
                    '参数必须显式声明 scenario_kind 为 synthetic / field_trial / field_verified，不接受隐式或未分级场景')
        elif regime in ('field_trial', 'field_verified'):
            vlist = params.get('vehicles')
            if not isinstance(vlist, list) or not vlist:
                missing('field_vehicles_required', 'vehicles', '现场参数模式必须显式配置车队列表（vehicles）及每车额定载重与车速')
            else:
                mb_spd = (params.get('map_binding') or {}).get('speed_mps') if isinstance(params.get('map_binding'), dict) else None
                for idx, v in enumerate(vlist):
                    v_spd = v.get('speed_mps') if isinstance(v, dict) else None
                    eff_spd = v_spd if (_is_number(v_spd) and float(v_spd) > 0) else mb_spd
                    if not (_is_number(eff_spd) and float(eff_spd) > 0):
                        missing('field_vehicle_speed_required', f'vehicles[{idx}].speed_mps', f'现场参数模式下第 {idx + 1} 台车缺少有效行驶速度')
                        break
            mb_chk = params.get('map_binding')
            if not isinstance(mb_chk, dict) or not str(mb_chk.get('map_path') or '').strip():
                missing('field_map_required', 'map_binding.map_path', '现场参数模式必须绑定库内场地图纸')
            else:
                if mb_chk.get('routing_mode') not in ('planned_roads', 'strict_ground_aisle'):
                    missing('field_strict_aisle_required', 'map_binding.routing_mode',
                            '现场参数模式（field_trial / field_verified）必须启用按规划通道（planned_roads）或地面通道（strict_ground_aisle）')
                if not (_is_number(mb_chk.get('speed_mps')) and float(mb_chk['speed_mps']) > 0):
                    missing('field_map_speed_required', 'map_binding.speed_mps', '现场参数模式地图基准车速须为正数')
            orig_raw = params.get('origin_s')
            end_chk = params.get('end_s')
            if not _is_number(orig_raw) or float(orig_raw) < 0 or not _is_number(end_chk) or float(end_chk) <= float(orig_raw):
                missing('field_shift_window_required', 'origin_s / end_s', '现场参数模式必须显式填写有效的班次起止时窗（0 <= origin_s < end_s）')
            if regime == 'field_verified' and params.get('allow_tier_estimates') is True:
                missing('field_verified_forbids_estimates', 'allow_tier_estimates',
                        '全项已核实模式（field_verified）禁止勾选分级估算，所有工序须录入实测包重与装卸时长')
        if use_hourly_events:
            if not (params.get('pickup_id') and params.get('delivery_id')):
                missing('pickup_delivery_missing', 'pickup_id / delivery_id',
                        '缺少取货点/默认送货点：请在第 3 步选定或填写')
        else:
            binding_missing = [item['process_row'] for item in candidates
                               if not (params.get('pickup_id') and params.get('delivery_id'))
                               and not (item.get('pickup_id') and item.get('delivery_id'))]
            if binding_missing:
                missing('pickup_delivery_missing', 'pickup_id / delivery_id',
                        '缺少取货点/送货点：请在第 3 步填写，或先在映射中绑定 delivery_rules.locations',
                        binding_missing)
            mass_missing = [item['process_row'] for item in candidates
                            if not _is_number(params.get('cargo_mass_kg'))
                            and item.get('mass_kg') is None]
            if mass_missing:
                missing('load_mass_missing', 'cargo_mass_kg', '缺少载荷(kg)：BOM 无量值来源时必须显式填测试载荷', mass_missing)
        if not use_hourly_events:
            for field, label in (('load_s', '装货时长(s)'), ('unload_s', '卸货时长(s)')):
                if not _is_number(params.get(field)) or params.get(field) < 0:
                    missing('load_duration_missing' if field == 'load_s' else 'unload_duration_missing',
                            field, f'缺少{label}；映射未提供可用的装卸时长来源')
            release = params.get('release_s')
            due = params.get('due_s')
            if not _is_number(release) or not _is_number(due):
                missing('time_window_missing', 'release_s / due_s', '缺少时间窗：请填写释放时刻与截止时刻')
            elif due < release:
                missing('time_window_invalid', 'due_s', f'截止时刻 {due} 早于释放时刻 {release}')
        elif not params.get('use_hourly_windows', True):
            release = params.get('release_s')
            due = params.get('due_s')
            if not _is_number(release) or not _is_number(due):
                missing('time_window_missing', 'release_s / due_s', '缺少时间窗：请填写释放时刻与截止时刻')
            elif due < release:
                missing('time_window_invalid', 'due_s', f'截止时刻 {due} 早于释放时刻 {release}')

        vehicles_param = params.get('vehicles')
        if isinstance(vehicles_param, list) and len(vehicles_param) > 0:
            for idx, v in enumerate(vehicles_param):
                if not isinstance(v, dict) or not v.get('id') or not v.get('type_id'):
                    missing('vehicle_missing', f'vehicles[{idx}]', f'第 {idx + 1} 台车缺少编号与车型')
                    break
                if not _is_number(v.get('capacity_kg')) or float(v['capacity_kg']) <= 0:
                    missing('vehicle_capacity_missing', f'vehicles[{idx}].capacity_kg',
                            f'第 {idx + 1} 台车额定载荷必须是正数')
                    break
        else:
            vehicle = params.get('vehicle')
            if not isinstance(vehicle, dict) or not vehicle.get('id') or not vehicle.get('type_id'):
                missing('vehicle_missing', 'vehicle', '缺少车辆配置：需要车辆编号与车型')
            elif not _is_number(vehicle.get('capacity_kg')) or vehicle.get('capacity_kg') <= 0:
                missing('vehicle_capacity_missing', 'vehicle.capacity_kg', '车辆额定载荷必须是正数')

        tool = params.get('tool')
        if tool is not None:
            if not isinstance(tool, dict) or not tool.get('id') or not tool.get('type_id'):
                missing('tool_incomplete', 'tool', '工装配置需要编号与类型；不需要工装请留空')
            elif not _is_number(tool.get('net_capacity_kg')) or tool.get('net_capacity_kg') <= 0:
                missing('tool_capacity_missing', 'tool.net_capacity_kg', '工装净载重必须是正数')
        if params.get('region_targets') is not None and not isinstance(params.get('region_targets'), dict):
            missing('region_targets_invalid', 'region_targets', 'region_targets 必须是按区域名索引的对象')
        return gaps

    def _collect_location_bindings(
        self,
        params: dict[str, Any],
        case: dict[str, Any],
        day_pre: dict[str, Any] | None = None,
    ) -> tuple[list[dict[str, str]], dict[str, dict[str, str]], dict[str, str], dict[str, dict[str, str]], dict[str, str]]:
        """Resolve distinct pickup, delivery, depots, zones, and per-candidate delivery bindings."""
        mb = params.get('map_binding') if isinstance(params.get('map_binding'), dict) else {}
        pickup_id = str(params.get('pickup_id') or 'STORE').strip() or 'STORE'
        delivery_id = str(params.get('delivery_id') or 'STATION').strip() or 'STATION'
        pickup_name = str(mb.get('pickup_name') or params.get('pickup_name') or pickup_id).strip()
        delivery_name = str(mb.get('delivery_name') or params.get('delivery_name') or delivery_id).strip()
        depot_name = str(mb.get('depot_name') or params.get('depot_name') or '').strip()

        specs: list[dict[str, str]] = [{'loc_id': pickup_id, 'name': pickup_name}]
        used_ids = {pickup_id}
        name_to_id = {pickup_name: pickup_id}
        if delivery_id != pickup_id:
            specs.append({'loc_id': delivery_id, 'name': delivery_name})
            used_ids.add(delivery_id)
            name_to_id[delivery_name] = delivery_id
        if depot_name and depot_name != pickup_name and depot_name not in name_to_id:
            specs.append({'loc_id': 'DEPOT', 'name': depot_name})
            used_ids.add('DEPOT')
            name_to_id[depot_name] = 'DEPOT'

        dep_seq = 2
        for v in (params.get('vehicles') or []):
            if not isinstance(v, dict):
                continue
            v_dname = str(v.get('depot_name') or '').strip()
            if not v_dname or v_dname in name_to_id:
                continue
            req_did = str(v.get('depot_id') or '').strip()
            if req_did and req_did not in used_ids:
                did = req_did
            else:
                while f'DEPOT_{dep_seq}' in used_ids:
                    dep_seq += 1
                did = f'DEPOT_{dep_seq}'
                dep_seq += 1
            specs.append({'loc_id': did, 'name': v_dname})
            used_ids.add(did)
            name_to_id[v_dname] = did

        dest_seq = 2

        def _register_dest(dname: str, req_id: str = '') -> str:
            nonlocal dest_seq
            if dname in name_to_id:
                return name_to_id[dname]
            if req_id and req_id not in used_ids:
                did = req_id
            else:
                while f'DEST_{dest_seq}' in used_ids:
                    dest_seq += 1
                did = f'DEST_{dest_seq}'
                dest_seq += 1
            specs.append({'loc_id': did, 'name': dname})
            used_ids.add(did)
            name_to_id[dname] = did
            return did

        raw_zone = params.get('zone_deliveries')
        if not isinstance(raw_zone, dict):
            raw_zone = mb.get('zone_deliveries') if isinstance(mb.get('zone_deliveries'), dict) else {}
        zone_targets: dict[str, dict[str, str]] = {}
        for region_key, z_entry in raw_zone.items():
            if not isinstance(z_entry, dict):
                continue
            zname = str(z_entry.get('delivery_name') or '').strip()
            if not zname:
                continue
            zid = _register_dest(zname, str(z_entry.get('delivery_id') or '').strip())
            zone_targets[str(region_key)] = {'delivery_id': zid, 'delivery_name': zname}

        raw_cand = params.get('candidate_deliveries')
        if not isinstance(raw_cand, dict):
            raw_cand = mb.get('candidate_deliveries') if isinstance(mb.get('candidate_deliveries'), dict) else {}

        candidate_targets: dict[str, dict[str, str]] = {}
        for candidate in case.get('delivery_candidates') or []:
            entry = self._merged_cand_entry(raw_cand, str(candidate['candidate_id']), str(candidate.get('process_name') or ''))
            if not entry:
                continue
            dname = str(entry.get('delivery_name') or '').strip()
            if not dname:
                continue
            did = _register_dest(dname, str(entry.get('delivery_id') or '').strip())
            candidate_targets[candidate['candidate_id']] = {'delivery_id': did}

        if isinstance(day_pre, dict):
            for ev in day_pre.get('hourly_material_events') or []:
                entry = self._merged_cand_entry(raw_cand, str(ev.get('event_id') or ''), str(ev.get('process_name') or ''))
                if not entry:
                    continue
                dname = str(entry.get('delivery_name') or '').strip()
                if not dname:
                    continue
                did = _register_dest(dname, str(entry.get('delivery_id') or '').strip())
                candidate_targets[str(ev['event_id'])] = {'delivery_id': did}
                if ev.get('process_name'):
                    candidate_targets.setdefault(str(ev['process_name']), {'delivery_id': did})

        for key, entry in raw_cand.items():
            if not isinstance(entry, dict):
                continue
            dname = str(entry.get('delivery_name') or '').strip()
            if not dname:
                continue
            did = _register_dest(dname, str(entry.get('delivery_id') or '').strip())
            candidate_targets.setdefault(str(key), {'delivery_id': did})

        id_to_name = {spec['loc_id']: spec['name'] for spec in specs}
        return specs, candidate_targets, id_to_name, zone_targets, name_to_id

    def _normalize_vehicles_from_params(
        self,
        params: dict[str, Any],
        name_to_id: dict[str, str],
        id_to_name: dict[str, str],
        pickup_id: str,
        map_context: dict[str, Any] | None,
    ) -> list[dict[str, Any]]:
        default_init = 'DEPOT' if ('DEPOT' in id_to_name or (map_context and 'DEPOT' in (map_context.get('locations') or {}))) else pickup_id
        raw_list = params.get('vehicles')
        items = raw_list if (isinstance(raw_list, list) and len(raw_list) > 0) else [params.get('vehicle') or {}]
        out: list[dict[str, Any]] = []
        for item in items:
            if not isinstance(item, dict):
                continue
            dname = str(item.get('depot_name') or '').strip()
            init_loc = name_to_id.get(dname) if dname else None
            if not init_loc:
                req_did = str(item.get('depot_id') or '').strip()
                if req_did and (req_did in id_to_name or (map_context and req_did in (map_context.get('locations') or {}))):
                    init_loc = req_did
                else:
                    init_loc = default_init
            spd = item.get('speed_mps')
            out.append({
                'id': str(item.get('id')),
                'type_id': str(item.get('type_id')),
                'init_loc_id': init_loc,
                'capacity_kg': float(item.get('capacity_kg')),
                'speed_mps': float(spd) if _is_number(spd) and float(spd) > 0 else None,
            })
        return out

    def _overlay_from_params(
        self,
        params: dict[str, Any],
        case: dict,
        days: list[int] | None,
        map_context: dict[str, Any] | None = None,
        day_pre: dict[str, Any] | None = None,
    ) -> dict:
        regime = str(params.get('parameter_regime') or params.get('scenario_kind') or 'synthetic').strip()
        snapshot_scenario_kind = {
            'synthetic': 'synthetic',
            'field_trial': 'field_sample',
            'field_verified': 'real',
        }.get(regime, 'synthetic')

        raw = params.get('overlay') if isinstance(params.get('overlay'), dict) else None
        if raw is not None:
            overlay = deepcopy(raw)
            overlay['scenario_kind'] = snapshot_scenario_kind
            overlay.setdefault('overlay_version', VERSION)
            overlay.setdefault('units', {'distance': 'm', 'time': 's', 'mass': 'kg'})
            missing_regions = [region for region in self._candidate_regions(case)
                               if region not in (overlay.get('region_targets') or {})]
            if missing_regions:
                raise OverlayError('overlay.region_targets 未覆盖候选区域：'
                                   + ', '.join(repr(item) for item in missing_regions),
                                   code='OVERLAY_REGION_MISSING', details={'regions': missing_regions})
            return overlay

        origin_s = float(params.get('origin_s') or 0.0)
        end_s = params.get('end_s')
        end_s = float(end_s) if _is_number(end_s) else origin_s + 86400.0
        if end_s <= origin_s:
            raise OverlayError('end_s 必须大于 origin_s', code='OVERLAY_BAD_FIELD')
        pickup_id = str(params.get('pickup_id'))
        delivery_id = str(params.get('delivery_id'))
        if pickup_id == delivery_id:
            raise OverlayError('取货点与送货点不能相同', code='OVERLAY_BAD_FIELD')
        tool = params.get('tool') if isinstance(params.get('tool'), dict) else None
        distance_m = float(params.get('distance_m') or 0.0) or 1.0
        travel_s = float(params.get('travel_s') or 0.0) or float(max(distance_m, 1.0))

        location_specs, candidate_targets, id_to_name, zone_targets, name_to_id = self._collect_location_bindings(
            params, case, day_pre=day_pre,
        )
        vehicles_norm = self._normalize_vehicles_from_params(params, name_to_id, id_to_name, pickup_id, map_context)
        primary_vehicle_type = vehicles_norm[0]['type_id'] if vehicles_norm else None

        region_targets = params.get('region_targets') if isinstance(params.get('region_targets'), dict) else {}
        region_map = self._candidate_regions(case)
        use_hourly_events = bool(params.get('use_hourly_events') and isinstance(day_pre, dict))
        targets: dict[str, dict] = {}
        if not use_hourly_events:
            for region, candidates in region_map.items():
                explicit = region_targets.get(region) if isinstance(region_targets, dict) else None
                mapped_masses = {item['process_row']: item.get('mass_kg') for item in candidates}
                distinct = {value for value in mapped_masses.values() if _is_number(value)}
                fallback_mass = params.get('cargo_mass_kg')
                cargo_mass = distinct.pop() if len(distinct) == 1 else fallback_mass
                if not _is_number(cargo_mass):
                    raise OverlayError(
                        f'区域 {region!r} 的候选既有映射载荷又有多种取值，无法折算单一载荷；'
                        '请在映射中显式设定或只保留一个候选',
                        code='OVERLAY_MASS_AMBIGUOUS', details={'region': region})
                target = {
                    'pickup_id': pickup_id,
                    'delivery_id': delivery_id,
                    'cargo_mass_kg': float(cargo_mass),
                    'release_s': float(params.get('release_s')),
                    'due_s': float(params.get('due_s')),
                    'load_s': float(params.get('load_s')),
                    'unload_s': float(params.get('unload_s')),
                    'vehicle_type_id': primary_vehicle_type,
                    'priority_weight': 1.0,
                }
                if tool is not None:
                    target['required_tool_type'] = tool.get('type_id')
                if isinstance(explicit, dict):
                    target.update({key: value for key, value in explicit.items() if value is not None})
                targets[region] = target

        if regime == 'synthetic':
            if use_hourly_events:
                if params.get('use_hourly_windows', True):
                    for ev in (day_pre.get('hourly_material_events') or []):
                        w = ev.get('time_window') or {}
                        c_due = float(w.get('delivery_due_s') or 34200.0)
                        if c_due + 3600.0 > end_s:
                            end_s = c_due + 3600.0
                elif _is_number(params.get('due_s')) and float(params['due_s']) + 3600.0 > end_s:
                    end_s = float(params['due_s']) + 3600.0
            elif params.get('use_hourly_windows') is True:
                for candidate in case.get('delivery_candidates') or []:
                    hw = candidate.get('hour_windows') or []
                    if not hw:
                        continue
                    c_rel = min(float(w['delivery_release_s']) for w in hw)
                    c_due = max(float(w['delivery_due_s']) for w in hw)
                    if c_due < c_rel:
                        c_due = c_rel
                    entry = candidate_targets.setdefault(candidate['candidate_id'], {})
                    entry['release_s'] = c_rel
                    entry['due_s'] = c_due
                    if c_due + 3600.0 > end_s:
                        end_s = c_due + 3600.0
        elif not use_hourly_events and params.get('use_hourly_windows') is True:
            for candidate in case.get('delivery_candidates') or []:
                hw = candidate.get('hour_windows') or []
                if not hw:
                    continue
                c_rel = min(float(w['delivery_release_s']) for w in hw)
                c_due = max(float(w['delivery_due_s']) for w in hw)
                if c_due < c_rel:
                    c_due = c_rel
                entry = candidate_targets.setdefault(candidate['candidate_id'], {})
                entry['release_s'] = c_rel
                entry['due_s'] = c_due

        location_ids = [spec['loc_id'] for spec in location_specs]
        for target in targets.values():
            for key in ('pickup_id', 'delivery_id'):
                if target[key] not in location_ids:
                    location_ids.append(target[key])
        if map_context:
            for mid in (map_context.get('locations') or {}):
                if mid not in location_ids:
                    location_ids.append(mid)
        locations = []
        for location_id in location_ids:
            if map_context and location_id in (map_context.get('locations') or {}):
                name = map_context['locations'][location_id].get('name')
            elif location_id in id_to_name:
                name = id_to_name[location_id]
            else:
                name = (params.get('pickup_name') if location_id == pickup_id
                        else params.get('delivery_name') if location_id == delivery_id else None)
            locations.append({'id': location_id, 'name': str(name or location_id),
                              'open_windows': [[origin_s, end_s]], 'access_status': 'confirmed'})

        travel_matrix = []
        map_paths = (map_context or {}).get('paths') or {}
        for source in location_ids:
            for destination in location_ids:
                if source == destination:
                    continue
                edge = map_paths.get(f'{source}->{destination}')
                d_val = edge['distance_m'] if edge else distance_m
                t_val = edge['travel_s'] if edge else travel_s
                if edge and d_val <= 0:
                    d_val = 1.0
                if edge and t_val <= 0:
                    t_val = 1.0
                travel_matrix.append({'from_loc_id': source, 'to_loc_id': destination,
                                      'distance_m': d_val, 'travel_s': t_val})
        if not travel_matrix:
            travel_matrix = [{'from_loc_id': pickup_id, 'to_loc_id': delivery_id,
                              'distance_m': distance_m, 'travel_s': travel_s}]

        lunch_forbidden = bool(params.get('lunch_break_forbidden', False))
        if lunch_forbidden and origin_s < 14400.0 and end_s > 19800.0:
            shift_windows = [[origin_s, 14400.0], [19800.0, max(end_s, 34200.0)]]
        else:
            shift_windows = [[origin_s, end_s]]

        vehicle_entries = [
            {
                'id': v['id'],
                'type_id': v['type_id'],
                'init_loc_id': v['init_loc_id'],
                'init_avail_s': origin_s,
                'shift_windows': deepcopy(shift_windows),
                'capacity_kg': v['capacity_kg'],
                'includes_tool_tare': False,
                'terminal_policy': 'return_loc',
                'return_loc_id': pickup_id,
            }
            for v in vehicles_norm
        ]

        tools: list[dict] = []
        if tool is not None:
            tools.append({
                'id': str(tool.get('id')), 'type_id': str(tool.get('type_id')),
                'init_loc_id': pickup_id, 'init_avail_s': origin_s,
                'net_capacity_kg': float(tool.get('net_capacity_kg')),
                'tare_kg': float(tool.get('tare_kg') or 0.0),
                'compatible_vehicle_ids': [v['id'] for v in vehicle_entries],
                'terminal_policy': 'return_loc',
                'return_loc_id': pickup_id,
            })

        routing_entries: list[dict[str, Any]] | None = None
        if len(vehicle_entries) > 1 or any(v['speed_mps'] is not None for v in vehicles_norm):
            routing_entries = []
            load_states = ('loaded', 'empty', 'empty_with_tool') if tools else ('loaded', 'empty')
            for v_norm in vehicles_norm:
                vid = v_norm['id']
                vspd = v_norm['speed_mps']
                for edge_m in travel_matrix:
                    src = edge_m['from_loc_id']
                    dst = edge_m['to_loc_id']
                    d_val = float(edge_m['distance_m'])
                    t_val = (round(d_val / vspd, 2) if vspd else float(edge_m['travel_s']))
                    if t_val <= 0:
                        t_val = 0.1 if d_val > 0 else 0.0
                    for st in load_states:
                        routing_entries.append({
                            'path_id': f'P_{vid}_{src}_{dst}_{st}',
                            'vehicle_id': vid,
                            'from_loc_id': src,
                            'to_loc_id': dst,
                            'load_state': st,
                            'distance_m': d_val,
                            'travel_s': t_val,
                            'status': 'confirmed',
                        })

        days_list = days or []
        date_iso = '1970-01-01'
        for block in case['day_blocks']:
            if block.get('date_iso') and (not days_list or block['index'] in set(days_list)):
                date_iso = block['date_iso']
                break
        overlay_out = {
            'overlay_version': VERSION,
            'scenario_kind': snapshot_scenario_kind,
            'units': {'distance': 'm', 'time': 's', 'mass': 'kg'},
            'origin': {'date': date_iso, 'origin_s': origin_s, 'end_s': end_s},
            'time_basis': '工作台合成的相对秒；不是现场钟点',
            'locations': locations,
            'vehicles': vehicle_entries,
            'carrier_tools': tools,
            'travel_matrix': travel_matrix,
            'region_targets': targets,
            'candidate_targets': candidate_targets,
            'zone_deliveries': zone_targets,
            'objectives': [
                {'metric': 'makespan_unload_end', 'sense': 'min'},
                {'metric': 'total_distance_m', 'sense': 'min'},
            ],
            'notes': list(params.get('notes') or []) + [
                'delivery workbench synthetic overlay: 取送点/载荷/时间窗/车辆均为测试参数，非现场实测。',
            ],
        }
        if routing_entries is not None:
            overlay_out['routing'] = routing_entries
        return overlay_out

    def _resolve_dest_for_event(
        self,
        ev: dict[str, Any],
        params: dict[str, Any],
        zone_rules: dict[str, Any],
        loc_by_id: dict[str, dict[str, Any]],
        loc_id_by_name: dict[str, str],
        default_delivery_id: str,
    ) -> tuple[str, str]:
        """Resolve destination (delivery_id, delivery_name) by explicit override -> region rule -> default."""
        cand_map = params.get('candidate_deliveries')
        if isinstance(cand_map, dict):
            entry = self._merged_cand_entry(cand_map, str(ev.get('event_id') or ''), str(ev.get('process_name') or ''))
            if entry:
                dname = str(entry.get('delivery_name') or '').strip()
                did = str(entry.get('delivery_id') or '').strip()
                if dname and dname in loc_id_by_name:
                    lid = loc_id_by_name[dname]
                    return lid, str(loc_by_id[lid]['name'])
                if did and did in loc_by_id:
                    return did, str(loc_by_id[did]['name'])

        region = str(ev.get('region_title') or '').strip()
        zone_map = params.get('zone_deliveries')
        if isinstance(zone_map, dict) and region:
            zentry = zone_map.get(region)
            if isinstance(zentry, dict):
                zname = str(zentry.get('delivery_name') or '').strip()
                if zname and zname in loc_id_by_name:
                    lid = loc_id_by_name[zname]
                    return lid, str(loc_by_id[lid]['name'])

        if region:
            for zdef in (zone_rules.get('zones') or []):
                kws = zdef.get('keywords') or []
                if any(kw in region for kw in kws):
                    for pname in zdef.get('preferred_names') or []:
                        if pname in loc_id_by_name:
                            lid = loc_id_by_name[pname]
                            return lid, str(loc_by_id[lid]['name'])
                    zid = str(zdef.get('loc_id') or '')
                    if zid in loc_by_id:
                        return zid, str(loc_by_id[zid]['name'])

        dname = str(loc_by_id.get(default_delivery_id, {}).get('name') or default_delivery_id)
        return default_delivery_id, dname

    def _build_hourly_raw_snapshot(
        self,
        params: dict[str, Any],
        overlay: dict[str, Any],
        mapping: Any,
        compiled: dict[str, Any],
        case: dict[str, Any],
        days: list[int] | None,
        day_pre: dict[str, Any],
    ) -> tuple[dict[str, Any], dict[str, Any]]:
        """Compile a 1:1 hourly-event ProblemSnapshot with per-order A/B/C tier & zone routing."""
        rules = load_template_rules()
        zone_rules = rules.get('zone_dropoff_rules') or {}
        origin_s = float((overlay.get('origin') or {}).get('origin_s', 0.0))
        end_s = float((overlay.get('origin') or {}).get('end_s', 37800.0))
        pickup_id = str(params.get('pickup_id') or 'STORE')
        default_delivery_id = str(params.get('delivery_id') or 'STATION')
        tier_overrides = params.get('tier_overrides') if isinstance(params.get('tier_overrides'), dict) else {}
        cand_map = params.get('candidate_deliveries') if isinstance(params.get('candidate_deliveries'), dict) else {}

        locations = overlay['locations']
        loc_by_id = {loc['id']: loc for loc in locations}
        loc_id_by_name = {loc['name']: loc['id'] for loc in locations}
        vehicles = overlay['vehicles']
        tools = overlay.get('carrier_tools') or []
        available_tool_types = {t['type_id'] for t in tools}

        if 'routing' in overlay and isinstance(overlay['routing'], list):
            routing = overlay['routing']
        else:
            routing = []
            load_states = ('loaded', 'empty', 'empty_with_tool') if tools else ('loaded', 'empty')
            for v in vehicles:
                vid = v['id']
                for edge in overlay.get('travel_matrix') or []:
                    for st in load_states:
                        routing.append({
                            'path_id': f"P_{vid}_{edge['from_loc_id']}_{edge['to_loc_id']}_{st}",
                            'vehicle_id': vid,
                            'from_loc_id': edge['from_loc_id'],
                            'to_loc_id': edge['to_loc_id'],
                            'load_state': st,
                            'distance_m': float(edge['distance_m']),
                            'travel_s': float(edge['travel_s']),
                            'status': 'confirmed',
                        })

        regime = str(params.get('parameter_regime') or params.get('scenario_kind') or 'synthetic').strip()
        if regime not in ('synthetic', 'field_trial', 'field_verified'):
            regime = 'synthetic'
        snapshot_scenario_kind = {
            'synthetic': 'synthetic',
            'field_trial': 'field_sample',
            'field_verified': 'real',
        }[regime]
        allow_estimates = bool(params.get('allow_tier_estimates'))
        estimated_fields: list[dict[str, Any]] = []

        active_events, skipped_events = self._hourly_events_for_day(case, day_pre, params)
        v_scope_by_id = {
            str(item.get('id')): item
            for item in (params.get('vehicles') or [])
            if isinstance(item, dict) and item.get('id')
        }
        use_hourly_win = params.get('use_hourly_windows', True) is not False
        tasks: list[dict[str, Any]] = []
        task_sidecar: list[dict[str, Any]] = []
        seen_tids: set[str] = set()

        for ev in active_events:
            d_idx = ev['day_index']
            row = ev['process_row']
            sh, eh = ev['start_hour'], ev['end_hour']
            base_tid = f"D{d_idx}-R{row}-H{sh}_{eh}"
            tid = base_tid
            seq = 2
            while tid in seen_tids:
                tid = f'{base_tid}-{seq}'
                seq += 1
            seen_tids.add(tid)

            dest_id, dest_name = self._resolve_dest_for_event(
                ev, params, zone_rules, loc_by_id, loc_id_by_name, default_delivery_id,
            )
            tkey = ev.get('tier_key') or 'B_medium_component'
            t_tpl = ev.get('transport_template') or {}
            t_ovr = tier_overrides.get(tkey) if isinstance(tier_overrides.get(tkey), dict) else {}
            c_ovr = self._merged_cand_entry(cand_map, str(ev.get('event_id') or ''), str(ev.get('process_name') or ''))
            pname = str(ev.get('process_name') or tid)

            def _resolve_task_metric(field_key: str, field_label: str, synthetic_fallback: float, positive_only: bool) -> tuple[float, str]:
                def _ok(val: Any) -> bool:
                    return _is_number(val) and (float(val) > 0 if positive_only else float(val) >= 0)

                if _ok(c_ovr.get(field_key)):
                    return float(c_ovr[field_key]), 'process_verified'
                if regime == 'field_verified':
                    raise DeliveryApiError(
                        'FIELD_VERIFIED_MISSING_MEASUREMENT',
                        f"全项已核实模式（field_verified）缺少工序「{pname}」的实测{field_label}（{field_key}）；请逐工序补齐实测值或改用现场试算模式（field_trial）",
                    )
                if regime == 'field_trial':
                    if not allow_estimates:
                        raise DeliveryApiError(
                            'FIELD_ESTIMATES_UNCONFIRMED',
                            f"现场试算模式（field_trial）下工序「{pname}」未录入实测{field_label}；请填写实测值，或显式勾选「允许引用分级估算」",
                        )
                    if _ok(t_ovr.get(field_key)):
                        val = float(t_ovr[field_key])
                        src = f'tier_override:{tkey}'
                    elif _ok(t_tpl.get(field_key)):
                        val = float(t_tpl[field_key])
                        src = f'tier_template:{tkey}'
                    elif _ok(params.get(field_key)):
                        val = float(params[field_key])
                        src = 'global_param_estimate'
                    else:
                        raise DeliveryApiError(
                            'FIELD_PARAM_MISSING',
                            f"现场试算模式（field_trial）下工序「{pname}」缺少{field_label}且无可用分级估算值（严禁静默回退假默认值）",
                        )
                    estimated_fields.append({
                        'task_id': tid,
                        'event_id': ev.get('event_id'),
                        'process_name': pname,
                        'tier_key': tkey,
                        'field': field_key,
                        'field_label': field_label,
                        'value': val,
                        'source': src,
                    })
                    return val, src
                # synthetic mode
                if _ok(t_ovr.get(field_key)):
                    return float(t_ovr[field_key]), f'tier_override:{tkey}'
                if _ok(t_tpl.get(field_key)):
                    return float(t_tpl[field_key]), f'tier_template:{tkey}'
                if _ok(params.get(field_key)):
                    return float(params[field_key]), 'global_param'
                return synthetic_fallback, 'synthetic_default'

            cargo_mass, mass_src = _resolve_task_metric('cargo_mass_kg', '单包重量(kg)', 120.0, True)
            load_s, load_src = _resolve_task_metric('load_s', '装车时长(s)', 180.0, False)
            unload_s, unload_src = _resolve_task_metric('unload_s', '卸货时长(s)', 180.0, False)

            win = ev.get('time_window') or {}
            if use_hourly_win:
                release_s = max(origin_s, float(win.get('delivery_release_s', origin_s)))
                due_s = max(release_s, float(win.get('delivery_due_s', 34200.0)))
            else:
                release_s = max(origin_s, float(params.get('release_s') or 0.0))
                due_s = max(release_s, float(params.get('due_s') or 34200.0))

            region_str = str(ev.get('region_title') or '')
            cap_vehs = [v['id'] for v in vehicles if v['capacity_kg'] + 1e-9 >= cargo_mass]
            if not cap_vehs:
                raise OverlayError(
                    f"任务「{ev['process_name']}」单包载荷 {cargo_mass} kg 超过所有已配置车辆额定载重",
                    code='NO_COMPATIBLE_VEHICLE',
                )
            compat_vehs = [
                vid for vid in cap_vehs
                if _vehicle_allows_task(v_scope_by_id.get(vid), tkey, region_str, dest_name)
            ]
            if not compat_vehs:
                raise OverlayError(
                    f"任务「{ev['process_name']}」（分级 {tkey}、区域 {region_str or dest_name}）"
                    '被车队「限定分级/限定区域」规则全部排除，无可用派车；请放宽至少一台载重达标车辆的任务范围',
                    code='NO_COMPATIBLE_VEHICLE',
                )

            req_tool_type = t_ovr.get('required_tool_type') or t_tpl.get('carrier_tool_type')
            if req_tool_type not in available_tool_types:
                req_tool_type = None

            tasks.append({
                'id': tid,
                'demand_id': ev['event_id'],
                'mandatory': True,
                'priority_weight': 1.0,
                'orig_id': pickup_id,
                'dest_id': dest_id,
                'cargo_mass_kg': cargo_mass,
                'required_tool_type': req_tool_type,
                'compatible_vehicle_ids': compat_vehs,
                'load_s': load_s,
                'unload_s': unload_s,
                'release_s': release_s,
                'due_s': due_s,
                'due_event': 'unload_end',
                'predecessors': [],
            })
            cars = ev.get('cars') or []
            car_label = ('6-' + '/'.join(str(c) for c in cars)) if cars else '全列'
            task_sidecar.append({
                'task_id': tid,
                'event_id': ev['event_id'],
                'case_id': case['case_id'],
                'plan_sheet': ev['plan_sheet'],
                'process_row': row,
                'process_name': ev['process_name'],
                'cars': cars,
                'car_label': car_label,
                'hour_label': f'H{sh}–H{eh}',
                'shift_period': ev.get('shift_period'),
                'region': ev.get('region_title'),
                'delivery_id': dest_id,
                'delivery_name': dest_name,
                'tier_key': tkey,
                'tier_label': t_tpl.get('label') or tkey,
                'cargo_mass_kg': cargo_mass,
                'load_s': load_s,
                'unload_s': unload_s,
                'metric_sources': {'cargo_mass_kg': mass_src, 'load_s': load_src, 'unload_s': unload_src},
                'release_s': release_s,
                'due_s': due_s,
                'outbound_bom_line_count': ev.get('outbound_bom_line_count'),
                'vendor_excluded_count': ev.get('vendor_excluded_count', 0),
                'delete_included_count': ev.get('delete_included_count', 0),
                'outbound_bom_preview': deepcopy(ev.get('outbound_bom_preview') or []),
                'merged_bom_packages': deepcopy(ev.get('merged_bom_packages') or []),
                'remark_highlights': deepcopy(ev.get('remark_highlights') or []),
                'mandatory': True,
            })

        day_tag = f"-d{'-'.join(str(d) for d in days)}" if days else ''
        raw = {
            'problem_id': f"delivery-{case['case_id']}{day_tag}-hourly",
            'mode': 'plant_transport',
            'scenario_kind': snapshot_scenario_kind,
            'features': {'consolidation': True},
            'units': overlay.get('units') or {'distance': 'm', 'time': 's', 'mass': 'kg'},
            'horizon': {'origin_s': origin_s, 'end_s': end_s},
            'layout_ref': {
                'layout_id': f"delivery-{case['case_id']}",
                'revision': 1,
                'content_hash': compiled['compiler']['mapping_sha256'],
                'mapping_version': mapping.raw.get('mapping_version'),
            },
            'locations': locations,
            'vehicles': vehicles,
            'carrier_tools': tools,
            'tasks': tasks,
            'routing': routing,
            'objectives': overlay.get('objectives') or [
                {'metric': 'makespan_unload_end', 'sense': 'min'},
                {'metric': 'total_distance_m', 'sense': 'min'},
            ],
        }
        sidecar = {
            'provenance_mode': 'hourly_material_events_1to1',
            'parameter_regime': regime,
            'has_estimates': bool(estimated_fields),
            'estimated_fields': estimated_fields,
            'case_id': case['case_id'],
            'plan_sheet': case['plan_sheet'],
            'days': days,
            'tasks': task_sidecar,
            'skipped_vendor_events': skipped_events,
            'notes': ['任务与当天小时级物料关联事件 1:1 对齐；厂家自带不出库件已按确认规则过滤并在此留痕。'],
        }
        return raw, sidecar


    def _compile_snapshot(self,data):
        days = self._normalize_days(data.get('days'))
        mapping = self._resolve_mapping(data.get('mapping_override'))
        try:
            compiled = compile_inputs(self.plan, self.bom, mapping, days=days)
        except (ValueError, KeyError) as exc:
            raise DeliveryApiError('COMPILE_FAILED', f'编译失败：{exc}') from exc
        case = self._case(compiled, data.get('case_id'))
        day_pre = self._preprocess_for_day(case['plan_sheet'], case)
        params = data.get('overlay_params')
        return self._build_prepared_snapshot(mapping, compiled, case, days, day_pre, params)

    def _build_prepared_snapshot(self, mapping, compiled, case, days, day_pre, params):
        """Shared snapshot gate for imported days and manually composed daily plans."""
        map_context: dict[str, Any] | None = None
        if isinstance(params, dict) and isinstance(params.get('map_binding'), dict):
            mb = params['map_binding']
            params = deepcopy(params)
            try:
                pickup_id = str(params.get('pickup_id') or 'STORE').strip() or 'STORE'
                delivery_id = str(params.get('delivery_id') or 'STATION').strip() or 'STATION'
                pickup_name = str(mb.get('pickup_name') or params.get('pickup_name') or '')
                delivery_name = str(mb.get('delivery_name') or params.get('delivery_name') or '')
                depot_name = str(mb.get('depot_name') or params.get('depot_name') or '').strip()
                speed_raw = mb.get('speed_mps', 1.5)
                speed_mps = float(1.5 if speed_raw in (None, '') else speed_raw)
                location_specs, _, _, _, _ = self._collect_location_bindings(params, case, day_pre=day_pre)
                map_context = cached_map_call(self.local_store, build_map_context,
                    mb.get('map_path', ''),
                    self.root,
                    location_specs=location_specs,
                    routing_mode=str(mb.get('routing_mode') or DEFAULT_ROUTING_MODE),
                    speed_mps=speed_mps,
                )
            except MapOverlayError as exc:
                raise DeliveryApiError(exc.code, exc.message, status=exc.status, details=exc.details) from exc
            except (TypeError, ValueError) as exc:
                raise DeliveryApiError('INVALID_MAP_BINDING', f'地图绑定参数无效：{exc}') from exc
            edge = map_context['paths'].get(f'{pickup_id}->{delivery_id}')
            if edge:
                params['distance_m'] = edge['distance_m']
                params['travel_s'] = edge['travel_s']
            params['pickup_name'] = pickup_name
            params['delivery_name'] = delivery_name
            if depot_name:
                params['depot_name'] = depot_name

        blocking = self._blocking_gaps(case, params, day_pre=day_pre)
        if blocking:
            return {
                'ready': False,
                'blocked': True,
                'case_id': case['case_id'],
                'plan_sheet': case['plan_sheet'],
                'days': days,
                'candidate_count': len(case['delivery_candidates']),
                'blocking_gaps': blocking,
                'reason': '参数未齐备，未生成快照：' + '；'.join(item['message'] for item in blocking),
                'blocking_codes': sorted({item['code'] for item in blocking}),
            }
        try:
            overlay = self._overlay_from_params(
                params if isinstance(params, dict) else {},
                case,
                days,
                map_context=map_context,
                day_pre=day_pre,
            )
            use_hourly_events = bool(
                isinstance(params, dict)
                and params.get('use_hourly_events')
                and isinstance(day_pre, dict)
            )
            if use_hourly_events:
                raw, sidecar = self._build_hourly_raw_snapshot(
                    params, overlay, mapping, compiled, case, days, day_pre,
                )
            else:
                raw, sidecar = build_raw_snapshot(overlay, mapping, compiled, [case['case_id']])
                eff_reg = str((params or {}).get('parameter_regime') or (params or {}).get('scenario_kind') or 'synthetic').strip()
                if eff_reg not in ('synthetic', 'field_trial', 'field_verified'):
                    eff_reg = 'synthetic'
                raw['scenario_kind'] = {'synthetic': 'synthetic', 'field_trial': 'field_sample', 'field_verified': 'real'}[eff_reg]
                if isinstance(sidecar, dict):
                    sidecar.setdefault('parameter_regime', eff_reg)
                    sidecar.setdefault('has_estimates', False)
                    sidecar.setdefault('estimated_fields', [])
            snapshot = compile_plant_problem(raw)
        except OverlayError as exc:
            raise DeliveryApiError(exc.code, f'合成参数不合法：{exc}', details=exc.details) from exc
        except PlantProblemError as exc:
            raise DeliveryApiError(exc.code, f'快照编译失败：{exc}', details=exc.details) from exc
        snapshot_id = uuid4().hex
        provenance = {
            'source_mode': self.mode,
            'sources': deepcopy(self.sources),
            'mapping_version': mapping.raw.get('mapping_version'),
            'mapping_sha256': compiled['compiler']['mapping_sha256'],
            'case_id': case['case_id'],
            'plan_sheet': case['plan_sheet'],
            'days': days,
            'candidate_count': len(raw['tasks']) if use_hourly_events else len(case['delivery_candidates']),
            'scenario_kind': snapshot['scenario_kind'],
            'parameter_regime': sidecar.get('parameter_regime', 'synthetic') if isinstance(sidecar, dict) else 'synthetic',
            'has_estimates': bool(sidecar.get('has_estimates')) if isinstance(sidecar, dict) else False,
            'estimated_fields': deepcopy(sidecar.get('estimated_fields') or []) if isinstance(sidecar, dict) else [],
            'overlay_params': deepcopy(params),
            'overlay': deepcopy(overlay),
            'sidecar': sidecar,
            'map_binding': deepcopy(params.get('map_binding')) if isinstance(params, dict) else None,
            'built_at': self._facade_attr('_now', _now)(),
            'notes': [
                '快照已保存到本机数据目录；原始 Excel 与基准 mapping.json 未改动。',
                '任务 mandatory 恒为 True，避免试点任务被静默丢单。',
            ],
        }
        record = {
            'snapshot_id': snapshot_id,
            'problem_id': snapshot['problem_id'],
            'input_hash': snapshot['input_hash'],
            'scenario_kind': snapshot['scenario_kind'],
            'snapshot': snapshot,
            'map_context': map_context,
            'provenance': provenance,
        }
        self.local_store
        self.snapshots[snapshot_id] = record
        # DurableMapping bounds the hot set and reloads historical snapshots on demand.
        return {'ready': True, 'blocked': False, **deepcopy(record)}
