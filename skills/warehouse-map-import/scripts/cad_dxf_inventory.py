"""Read an AutoCAD DXF export while preserving source entity and block instance identities."""

import argparse
from collections import Counter, defaultdict
import math
from pathlib import Path

from cad_inventory import digest, write_json


def geometry_of(entity, transform, tolerance, trace_hatch=False):
    from ezdxf.math import Vec3
    from ezdxf.path import make_path

    kind = entity.dxftype()
    if kind == 'HATCH' and trace_hatch:
        parts = []
        heights = []
        for outline in make_path(entity).transform(transform).sub_paths():
            vertices = list(outline.flattening(tolerance))
            if len(vertices) < 2 or max(point.z for point in vertices) - min(point.z for point in vertices) > 1e-8:
                return None
            parts.append([[point.x, point.y] for point in vertices])
            heights.extend(point.z for point in vertices)
        return (dict(type='paths', paths=parts, boundary_only=True, z=heights[0])
                if parts and max(heights) - min(heights) <= 1e-8 else None)
    if kind in {'POINT', 'TEXT', 'MTEXT', 'ATTRIB'}:
        position = entity.dxf.location if kind == 'POINT' else entity.dxf.insert
        point = Vec3(position) if kind in {'POINT', 'MTEXT'} else entity.ocs().to_wcs(position)
        point = transform.transform(point)
        return dict(type='point', at=[point.x, point.y], z=point.z)
    if kind not in {'LINE', 'ARC', 'CIRCLE', 'ELLIPSE', 'SPLINE', 'LWPOLYLINE', 'POLYLINE'}:
        return None
    if kind == 'POLYLINE' and not entity.is_2d_polyline:
        return None
    path = make_path(entity).transform(transform)
    vertices = list(path.flattening(tolerance))
    if len(vertices) < 2 or max(p.z for p in vertices) - min(p.z for p in vertices) > 1e-8:
        return None
    points = [[point.x, point.y] for point in vertices]
    if kind == 'LINE':
        return dict(type='line', points=points, z=vertices[0].z)
    geometry = dict(type='polyline', points=points, closed=path.is_closed, z=vertices[0].z)
    if kind == 'LWPOLYLINE' and entity.has_width:
        geometry['centerline_only'] = True
    return geometry


def read_inventory(source, dxf, layers, expand_layers, tolerance, hatch_layers=()):
    import ezdxf
    from ezdxf.math import Matrix44

    document = ezdxf.readfile(dxf)
    census = defaultdict(Counter)
    entities, capture_issues = [], []
    references = [dict(name=block.name, path=block.block.dxf.xref_path, status='uninspected')
                  for block in document.blocks if block.block.is_xref or block.block.is_xref_overlay]

    def visit(entity, matrix, instances, inherited_layer=None, stack=(), visible=True, source_handle=None):
        handle, own_layer = source_handle or entity.dxf.handle, entity.dxf.layer
        kind = entity.dxftype()
        layer = inherited_layer if own_layer == '0' and inherited_layer else own_layer
        identifier = '/'.join((*instances, handle))
        layer_record = document.layers.get(layer) if layer in document.layers else None
        visible = visible and layer_record is not None and not (layer_record.is_off() or layer_record.is_frozen())
        geometry = geometry_of(entity, matrix, tolerance, layer in hatch_layers)
        text = entity.plain_text() if kind in {'TEXT', 'MTEXT', 'ATTRIB'} else None
        entry = dict(id=identifier, handle=handle, layer=layer, original_layer=own_layer, type=kind,
                     geometry=geometry, text=text, instance_path=list(instances), visible=visible)
        entities.append(entry)
        census[layer][kind] += 1
        if kind != 'INSERT':
            return
        name = entity.dxf.name
        entry['block_name'] = name
        if layer not in expand_layers and not instances:
            return
        block = entity.block()
        if (block is None or name.casefold() in stack or len(stack) >= 32
                or block.block.is_xref or block.block.is_xref_overlay or entity.has_extension_dict):
            capture_issues.append(dict(code='INSERT_EXPANSION_UNSUPPORTED', entity_id=identifier, blocking=True))
            return
        inserts = list(entity.multi_insert()) if entity.mcount > 1 else [entity]
        for index, insert in enumerate(inserts):
            key = f'{handle}[{index}]' if len(inserts) > 1 else handle
            ancestry = (*instances, key)
            composite = insert.matrix44() @ matrix
            nested_stack = (*stack, name.casefold())
            for child in block:
                visit(child, composite, ancestry, layer, nested_stack, visible)
            # Attribute positions are already in the owning layout, so apply the parent matrix only.
            for attribute, original in zip(insert.attribs, entity.attribs, strict=True):
                visit(attribute, matrix, ancestry, layer, nested_stack, visible, source_handle=original.dxf.handle)

    for entity in document.modelspace():
        if not layers or entity.dxf.layer in layers:
            visit(entity, Matrix44(), ())
    layer_stats = [dict(name=layer.dxf.name, on=not layer.is_off(), frozen=layer.is_frozen(),
                        locked=layer.is_locked(), kinds=dict(census[layer.dxf.name])) for layer in document.layers]
    if len({entity['id'] for entity in entities}) != len(entities):
        raise ValueError('duplicate DXF entity instance ID')
    return dict(
        version='0.1', source=dict(file_name=source.name, sha256=digest(source)),
        capture=dict(space='Model', coverage='filtered' if layers else 'top_level',
                     cad_version=document.dxfversion, insunits_raw=document.units,
                     dxf_sha256=digest(dxf), curve_flattening_source_units=tolerance,
                     expanded_layers=sorted(expand_layers), selected_layers=sorted(layers),
                     traced_hatch_layers=sorted(hatch_layers)),
        layers=sorted(layer_stats, key=lambda layer: layer['name']),
        entities=sorted(entities, key=lambda entity: entity['id']), references=references, issues=capture_issues,
    )


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--source', type=Path, required=True, help='original DWG or hash-verified copy')
    parser.add_argument('--dxf', type=Path, required=True, help='AutoCAD export of the same drawing')
    parser.add_argument('--output', type=Path, required=True)
    parser.add_argument('--layer', action='append', default=[], help='filter for review only')
    parser.add_argument('--expand-layer', action='append', default=[], help='expand INSERTs on this layer')
    parser.add_argument('--hatch-layer', action='append', default=[], help='capture HATCH boundaries for reference')
    parser.add_argument('--curve-tolerance', type=float, required=True, help='path flattening in source units')
    args = parser.parse_args()
    try:
        if not math.isfinite(args.curve_tolerance) or args.curve_tolerance <= 0:
            raise ValueError('curve tolerance must be finite and positive')
        write_json(args.output, read_inventory(args.source, args.dxf, set(args.layer),
                                               set(args.expand_layer), args.curve_tolerance, set(args.hatch_layer)))
    except (ImportError, OSError, TypeError, ValueError, RuntimeError) as error:
        parser.exit(2, f'DXF_INVENTORY_INVALID: {error}\n')


if __name__ == '__main__':
    main()
