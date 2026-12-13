"""Import cleaned CAD evidence into an editable, unapproved layout draft."""
from copy import deepcopy
import math

from cad_core.fitting import build_fitting_project
from core.storage_codec import load_project


def build_native_project(packet):
    from pathlib import Path
    from cad_core.bridge import modules, raw_json
    from shapely import build_area
    from shapely.geometry import LineString, box
    from shapely.ops import unary_union

    project = build_fitting_project(packet)
    _, _, converter = modules(Path(__file__).resolve().parents[1])
    layout = project['layout']
    width, height = packet['frame']['extent_m']
    viewport = box(0, 0, width, height)
    cells, provenance, objects, pending = {}, {}, [], []
    face_shapes = {'architecture': [], 'passage': []}
    priority = {'T_AISLE': 1, 'T_WALL': 3, 'T_OBSTACLE': 4}
    notes, marks, candidate_faces = [], [], []
    point_labels = {}

    def defer(feature, group, reason, **details):
        pending.append(dict(id=feature['id'], layer=group, reason=reason,
                            source_ref=deepcopy(feature['source_ref']), **details))

    for group in packet['layers']:
        role = group['id']
        for feature in group['features']:
            geometry = feature['geometry']
            source = feature['source_ref']
            origin = 'DWG ' + source['layer'] + ' #' + '/'.join([*source['instance_path'], source['handle']])
            record = dict(id=feature['id'], layer=role, source_ref=deepcopy(source),
                          source_refs=deepcopy(feature.get('source_refs', [source])))
            if role == 'equipment_points' and geometry['type'] == 'point':
                x, y = geometry['at']
                if not (0 <= x < width and 0 <= y < height):
                    defer(feature, role, '图幅外点位，未夹到边界或改变位置')
                    continue
                identifier = 'cad-note-' + feature['id']
                source_key = '/'.join([*source['instance_path'], source['handle']])
                text = str(feature.get('name') or ('设备点位 #' + source_key))[:120]
                notes.append(dict(id=identifier, text=text, kind='note',
                                  anchor=dict(col=math.floor(x), row=math.floor(y)), source_ref=origin))
                point_labels[feature.get('label','unknown')] = point_labels.get(feature.get('label','unknown'),0)+1
                objects.append(dict(record, annotation_id=identifier, original_at=[x, y],
                                    source_feature_ids=deepcopy(feature.get('source_feature_ids', [])),
                                    basis=feature.get('basis'), status='candidate'))
                continue
            if role not in ('architecture', 'passage'):
                defer(feature, role, '保留矢量对照；设备轮廓细部不推定占地，参考线不推定通行')
                continue
            label = feature.get('label')
            if role == 'architecture' and label not in ('wall','wall_reference','column','column_candidate'):
                defer(feature, role, '建筑用途未核实，未生成地形')
                continue
            if role == 'passage' and label not in ('aisle','aisle_reference'):
                defer(feature, role, '通道用途未核实，未生成地形')
                continue
            rings = []
            for path_index, path in enumerate(converter.drawing_paths(geometry)):
                if len(path) >= 4 and math.dist(path[0], path[-1]) <= 1e-8:
                    rings.append(LineString([*path[:-1], path[0]]))
                else:
                    defer(feature, role, '开放路径缺少面宽依据，未扩成地形', path_index=path_index)
            if not rings:
                continue
            try:
                shape = build_area(unary_union(rings)).intersection(viewport)
            except Exception as error:
                defer(feature, role, '闭合面建面失败：' + type(error).__name__)
                continue
            if shape.is_empty or shape.area <= 1e-9:
                defer(feature, role, '面在图幅外或无有效面积')
                continue
            if role == 'passage' and shape.area < 1:
                defer(feature, role, '不足一平方米的闭合线细部，未推定为通道面')
                continue
            face_shapes[role].append(shape)
            if role == 'passage':
                face = dict(record, status='candidate_unreviewed', geometry=deepcopy(geometry),
                            clipped_area_m2=shape.area, mark_ids=[])
                for part_index, part in enumerate(getattr(shape,'geoms',[shape])):
                    if part.geom_type != 'Polygon':
                        continue
                    points=[]
                    for x,y in part.exterior.coords:
                        point=dict(col=math.floor(x),row=math.floor(y))
                        if not points or point != points[-1]:
                            points.append(point)
                    if (2 <= len(points) <= 500 and len(marks)<250 and
                        all(0<=p['col']<math.ceil(width) and 0<=p['row']<math.ceil(height) for p in points)):
                        mark_id='cad-candidate-'+feature['id']+'-'+str(part_index)
                        if len(mark_id)>80:
                            continue
                        marks.append(dict(id=mark_id,name=('待核通道 '+feature['id'])[:60],points=points,
                                          source=dict(kind='drawing_geometry',cad=dict(id=feature['id'],
                                              source_ref=origin[:200],role='passage_candidate',
                                              layer=source['layer'][:200],handle=source['handle'][:200]))))
                        face['mark_ids'].append(mark_id)
                candidate_faces.append(face)
                defer(feature, role, '闭合通道候选未核实净空与贯通端点，仅生成可编辑标记，不生成可通行格')
                continue
            terrain = 'T_AISLE' if role == 'passage' else ('T_OBSTACLE' if label in ('column','column_candidate') else 'T_WALL')
            minx, miny, maxx, maxy = shape.bounds
            mapped = []
            for row in range(max(0, math.floor(miny)), min(math.ceil(height), math.ceil(maxy))):
                for col in range(max(0, math.floor(minx)), min(math.ceil(width), math.ceil(maxx))):
                    overlap = shape.intersection(box(col, row, col+1, row+1)).area
                    # Walls retain thin evidence. Aisles require a full 1m square.
                    accepted = overlap > 1e-9 if role == 'architecture' else overlap >= 1-1e-8
                    if not accepted:
                        continue
                    key = (col, row)
                    mapped.append([col, row])
                    provenance.setdefault(key, []).append(feature['id'])
                    if key not in cells or priority[terrain] > priority[cells[key]]:
                        cells[key] = terrain
            objects.append(dict(record, terrain_id=terrain, cells=mapped,
                                clipped_area_m2=shape.area, cell_area_m2=len(mapped),
                                grid_to_face_area_ratio=len(mapped)/shape.area,
                                status='draft_geometry'))
            if not mapped:
                defer(feature, role, '闭合面未覆盖完整通道格，或未产生可表示的地形格')

    layout['cells'] = [dict(col=col,row=row,terrain_id=terrain,zone_id=None)
                       for (col,row),terrain in sorted(cells.items(),key=lambda item:(item[0][1],item[0][0]))]
    layout['annotations'] = notes
    counts = {terrain: sum(1 for value in cells.values() if value == terrain) for terrain in priority}
    report = dict(format='CadNativeImportReport',version='0.1',status='editable_draft',
                  source=deepcopy(packet['source']),input_sha256=layout['extensions']['cad_fitting']['input_sha256'],
                  selected_layers=[g['id'] for g in packet['layers']],
                  grid_cell_size_m=1,terrain_counts=counts,annotation_count=len(notes),
                  candidate_mark_count=len(marks),point_source_labels=point_labels,
                  candidate_faces=candidate_faces,
                  pending_count=len(pending),pending=pending,
                  objects=objects,cell_sources=[dict(col=c,row=r,feature_ids=ids) for (c,r),ids in provenance.items()],
                  face_union_area_m2={role:unary_union(shapes).area if shapes else 0 for role,shapes in face_shapes.items()},
                  rasterized_area_m2=deepcopy(counts),
                  quantization=dict(wall_rule='与真实闭合面有正面积相交；薄墙会扩大至1米格',
                                    aisle_rule='整格被闭合通道面覆盖；墙柱优先，不推定开放线宽度',
                                    point_rule='米坐标向下取整到零基格，保留原坐标与来源'),
                  transport_review=dict(status='not_approved',blockers=['未确认完整可通行地面范围','未确认设备接入点与运输端点','须复核门洞、墙端、窄通道与量化损失']),
                  missing_equipment_sources=deepcopy(packet.get('missing_equipment_sources',[])),
                  calibration=deepcopy(packet['calibration']))
    layout['extensions']['cad_native'] = dict(version='0.1',status='editable_draft',
                  import_report=deepcopy(report),snapshot_note='导入时的来源快照；后续编辑以当前cells与annotations为准')
    layout['extensions']['map_marks'] = marks
    layout['extensions']['cad_fitting']['import_mode'] = 'native'
    layout['extensions']['cad_fitting']['purpose'] = '原图证据转换的可编辑草稿；运输审查未通过'
    return load_project(raw_json(project)), report
