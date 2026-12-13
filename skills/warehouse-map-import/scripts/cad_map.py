"""Apply reviewed CAD rules and write the standalone StandardDrawing interface."""

import argparse
from collections import Counter, defaultdict
import hashlib
import json
import math
from pathlib import Path

from cad_inventory import digest, json_bytes, write_json
from standard_to_map_draft import LABELS, POINT_LABELS, REFERENCE, project, require, validate_standard


def validate_rules(rules, entities):
    ids = set()
    for rule in rules:
        rule_id, selector, label = rule['id'], rule['match'], rule['label']
        require(isinstance(rule_id, str) and rule_id and rule_id not in ids, 'RULE_ID_INVALID')
        ids.add(rule_id)
        require(label in LABELS, f'UNKNOWN_LABEL: {rule_id}')
        if 'merge_group' in rule:
            require(isinstance(rule['merge_group'], str) and rule['merge_group'].strip(),
                    f'INVALID_MERGE_GROUP: {rule_id}')
        require(selector and selector.keys() <= {'id', 'layer', 'type'}, f'INVALID_SELECTOR: {rule_id}')
        require(all(isinstance(value, str) and value for value in selector.values()), f'INVALID_SELECTOR: {rule_id}')
        require('id' in selector or 'layer' in selector, f'LAYER_REQUIRED: {rule_id}')
        if 'id' in selector:
            entity = entities.get(selector['id'])
            require(entity is not None and all(entity.get(key) == value for key, value in selector.items()),
                    f'ENTITY_OVERRIDE_NOT_FOUND: {rule_id}')
        if label in {'station', 'access_point', 'zone'}:
            require(isinstance(rule.get('name'), str) and rule['name'].strip(), f'TARGET_NAME_REQUIRED: {rule_id}')
        if label == 'ground':
            require(isinstance(rule.get('basis'), str) and rule['basis'].strip(), f'GROUND_SOURCE_REQUIRED: {rule_id}')
        if label == 'ignore':
            require(isinstance(rule.get('reason'), str) and rule['reason'].strip(), f'IGNORE_REASON_REQUIRED: {rule_id}')


def decide(entity, rules):
    matches = [rule for rule in rules if all(entity.get(key) == value for key, value in rule['match'].items())]
    if not matches:
        return 'unmatched', [], None

    def specificity(rule):
        match = rule['match']
        return 3 if 'id' in match else 2 if 'type' in match else 1
    level = max(map(specificity, matches))
    winners = sorted((rule for rule in matches if specificity(rule) == level), key=lambda rule: rule['id'])
    ids = [rule['id'] for rule in winners]
    if len(winners) != 1:
        return 'conflict', ids, None
    return ('ignored' if winners[0]['label'] == 'ignore' else 'mapped'), ids, winners[0]


def rule_index(rules):
    by_id,by_layer=defaultdict(list),defaultdict(list)
    for rule in rules:
        selector=rule['match']
        (by_id[selector['id']] if 'id' in selector else by_layer[selector['layer']]).append(rule)
    return lambda entity: by_id.get(entity['id'],[])+by_layer.get(entity['layer'],[])


def make_standard(inventory, mapping, features, report):
    config = mapping['grid']
    scale = config['meters_per_unit']
    left, top = config['origin_wcs']
    columns, rows = config['columns'], config['rows']
    require(type(columns) is int and type(rows) is int, 'MAPPING_GRID_SIZE_INVALID')

    def xy(point):
        x, y = point
        return [(x - left) * scale, (top - y) * scale]

    normalized = []
    for entity, rule in features:
        geometry = entity['geometry']
        z = (geometry or {}).get('z')
        plane_m = None if z is None else z * scale
        if geometry is not None:
            kind = geometry['type']
            if kind == 'rect':
                xmin, ymin, xmax, ymax = geometry['bounds']
                geometry = dict(type=kind, bounds=xy((xmin, ymax)) + xy((xmax, ymin)))
            elif kind == 'point':
                geometry = dict(type=kind, at=xy(geometry['at']))
            elif kind in {'line', 'polyline'}:
                geometry = {**geometry, 'points': [xy(point) for point in geometry['points']]}
            elif kind == 'paths':
                geometry = {**geometry, 'paths': [[xy(point) for point in part] for part in geometry['paths']]}
            geometry.pop('z', None)
        normalized.append(dict(id=entity['id'], label=rule['label'], geometry=geometry,
                               plane_m=plane_m,
                               name=rule.get('name') or entity.get('text'),
                               source_ref=dict(handle=entity.get('handle', entity['id']),
                                               layer=entity.get('original_layer', entity['layer']),
                                               effective_layer=entity['layer'],
                                               type=entity['type'], rule_id=rule['id'],
                                               instance_path=entity.get('instance_path', [])),
                               basis=rule.get('basis'), reason=rule.get('reason'), width_m=rule.get('width_m'),
                               **({'merge_group': rule['merge_group']} if 'merge_group' in rule else {})))
    insunits = inventory['capture'].get('insunits_raw')
    insertion_scale = {1: 0.0254, 2: 0.3048, 4: 0.001, 5: 0.01, 6: 1, 7: 1000}.get(insunits)
    return dict(format='StandardDrawing', version='0.1', name=mapping['name'], source=inventory['source'],
                inventory_sha256=report['inventory_sha256'], mapping_sha256=report['mapping_sha256'],
                frame=dict(unit='m', x_axis='right', y_axis='down', extent_m=[columns, rows]),
        calibration=dict(origin_wcs=config['origin_wcs'], meters_per_unit=scale, basis=config['basis'],
                                 independent_check=config['independent_check'], insunits_raw=insunits,
                                 insertion_unit_conflict=(not math.isclose(scale, insertion_scale)
                                                          if insertion_scale is not None else None),
                                 curve_tolerance_m=(inventory['capture']['curve_flattening_source_units'] * scale
                                                    if 'curve_flattening_source_units' in inventory['capture'] else None)),
                features=normalized, issues=list(report['issues']))


