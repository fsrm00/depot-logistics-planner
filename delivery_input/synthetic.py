"""Synthetic overlay -> plant_transport raw specification -> frozen ProblemSnapshot.

The overlay is the *only* place where test locations, travel times, vehicle fleet
and carrier tools come from.  Everything it supplies is tagged
``synthetic_test_config`` in ``field_provenance``; the resulting snapshot keeps
``scenario_kind = 'synthetic'``.

``plant_problem.compile_plant_problem`` drops keys it does not know, so the
provenance is carried in ``layout_ref`` (preserved verbatim) *and* mirrored in a
sidecar file written next to the snapshot.
"""
from __future__ import annotations

import json
from pathlib import Path

from .mapping import Mapping

OVERLAY_VERSION = '1.0.0'
ALLOWED_TOP_LEVEL = {
    'overlay_version',
    'problem_id',
    'scenario_kind',
    'units',
    'origin',
    'time_basis',
    'locations',
    'vehicles',
    'carrier_tools',
    'travel_matrix',
    'routing',
    'vehicle_compatibility',
    'region_targets',
    'candidate_targets',
    'objectives',
    'active_rules',
    'layout',
    'notes',
}


class OverlayError(ValueError):
    def __init__(self, message: str, *, code: str = 'OVERLAY_INVALID', details: dict | None = None):
        super().__init__(message)
        self.code = code
        self.details = details or {}


def _require(payload: dict, key: str, kind: type, where: str):
    if key not in payload:
        raise OverlayError(f'{where}.{key} is required', code='OVERLAY_MISSING_FIELD')
    value = payload[key]
    if not isinstance(value, kind):
        raise OverlayError(f'{where}.{key} must be {kind.__name__}', code='OVERLAY_BAD_FIELD')
    return value


def load_overlay(path: str | Path) -> dict:
    path = Path(path)
    try:
        payload = json.loads(path.read_text(encoding='utf-8-sig'))
    except json.JSONDecodeError as exc:
        raise OverlayError(f'{path} is not valid JSON: {exc}', code='OVERLAY_NOT_JSON') from exc
    if not isinstance(payload, dict):
        raise OverlayError('overlay must be a JSON object', code='OVERLAY_INVALID')
    if payload.get('scenario_kind', 'synthetic') != 'synthetic':
        raise OverlayError('test overlay scenario_kind must be synthetic', code='OVERLAY_SCENARIO_INVALID')
    unknown = sorted(set(payload) - ALLOWED_TOP_LEVEL)
    if unknown:
        raise OverlayError(f'overlay has unknown keys: {unknown}', code='OVERLAY_UNKNOWN_KEY')
    return payload


def _locations(overlay: dict, candidates: list[dict]) -> tuple[list[dict], list[dict], dict[str, dict]]:
    locations = _require(overlay, 'locations', list, 'overlay')
    if not locations:
        raise OverlayError('overlay.locations must not be empty', code='OVERLAY_MISSING_FIELD')
    problems: list[dict] = []
    ids = set()
    for position, loc in enumerate(locations):
        if not isinstance(loc, dict) or not loc.get('id'):
            raise OverlayError(f'overlay.locations[{position}] needs an id', code='OVERLAY_BAD_FIELD')
        if loc['id'] in ids:
            raise OverlayError(f"duplicate overlay location id {loc['id']!r}", code='OVERLAY_BAD_FIELD')
        ids.add(loc['id'])
    used = {item['pickup_id'] for item in candidates if item.get('pickup_id')}
    used |= {item['delivery_id'] for item in candidates if item.get('delivery_id')}
    missing = sorted(used - ids)
    for location_id in missing:
        problems.append({'code': 'overlay_location_missing',
                         'message': f'candidate references {location_id!r} but the overlay does not define it',
                         'refs': [location_id]})
    return (locations, problems, {loc['id']: loc for loc in locations})