def map_entities(inventory, mapping, inventory_hash, mapping_hash, build):
    require(inventory['version'] == mapping['version'] == '0.1', 'VERSION_UNSUPPORTED')
    require(inventory_hash == mapping['inventory_sha256'], 'INVENTORY_HASH_MISMATCH')
    entities = {item['id']: item for item in inventory['entities']}
    require(len(entities) == len(inventory['entities']), 'ENTITY_ID_DUPLICATE')
    validate_rules(mapping['rules'], entities)
    selected = set(mapping.get('entity_ids', entities))
    require(selected and selected <= entities.keys(), 'ENTITY_SCOPE_INVALID')
    layers = {item['name']: item for item in inventory['layers']}
    decisions, features, issues = [], [], []
    candidates=rule_index(mapping['rules'])
    for key in sorted(selected):
        entity = entities[key]
        status, rule_ids, rule = decide(entity, candidates(entity))
        label = rule['label'] if rule else None
        layer = layers.get(entity['layer'], {})
        if status == 'mapped' and label not in REFERENCE:
            if type(layer.get('on')) is not bool or type(layer.get('frozen')) is not bool:
                status = 'layer_state_unknown'
            elif not layer['on'] or layer['frozen'] or entity.get('visible') is False:
                status = 'hidden_layer'
        if build and status == 'mapped' and entity['type'] == 'INSERT':
            reason = rule.get('reason')
            if not isinstance(reason, str) or not reason.strip():
                status = 'block_use_unreviewed'
        if status == 'mapped' and entity['type'] == 'ATTRIB' and label in POINT_LABELS:
            selector = rule['match']
            if 'id' not in selector and selector.get('type') != 'ATTRIB':
                status = 'attribute_label_unreviewed'
        decisions.append(dict(id=key, layer=entity['layer'], type=entity['type'],
                              status=status, label=label, rule_ids=rule_ids,
                              basis=rule.get('basis') if rule else None, reason=rule.get('reason') if rule else None))
        if status == 'mapped':
            features.append((entity, rule))
        elif status != 'ignored':
            issues.append(dict(code=status.upper(), entity_id=key, blocking=True))
    if inventory['capture']['coverage'] != 'top_level':
        issues.append(dict(code='FILTERED_CAPTURE', blocking=True))
    issues.extend(inventory.get('issues', []))
    excluded = defaultdict(Counter)
    for key in entities.keys() - selected:
        entity = entities[key]
        excluded[entity['layer']][entity['type']] += 1
    if excluded:
        issues.append(dict(code='PARTIAL_ENTITY_SCOPE', blocking=True))
    references = {ref['name'] for ref in inventory['references']}
    exclusions = mapping.get('xref_exclusions', {})
    require(exclusions.keys() <= references and all(isinstance(reason, str) and reason.strip()
            for reason in exclusions.values()), 'XREF_EXCLUSION_INVALID')
    for name in sorted(references):
        issues.append(dict(code='XREF_EXCLUDED' if name in exclusions else 'XREF_UNINSPECTED',
                           name=name, reason=exclusions.get(name), blocking=name not in exclusions))
    report = dict(version='0.1', source=inventory['source'], inventory_sha256=inventory_hash,
                  mapping_sha256=mapping_hash, decisions=decisions,
                  scope=dict(total_entities=len(entities), selected_entities=len(selected),
                             excluded_by_layer=dict(excluded)),
                  counts=dict(Counter(item['status'] for item in decisions)), issues=issues)
    standard = None
    if build:
        try:
            standard = make_standard(inventory, mapping, features, report)
            validate_standard(standard)
        except (AttributeError, TypeError, KeyError, ValueError, OverflowError) as error:
            standard = None
            issues.append(dict(code='DRAFT_BLOCKED', detail=str(error), blocking=True))
    return report, standard


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--inventory', type=Path, required=True)
    parser.add_argument('--mapping', type=Path, required=True)
    parser.add_argument('--report', type=Path, required=True)
    parser.add_argument('--standard', type=Path, help='write the standalone StandardDrawing interface')
    parser.add_argument('--draft', type=Path, help='compatibility shortcut through StandardDrawing')
    args = parser.parse_args()
    try:
        inventory, mapping = [json.loads(path.read_text(encoding='utf-8-sig'))
                              for path in (args.inventory, args.mapping)]
        paths = [path for path in (args.inventory, args.mapping, args.report, args.standard, args.draft) if path]
        require(len({path.resolve() for path in paths}) == len(paths), 'PATHS_MUST_DIFFER')
        for path in (args.report, args.standard, args.draft):
            if path and path.exists():
                raise FileExistsError(path)
        report, standard = map_entities(inventory, mapping, digest(args.inventory), digest(args.mapping),
                                        bool(args.standard or args.draft))
        draft = None
        if standard is not None:
            standard_hash = hashlib.sha256(json_bytes(standard)).hexdigest()
            report['standard_sha256'] = standard_hash
            if args.standard:
                write_json(args.standard, standard)
            if args.draft:
                draft = project(standard, standard_hash, report)
        write_json(args.report, report)
        if draft is not None:
            write_json(args.draft, draft)
        elif args.draft or (args.standard and standard is None):
            parser.exit(2, 'CAD_DRAFT_BLOCKED: see report\n')
    except (OSError, AttributeError, KeyError, TypeError, ValueError) as error:
        parser.exit(2, f'CAD_MAPPING_INVALID: {error}\n')


if __name__ == '__main__':
    main()