def _routing(overlay: dict, locations: list[dict], vehicles: list[dict]) -> tuple[list[dict], list[dict]]:
    declared = overlay.get('routing')
    if declared is not None:
        if not isinstance(declared, list) or not declared:
            raise OverlayError('overlay.routing must be a non-empty list when provided', code='OVERLAY_BAD_FIELD')
        return (declared, [])
    travel = _require(overlay, 'travel_matrix', list, 'overlay')
    problems: list[dict] = []
    routing: list[dict] = []
    declared_pairs = set()
    for position, entry in enumerate(travel):
        label = f'overlay.travel_matrix[{position}]'
        if not isinstance(entry, dict):
            raise OverlayError(f'{label} must be an object', code='OVERLAY_BAD_FIELD')
        for key in ('from_loc_id', 'to_loc_id', 'distance_m', 'travel_s'):
            if key not in entry:
                raise OverlayError(f'{label}.{key} is required', code='OVERLAY_MISSING_FIELD')
        pair = (entry['from_loc_id'], entry['to_loc_id'])
        if pair in declared_pairs:
            raise OverlayError(f'{label} duplicates pair {pair}', code='OVERLAY_DUPLICATE_PAIR')
        declared_pairs.add(pair)
        state = entry.get('load_state', 'loaded')
        for vehicle in vehicles:
            vid = vehicle['id']
            routing.append({
                'path_id': f"P_{vid}_{entry['from_loc_id']}_{entry['to_loc_id']}_{state}",
                'vehicle_id': vid,
                'from_loc_id': entry['from_loc_id'],
                'to_loc_id': entry['to_loc_id'],
                'load_state': state,
                'distance_m': float(entry['distance_m']),
                'travel_s': float(entry['travel_s']),
                'status': entry.get('status', 'confirmed'),
            })
            if state == 'loaded':
                routing.append({
                    'path_id': f"P_{vid}_{entry['to_loc_id']}_{entry['from_loc_id']}_empty",
                    'vehicle_id': vid,
                    'from_loc_id': entry['to_loc_id'],
                    'to_loc_id': entry['from_loc_id'],
                    'load_state': 'empty',
                    'distance_m': float(entry['distance_m']),
                    'travel_s': float(entry['travel_s']),
                    'status': entry.get('status', 'confirmed'),
                })
    return (routing, problems)


def _compatible_matrix(overlay: dict, vehicles: list[dict]) -> list[dict]:
    problems: list[dict] = []
    matrix = overlay.get('vehicle_compatibility')
    ids = {vehicle['id'] for vehicle in vehicles}
    if matrix is None:
        return problems
    if not isinstance(matrix, dict):
        raise OverlayError('overlay.vehicle_compatibility must be an object', code='OVERLAY_BAD_FIELD')
    for position, entry in enumerate(matrix.values()):
        for key in ('vehicle_id', 'location_ids'):
            if key not in entry:
                raise OverlayError(f'overlay.vehicle_compatibility[{position}].{key} is required',
                                   code='OVERLAY_MISSING_FIELD')
        if entry['vehicle_id'] not in ids:
            problems.append({'code': 'overlay_vehicle_unknown', 'message': f"compatibility names {entry['vehicle_id']!r}"})
    return problems


def build_overlay_cases(overlay: dict, mapping: Mapping, compiled: dict) -> dict:
    """Attach synthetic pickup/delivery/mass/vehicle data to every candidate.

    A candidate that lacks a business location is *not* fabricated: the overlay
    only supplies test locations for the region keys it declares.
    """
    candidates = [item for case in compiled['cases'] for item in case['delivery_candidates']]
    locations, location_problems, location_index = _locations(overlay, candidates)
    vehicles = _require(overlay, 'vehicles', list, 'overlay')
    if not vehicles:
        raise OverlayError('overlay.vehicles must not be empty', code='OVERLAY_MISSING_FIELD')
    vehicle_ids = {vehicle.get('id') for vehicle in vehicles}
    if None in vehicle_ids or len(vehicle_ids) != len(vehicles):
        raise OverlayError('overlay.vehicles need unique ids', code='OVERLAY_BAD_FIELD')
    tools = overlay.get('carrier_tools') or []
    if not isinstance(tools, list):
        raise OverlayError('overlay.carrier_tools must be a list', code='OVERLAY_BAD_FIELD')
    routing, routing_problems = _routing(overlay, locations, vehicles)
    compatibility_problems = _compatible_matrix(overlay, vehicles)
    region_targets = overlay.get('region_targets') or {}
    if not isinstance(region_targets, dict):
        raise OverlayError('overlay.region_targets must be an object', code='OVERLAY_BAD_FIELD')
    candidate_targets = overlay.get('candidate_targets') or {}
    if not isinstance(candidate_targets, dict):
        raise OverlayError('overlay.candidate_targets must be an object', code='OVERLAY_BAD_FIELD')
    return {
        'locations': locations,
        'location_index': location_index,
        'vehicles': vehicles,
        'carrier_tools': tools,
        'routing': routing,
        'region_targets': region_targets,
        'candidate_targets': candidate_targets,
        'problems': location_problems + routing_problems + compatibility_problems,
    }


def build_raw_snapshot(overlay: dict, mapping: Mapping, compiled: dict, case_ids: list[str]) -> tuple[dict, dict]:
    """Return (raw plant_transport spec, sidecar provenance payload)."""
    if overlay.get('scenario_kind', 'synthetic') != 'synthetic':
        raise OverlayError('test overlay scenario_kind must be synthetic', code='OVERLAY_SCENARIO_INVALID')
    overlay_cases = build_overlay_cases(overlay, mapping, compiled)
    if overlay_cases['problems']:
        raise OverlayError('; '.join(item['message'] for item in overlay_cases['problems']),
                           code='OVERLAY_INCOMPLETE', details={'problems': overlay_cases['problems']})
    origin = overlay.get('origin') or {}
    origin_iso = origin.get('date', '1970-01-01')
    origin_s = float(origin.get('origin_s', 0.0))
    end_s = origin.get('end_s')
    horizon = {'origin_s': origin_s}
    if end_s is not None:
        horizon['end_s'] = float(end_s)
    units = overlay.get('units') or {'distance': 'm', 'time': 's', 'mass': 'kg'}

    cases = [case for case in compiled['cases'] if case['case_id'] in set(case_ids)]
    if not cases:
        raise OverlayError(f'no compiled case matched {case_ids!r}', code='OVERLAY_CASE_MISSING')
    tasks: list[dict] = []
    task_provenance: list[dict] = []
    for case in cases:
        for candidate in case['delivery_candidates']:
            records = [item for item in case['day_records'] if item['row'] == candidate['process_row']]
            record = records[0] if records else None
            region_key = record['region_title'] if record else None
            target = (overlay_cases['region_targets'] or {}).get(region_key or '')
            if not isinstance(target, dict):
                raise OverlayError(
                    f'overlay.region_targets has no entry for region {region_key!r} used by '
                    f'{candidate["candidate_id"]}; a synthetic task needs explicit pickup/delivery ids',
                    code='OVERLAY_REGION_MISSING', details={'region': region_key})
            cand_map = overlay_cases.get('candidate_targets') or {}
            cand_override = (
                cand_map.get(candidate['candidate_id'])
                or cand_map.get(candidate.get('process_name') or '')
            )
            if cand_override is not None:
                if not isinstance(cand_override, dict):
                    raise OverlayError(
                        f'overlay.candidate_targets entry for {candidate["candidate_id"]!r} must be an object',
                        code='OVERLAY_BAD_FIELD')
                target = {**target, **cand_override}
            pickup = target.get('pickup_id')
            delivery = target.get('delivery_id')
            mass = target.get('cargo_mass_kg')
            if pickup is None or delivery is None or mass is None:
                raise OverlayError(
                    f'overlay.region_targets[{region_key!r}] needs pickup_id, delivery_id, cargo_mass_kg',
                    code='OVERLAY_REGION_INCOMPLETE', details={'region': region_key})
            release = float(target.get('release_s', origin_s))
            due = target.get('due_s')
            if due is None:
                raise OverlayError(f'overlay.region_targets[{region_key!r}].due_s is required',
                                   code='OVERLAY_REGION_INCOMPLETE')
            vehicle_type = target.get('vehicle_type_id')
            compatible = [vehicle['id'] for vehicle in overlay_cases['vehicles']
                          if vehicle_type is None or vehicle.get('type_id') == vehicle_type]
            if not compatible:
                raise OverlayError(f'no overlay vehicle matches type {vehicle_type!r}', code='OVERLAY_VEHICLE_MISSING')
            # A synthetic task is a hold-out for the whole pilot: it may never be
            # marked optional and silently dropped from the audit.  An overlay that
            # asks for mandatory=False is recorded, not honoured.
            requested_mandatory = target.get('mandatory', True)
            tasks.append({
                'id': candidate['candidate_id'],
                'demand_id': candidate['demand_id'],
                'mandatory': True,
                'mandatory_requested': bool(requested_mandatory),
                'priority_weight': float(target.get('priority_weight', 1.0)),
                'orig_id': pickup,
                'dest_id': delivery,
                'cargo_mass_kg': float(mass),
                'required_tool_type': target.get('required_tool_type'),
                'compatible_vehicle_ids': compatible,
                'load_s': float(target.get('load_s', 0.0)),
                'unload_s': float(target.get('unload_s', 0.0)),
                'release_s': release,
                'due_s': float(due),
                'due_event': target.get('due_event', 'unload_end'),
                'predecessors': target.get('predecessors') or [],
            })
            task_provenance.append({
                'task_id': candidate['candidate_id'],
                'case_id': case['case_id'],
                'plan_sheet': candidate['plan_sheet'],
                'process_row': candidate['process_row'],
                'region': region_key,
                'mandatory': True,
                'mandatory_requested': bool(requested_mandatory),
                'mandatory_rule': ('a delivery-input pilot task is always mandatory; '
                                   'overlay mandatory=false is recorded but not honoured'),
                'fields': {
                    'orig_id': 'synthetic_test_config',
                    'dest_id': 'synthetic_test_config',
                    'cargo_mass_kg': 'synthetic_test_config',
                    'release_s': 'synthetic_test_config',
                    'due_s': 'synthetic_test_config',
                    'load_s': 'synthetic_test_config',
                    'vehicle_type_id': 'synthetic_test_config',
                    'required_tool_type': 'synthetic_test_config',
                },
            })
    layout = overlay.get('layout') or {}
    raw = {
        'problem_id': overlay.get('problem_id') or f"delivery-input-overlay-{overlay.get('overlay_version', OVERLAY_VERSION)}",
        'mode': 'plant_transport',
        'scenario_kind': overlay.get('scenario_kind', 'synthetic'),
        'active_rules': overlay.get('active_rules'),
        'features': overlay.get('features', {'consolidation': True}),
        'units': units,
        'horizon': horizon,
        'layout_ref': {
            'layout_id': layout.get('layout_id', 'delivery-input-synthetic-overlay'),
            'revision': int(layout.get('revision', 0)),
            'content_hash': layout.get('content_hash', 'synthetic-overlay'),
            'provenance': {
                'overlay_version': overlay.get('overlay_version', OVERLAY_VERSION),
                'time_basis': overlay.get('time_basis'),
                'tasks': task_provenance,
                'notes': overlay.get('notes') or [],
            },
        },
        'locations': overlay_cases['locations'],
        'vehicles': overlay_cases['vehicles'],
        'carrier_tools': overlay_cases['carrier_tools'],
        'tasks': tasks,
        'routing': overlay_cases['routing'],
        'objectives': overlay.get('objectives') or [],
    }
    if raw['active_rules'] is None:
        raw.pop('active_rules')
    sidecar = {
        'overlay_version': overlay.get('overlay_version', OVERLAY_VERSION),
        'scenario_kind': raw['scenario_kind'],
        'generated_from': {
            'mapping_version': mapping.raw.get('mapping_version'),
            'case_ids': case_ids,
            'origin': origin_iso,
        },
        'field_provenance': task_provenance,
        'notes': overlay.get('notes') or [],
    }
    return (raw, sidecar)
