import base64
from copy import deepcopy
import hashlib
import json
from pathlib import Path
import shutil
import tempfile
import unittest
from uuid import uuid4

import app
from business import layout_reference
from cad_raw_overlay import (
    RAW_OVERLAY_FORMAT,
    RAW_OVERLAY_VERSION,
    build_raw_overlay,
    compact_json,
    normalize_overlay_payload,
    validate_drawing_geometry,
)
from cad_workbench import raw_json
from commands import Editor
from domain import LayoutError, new_project
from storage import load_project


def _sha_bytes(raw: bytes) -> str:
    return hashlib.sha256(raw).hexdigest()


def _make_inventory_state(*, with_hidden=True, filtered_scope=False):
    entities = [
        dict(
            id='e-wall',
            handle='10',
            layer='RAW_WALL',
            original_layer='RAW_WALL',
            type='LWPOLYLINE',
            geometry=dict(type='polyline', points=[[1000, 9000], [5000, 9000], [5000, 7000]], closed=False),
            text=None,
            instance_path=[],
            visible=True,
        ),
        dict(
            id='e-unmapped',
            handle='20',
            layer='RAW_EQUIP_[A"]',
            original_layer='RAW_EQUIP_[A"]',
            type='LINE',
            geometry=dict(type='line', points=[[-2000, 5000], [4000, 5000]]),
            text=None,
            instance_path=['BLK1'],
            visible=True,
        ),
        dict(
            id='e-text',
            handle='30',
            layer='RAW_TEXT',
            original_layer='RAW_TEXT',
            type='TEXT',
            geometry=dict(type='point', at=[3500, 6500]),
            text='  1号检修位  ',
            instance_path=[],
            visible=True,
        ),
        dict(
            id='e-outside',
            handle='40',
            layer='RAW_OUTSIDE',
            original_layer='RAW_OUTSIDE',
            type='LINE',
            geometry=dict(type='line', points=[[50000, 50000], [60000, 60000]]),
            text=None,
            instance_path=[],
            visible=True,
        ),
    ]
    if with_hidden:
        entities.append(
            dict(
                id='e-hidden',
                handle='50',
                layer='RAW_HIDDEN',
                original_layer='RAW_HIDDEN',
                type='LINE',
                geometry=dict(type='line', points=[[1000, 2000], [4000, 2000]]),
                text=None,
                instance_path=[],
                visible=False,
            )
        )
    layers = [
        dict(name='RAW_WALL', on=True, frozen=False, locked=False, kinds={'LWPOLYLINE': 1}),
        dict(name='RAW_EQUIP_[A"]', on=True, frozen=False, locked=False, kinds={'LINE': 1}),
        dict(name='RAW_TEXT', on=True, frozen=False, locked=False, kinds={'TEXT': 1}),
        dict(name='RAW_OUTSIDE', on=True, frozen=False, locked=False, kinds={'LINE': 1}),
    ]
    if with_hidden:
        layers.append(dict(name='RAW_HIDDEN', on=False, frozen=False, locked=False, kinds={'LINE': 1}))
    inv = dict(
        version='0.1',
        source=dict(file_name='测试厂房.dwg', sha256='a' * 64),
        capture=dict(
            space='Model',
            coverage='filtered' if filtered_scope else 'top_level',
            cad_version='AC1032',
            insunits_raw=4,
            curve_flattening_source_units=1.0,
            expanded_layers=[],
            selected_layers=['RAW_WALL'] if filtered_scope else [],
            traced_hatch_layers=[],
        ),
        layers=layers,
        entities=entities,
        references=[],
        issues=[],
    )
    inv_bytes = raw_json(inv)
    mapping = dict(
        version='0.1',
        name='测试厂房',
        inventory_sha256=_sha_bytes(inv_bytes),
        entity_ids=['e-wall'],
        grid=dict(
            origin_wcs=[0, 10000],
            columns=20,
            rows=10,
            meters_per_unit=0.001,
            basis='测试标定 1000mm=1m',
            independent_check=dict(source_ref='C1', drawing_units=10000, expected_m=10, tolerance_m=0.01),
        ),
        rules=[
            dict(id='r-ignore', match=dict(layer='RAW_WALL'), label='ignore', reason='测试排除规则不拦截原始导出'),
        ],
    )
    return dict(
        format='CadWorkbench',
        version='0.1',
        id='wb-test-' + uuid4().hex[:8],
        revision=0,
        mode='inventory',
        reviews={},
        inventory_b64=base64.b64encode(inv_bytes).decode('ascii'),
        mapping=mapping,
        layer_plan={'["RAW_WALL",""]': dict(group_name='排除', disposition='exclude', label='', basis='test')},
    )


class RawOverlayTests(unittest.TestCase):
    def test_build_raw_overlay_inventory_intact_and_clipping(self):
        state = _make_inventory_state()
        packet = build_raw_overlay(state)
        self.assertEqual(packet['format'], RAW_OVERLAY_FORMAT)
        self.assertEqual(packet['version'], RAW_OVERLAY_VERSION)
        dg = packet['drawing_geometry']
        self.assertEqual(dg['kind'], 'raw_dwg')
        layer_names = {g['name']: g for g in dg['fitting_layers']}
        # Rule 'ignore' & entity_ids & layer_plan must NOT filter out RAW_WALL or unmapped layers.
        self.assertEqual(set(layer_names.keys()), {'RAW_WALL', 'RAW_EQUIP_[A"]', 'RAW_TEXT'})
        self.assertNotIn('RAW_HIDDEN', layer_names)
        self.assertNotIn('RAW_OUTSIDE', layer_names)

        # Interior path preserved verbatim in meters: [1000,9000] -> [1.0, 1.0], [5000,7000] -> [5.0, 3.0].
        wall_pts = layer_names['RAW_WALL']['paths'][0]['points']
        self.assertEqual(wall_pts, [[1.0, 1.0], [5.0, 1.0], [5.0, 3.0]])

        # Border-crossing path clipped to [0, 20] x [0, 10]: [-2, 5] -> [4, 5] becomes [0, 5] -> [4, 5].
        equip_pts = layer_names['RAW_EQUIP_[A"]']['paths'][0]['points']
        self.assertEqual(equip_pts, [[0.0, 5.0], [4.0, 5.0]])

        # Text point preserved with trimmed text.
        text_pt = layer_names['RAW_TEXT']['points'][0]
        self.assertEqual(text_pt['at'], [3.5, 3.5])
        self.assertEqual(text_pt['text'], '1号检修位')

        # include_hidden=True includes RAW_HIDDEN.
        with_hidden = build_raw_overlay(state, include_hidden=True)
        self.assertIn('RAW_HIDDEN', {g['name'] for g in with_hidden['drawing_geometry']['fitting_layers']})

        # layers subset filtering.
        subset = build_raw_overlay(state, layers=['RAW_TEXT'])
        self.assertEqual([g['name'] for g in subset['drawing_geometry']['fitting_layers']], ['RAW_TEXT'])

    def test_build_raw_overlay_standard_mode(self):
        std_state = dict(
            format='CadWorkbench',
            version='0.1',
            id='wb-std',
            revision=2,
            mode='standard',
            reviews={},
            standard=dict(
                format='StandardDrawing',
                version='0.1',
                name='标准图测试',
                source=dict(file_name='std.dwg', sha256='b' * 64),
                inventory_sha256='c' * 64,
                mapping_sha256='d' * 64,
                frame=dict(unit='m', x_axis='right', y_axis='down', extent_m=[20, 10]),
                calibration=dict(
                    origin_wcs=[0, 10],
                    meters_per_unit=1.0,
                    basis='1m',
                    independent_check=dict(source_ref='L1', drawing_units=10, expected_m=10, tolerance_m=0.01),
                ),
                features=[
                    dict(
                        id='f1',
                        label='wall_reference',
                        geometry=dict(type='line', points=[[1, 1], [10, 1]]),
                        source_ref=dict(handle='1', layer='WALL_RAW', type='LINE', rule_id='r1', instance_path=[]),
                    ),
                    dict(
                        id='f2',
                        label='drawing_label',
                        name='入口A',
                        geometry=dict(type='point', at=[2, 3]),
                        source_ref=dict(handle='2', layer='TXT_RAW', type='TEXT', rule_id='r2', instance_path=[]),
                    ),
                ],
                issues=[],
            ),
        )
        packet = build_raw_overlay(std_state)
        names = {g['name'] for g in packet['drawing_geometry']['fitting_layers']}
        self.assertEqual(names, {'WALL_RAW', 'TXT_RAW'})

    def test_from_source_dxf_recovers_all_layers_on_filtered_inventory(self):
        import ezdxf
        import sys
        scripts_dir = str((Path(__file__).resolve().parents[1] / 'skills/warehouse-map-import/scripts').resolve())
        if scripts_dir not in sys.path:
            sys.path.insert(0, scripts_dir)
        from cad_dxf_inventory import read_inventory

        with tempfile.TemporaryDirectory() as tmp:
            ev_dir = Path(tmp)
            dxf_path = ev_dir / 'sample.dxf'
            doc = ezdxf.new('R2018', units=4)
            msp = doc.modelspace()
            for idx, lname in enumerate(['L1', 'L2', 'L3', 'L4', 'L5'], start=1):
                doc.layers.new(lname)
                msp.add_line((1000, idx * 1000), (8000, idx * 1000), dxfattribs={'layer': lname})
            doc.saveas(dxf_path)

            # Filtered inventory captures only L1 and L2.
            filtered_inv = read_inventory(dxf_path, dxf_path, {'L1', 'L2'}, set(), 1.0, set())
            inv_bytes = raw_json(filtered_inv)
            wb_state = dict(
                format='CadWorkbench',
                version='0.1',
                id='wb-dxf',
                revision=0,
                mode='inventory',
                reviews={},
                inventory_b64=base64.b64encode(inv_bytes).decode('ascii'),
                mapping=dict(
                    version='0.1',
                    name='dxf-5layers',
                    inventory_sha256=_sha_bytes(inv_bytes),
                    grid=dict(
                        origin_wcs=[0, 10000],
                        columns=20,
                        rows=10,
                        meters_per_unit=0.001,
                        basis='test',
                        independent_check=dict(source_ref='C1', drawing_units=1000, expected_m=1, tolerance_m=0.01),
                    ),
                    rules=[],
                ),
                source_import=dict(source_name='sample.dxf', source_sha256='e' * 64, evidence_path=str(ev_dir)),
            )
            only_filtered = build_raw_overlay(wb_state, from_source_dxf=False)
            self.assertEqual(
                {g['name'] for g in only_filtered['drawing_geometry']['fitting_layers']},
                {'L1', 'L2'},
            )
            recovered = build_raw_overlay(wb_state, from_source_dxf=True)
            self.assertEqual(
                {g['name'] for g in recovered['drawing_geometry']['fitting_layers']},
                {'L1', 'L2', 'L3', 'L4', 'L5'},
            )

    def test_normalize_overlay_payload_formats_and_validation(self):
        raw_packet = build_raw_overlay(_make_inventory_state())
        dg1, s1 = normalize_overlay_payload(raw_packet, dict(columns=20, rows=10))
        self.assertEqual(dg1['kind'], 'raw_dwg')
        self.assertFalse(s1['size_mismatch'])

        fitting_packet = dict(
            format='CadFittingLayers',
            version='0.1',
            source=dict(file_name='fit.dwg', sha256='f' * 64),
            frame=dict(unit='m', x_axis='right', y_axis='down', extent_m=[10, 10]),
            calibration=dict(origin_wcs=[0, 10], meters_per_unit=0.001),
            layers=[
                dict(
                    id='architecture',
                    name='建筑',
                    features=[
                        dict(
                            id='w1',
                            source_ref=dict(handle='1', layer='WALL', instance_path=[]),
                            geometry=dict(type='line', points=[[1, 1], [5, 1]]),
                        )
                    ],
                )
            ],
        )
        dg2, s2 = normalize_overlay_payload(fitting_packet, dict(columns=20, rows=10))
        self.assertEqual(dg2['kind'], 'fitting_layers')
        self.assertTrue(s2['size_mismatch'])

        proj = new_project('带底图项目', 20, 10)
        proj['layout']['extensions'] = dict(drawing_geometry=dg1)
        dg3, s3 = normalize_overlay_payload(proj, dict(columns=20, rows=10))
        self.assertEqual(s3['layer_count'], 3)

        standalone = dict(version='1', walls=[dict(id='w1', points=[[1, 1], [4, 1]])])
        dg4, s4 = normalize_overlay_payload(standalone)
        self.assertEqual(s4['legacy_count'], 1)

        with self.assertRaises(LayoutError):
            validate_drawing_geometry(dict(version='1', walls=[dict(id='bad', points=[[float('nan'), 1], [2, 2]])]))
        with self.assertRaises(LayoutError):
            normalize_overlay_payload(dict(unknown=True))

    def test_editor_replace_drawing_geometry_undo_lock_and_business_hash(self):
        proj = new_project('复刻测试', 20, 10)
        editor = Editor(proj)
        editor.apply_command(dict(
            type='paint_terrain',
            base_revision=editor.layout['revision'],
            payload=dict(cells=[dict(col=2, row=2), dict(col=3, row=2)], terrain_id='T_GROUND'),
        ))
        editor.apply_command(dict(
            type='upsert_annotation',
            base_revision=editor.layout['revision'],
            payload=dict(annotation=dict(id='a1', kind='workstation', text='工位1', anchor=dict(col=2, row=2))),
        ))
        editor.apply_command(dict(
            type='upsert_map_mark',
            base_revision=editor.layout['revision'],
            payload=dict(mark=dict(id='m1', name='临时线', points=[dict(col=1, row=1), dict(col=5, row=1)])),
        ))
        before_cells = deepcopy(editor.layout['cells'])
        before_ann = deepcopy(editor.layout['annotations'])
        before_marks = deepcopy(editor.layout['extensions']['map_marks'])
        biz_ref_before = layout_reference(editor.project, legacy=False)

        dg = build_raw_overlay(_make_inventory_state())['drawing_geometry']
        locked_res = editor.apply_command(
            dict(type='replace_drawing_geometry', base_revision=editor.layout['revision'], payload=dict(drawing_geometry=dg)),
            locked=['annotations'],
        )
        self.assertEqual(locked_res['issues'][0]['code'], 'LAYER_LOCKED')

        ok_res = editor.apply_command(
            dict(type='replace_drawing_geometry', base_revision=editor.layout['revision'], payload=dict(drawing_geometry=dg)),
        )
        self.assertTrue(ok_res['applied'])
        self.assertEqual(editor.layout['cells'], before_cells)
        self.assertEqual(editor.layout['annotations'], before_ann)
        self.assertEqual(editor.layout['extensions']['map_marks'], before_marks)
        self.assertEqual(layout_reference(editor.project, legacy=False)['content_hash'], biz_ref_before['content_hash'])

        # Roundtrip load_project check.
        reloaded = load_project(raw_json(editor.project))
        self.assertEqual(reloaded, editor.project)

        # Clear + undo + redo.
        editor.apply_command(dict(
            type='replace_drawing_geometry',
            base_revision=editor.layout['revision'],
            payload=dict(drawing_geometry=None),
        ))
        self.assertNotIn('drawing_geometry', editor.layout['extensions'])
        editor.history(redo=False)
        self.assertIn('drawing_geometry', editor.layout['extensions'])
        editor.history(redo=False)
        self.assertNotIn('drawing_geometry', editor.layout['extensions'])
        self.assertEqual(editor.layout['cells'], before_cells)

    def test_workspace_dispatch_end_to_end_and_security(self):
        root = Path(__file__).resolve().parents[1]
        ws = app.Workspace()
        wb_state = _make_inventory_state()
        ws.cad_workbench.state = deepcopy(wb_state)
        created_dir = root / 'projects/cad-raw-overlays' / wb_state['id']
        self.addCleanup(lambda: shutil.rmtree(created_dir, ignore_errors=True))

        # Paint a cell on the drawing board first.
        painted = ws.dispatch('command', dict(
            document_id=ws.document_id,
            command=dict(
                type='paint_terrain',
                base_revision=ws.editor.layout['revision'],
                payload=dict(cells=[dict(col=1, row=1)], terrain_id='T_WALL'),
            ),
        ))
        before_cells = deepcopy(painted['project']['layout']['cells'])
        # Export raw overlay.
        exported = ws.dispatch('cad-workbench/raw-overlay-export', dict(id=wb_state['id'], revision=wb_state['revision']))
        self.assertTrue(Path(exported['path']).is_file())

        # Apply raw overlay directly to board.
        applied = ws.dispatch('cad-workbench/apply-raw-overlay', dict(
            id=wb_state['id'],
            revision=wb_state['revision'],
            document_id=ws.document_id,
            base_revision=ws.editor.layout['revision'],
        ))
        self.assertEqual(applied['project']['layout']['cells'], before_cells)
        cell_1_1 = next(c for c in applied['project']['layout']['cells'] if c['col'] == 1 and c['row'] == 1)
        self.assertEqual(cell_1_1['terrain_id'], 'T_WALL')
        self.assertEqual(applied['project']['layout']['extensions']['drawing_geometry']['kind'], 'raw_dwg')

        # List saved overlays includes the exported overlay.
        listed = ws.dispatch('list-drawing-overlays', {})
        self.assertTrue(any(it['path'] == exported['rel_path'] for it in listed['overlays']))

        # Replace via saved_path and clear via replace-drawing-overlay.
        replaced = ws.dispatch('replace-drawing-overlay', dict(
            document_id=ws.document_id,
            base_revision=ws.editor.layout['revision'],
            saved_path=exported['rel_path'],
        ))
        self.assertEqual(replaced['overlay_summary']['layer_count'], 3)

        cleared = ws.dispatch('replace-drawing-overlay', dict(
            document_id=ws.document_id,
            base_revision=ws.editor.layout['revision'],
            clear=True,
        ))
        self.assertNotIn('drawing_geometry', cleared['project']['layout'].get('extensions') or {})

        # Path traversal rejection.
        with self.assertRaises(LayoutError) as err:
            ws.dispatch('replace-drawing-overlay', dict(
                document_id=ws.document_id,
                base_revision=ws.editor.layout['revision'],
                saved_path='../app.py',
            ))
        self.assertEqual(err.exception.issue['code'], 'INVALID_OVERLAY_PATH')

    def test_depot_real_inventory_smoke(self):
        root = Path(__file__).resolve().parents[1]
        inv_path = root / 'checks/示范车间中间清洗-20261126/交付-终版/实体清单-含已展开子图元.json'
        map_path = root / 'checks/示范车间中间清洗-20261126/交付-终版/映射规则.json'
        if not inv_path.is_file() or not map_path.is_file():
            self.skipTest('示范车间样例清单不存在')
        inv_raw = inv_path.read_bytes()
        mapping = json.loads(map_path.read_text(encoding='utf-8-sig'))
        mapping['inventory_sha256'] = _sha_bytes(inv_raw)
        wb_state = dict(
            format='CadWorkbench',
            version='0.1',
            id='wb-depot-smoke',
            revision=0,
            mode='inventory',
            reviews={},
            inventory_b64=base64.b64encode(inv_raw).decode('ascii'),
            mapping=mapping,
        )
        packet = build_raw_overlay(wb_state)
        self.assertGreaterEqual(packet['stats']['layer_count'], 80)
        self.assertGreater(packet['stats']['path_count'], 20000)
        self.assertLess(len(compact_json(packet)), 25_000_000)

    def test_block_expansion_vector_and_full_original_modes(self):
        import ezdxf
        import struct
        import sys
        scripts_dir = str((Path(__file__).resolve().parents[1] / 'skills/warehouse-map-import/scripts').resolve())
        if scripts_dir not in sys.path:
            sys.path.insert(0, scripts_dir)
        from cad_dxf_inventory import read_inventory

        with tempfile.TemporaryDirectory() as tmp:
            ev_dir = Path(tmp)
            dxf_path = ev_dir / 'blocks_sample.dxf'
            doc = ezdxf.new('R2018', units=4)
            for lname in ('股道', '转向架新增工艺装备', '文字标注', '隐藏层'):
                doc.layers.new(lname)
            doc.layers.get('隐藏层').off()

            track_blk = doc.blocks.new('TRACK_SEG')
            track_blk.add_line((0, 0), (8000, 0), dxfattribs={'layer': '0'})
            track_blk.add_line((0, 1435), (8000, 1435), dxfattribs={'layer': '0'})

            giant_blk = doc.blocks.new('GIANT_BOGIE')
            for i in range(350):
                giant_blk.add_line((i * 10, 0), (i * 10, 1200), dxfattribs={'layer': '0'})

            msp = doc.modelspace()
            msp.add_blockref('TRACK_SEG', (2000, 3000), dxfattribs={'layer': '股道'})
            msp.add_blockref('GIANT_BOGIE', (3000, 6000), dxfattribs={'layer': '转向架新增工艺装备'})
            msp.add_text('1股道', dxfattribs={'layer': '文字标注', 'height': 300}).set_placement((4000, 3500))
            msp.add_line((1000, 1000), (5000, 1000), dxfattribs={'layer': '隐藏层'})
            hatch = msp.add_hatch(dxfattribs={'layer': '股道'})
            hatch.paths.add_polyline_path([(11000, 2000), (14000, 2000), (14000, 4000), (11000, 4000)], is_closed=True)
            doc.saveas(dxf_path)

            inv = read_inventory(dxf_path, dxf_path, set(), set(), 1.0, set())
            inv_bytes = raw_json(inv)
            wb_state = dict(
                format='CadWorkbench',
                version='0.1',
                id='wb-blocks',
                revision=0,
                mode='inventory',
                reviews={},
                inventory_b64=base64.b64encode(inv_bytes).decode('ascii'),
                mapping=dict(
                    version='0.1',
                    name='blocks',
                    inventory_sha256=_sha_bytes(inv_bytes),
                    grid=dict(
                        origin_wcs=[0, 10000],
                        columns=20,
                        rows=10,
                        meters_per_unit=0.001,
                        basis='test',
                        independent_check=dict(source_ref='C1', drawing_units=1000, expected_m=1, tolerance_m=0.01),
                    ),
                    rules=[],
                ),
                source_import=dict(source_name='blocks_sample.dxf', source_sha256='c' * 64, evidence_path=str(ev_dir)),
            )

            vec_pkt = build_raw_overlay(wb_state, from_source_dxf=True, export_mode='vector_layers')
            vec_layers = {g['name']: g for g in vec_pkt['drawing_geometry']['fitting_layers']}
            self.assertIn('股道', vec_layers)
            self.assertIn('转向架新增工艺装备', vec_layers)
            self.assertIn('文字标注', vec_layers)
            self.assertNotIn('隐藏层', vec_layers)
            # TRACK_SEG (2 lines) + HATCH boundary (1 path) = 3 paths on 股道.
            self.assertEqual(len(vec_layers['股道']['paths']), 3)
            # Giant 350-line block capped to bbox outline + 40 longest paths = 41 paths.
            self.assertEqual(len(vec_layers['转向架新增工艺装备']['paths']), 41)

            full_pkt = build_raw_overlay(wb_state, from_source_dxf=True, export_mode='full_original')
            self.assertEqual(full_pkt['mode'], 'full_original')
            dg = full_pkt['drawing_geometry']
            self.assertEqual(dg['kind'], 'full_original')
            img = dg['image_overlay']
            self.assertEqual(img['mime'], 'image/png')
            self.assertTrue(img['data_url'].startswith('data:image/png;base64,'))
            png_raw = base64.b64decode(img['data_url'].split(',', 1)[1])
            self.assertEqual(png_raw[:8], b'\x89PNG\r\n\x1a\n')
            w_px, h_px = struct.unpack('>II', png_raw[16:24])
            self.assertEqual([w_px, h_px], img['pixel_size'])
            # Full original must render all 350+ segments without cap.
            self.assertGreaterEqual(img['rendered_segments'], 353)
            # Vector text points remain intact and toggleable.
            text_layers = {g['name']: g for g in dg['fitting_layers']}
            self.assertIn('文字标注', text_layers)
            self.assertEqual(text_layers['文字标注']['points'][0]['text'], '1股道')

    def test_cad_fitting_accepts_track_layer(self):
        from cad_fitting import build_fitting_project

        packet = dict(
            format='CadFittingLayers',
            version='0.1',
            source=dict(file_name='track.dwg', sha256='f' * 64),
            frame=dict(unit='m', x_axis='right', y_axis='down', extent_m=[20, 10]),
            calibration=dict(origin_wcs=[0, 10], meters_per_unit=0.001),
            layers=[
                dict(
                    id='track',
                    name='股道与轨道',
                    features=[
                        dict(
                            id='t1',
                            source_ref=dict(handle='10', layer='股道', instance_path=[]),
                            geometry=dict(type='line', points=[[1, 2], [18, 2]]),
                        )
                    ],
                )
            ],
        )
        proj = build_fitting_project(packet)
        fl = proj['layout']['extensions']['drawing_geometry']['fitting_layers']
        self.assertEqual([g['id'] for g in fl], ['track'])

    def test_full_original_normalize_editor_undo_and_business_hash(self):
        inv_state = _make_inventory_state()
        full_pkt = build_raw_overlay(inv_state, export_mode='full_original')
        dg, summary = normalize_overlay_payload(full_pkt, dict(columns=20, rows=10))
        self.assertEqual(dg['kind'], 'full_original')
        self.assertTrue(summary['has_image_overlay'])
        self.assertEqual(summary['pixel_size'], [400, 200])

        proj = new_project('完全原图复刻', 20, 10)
        editor = Editor(proj)
        editor.apply_command(dict(
            type='paint_terrain',
            base_revision=editor.layout['revision'],
            payload=dict(cells=[dict(col=2, row=2)], terrain_id='T_GROUND'),
        ))
        biz_before = layout_reference(editor.project, legacy=False)['content_hash']
        res = editor.apply_command(dict(
            type='replace_drawing_geometry',
            base_revision=editor.layout['revision'],
            payload=dict(drawing_geometry=dg),
        ))
        self.assertTrue(res['applied'])
        self.assertEqual(layout_reference(editor.project, legacy=False)['content_hash'], biz_before)
        reloaded = load_project(raw_json(editor.project))
        self.assertEqual(reloaded, editor.project)
        editor.history(redo=False)
        self.assertNotIn('drawing_geometry', editor.layout.get('extensions') or {})
        editor.history(redo=True)
        self.assertIn('image_overlay', editor.layout['extensions']['drawing_geometry'])

    def test_depot_real_dxf_vector_and_full_original_smoke(self):
        root = Path(__file__).resolve().parents[1]
        dxf_path = root / 'runtime/cad_sources/0f4ab064888849889e97b283dcb8ef1d/cad/cad-export.dxf'
        map_path = root / 'checks/示范车间中间清洗-20261126/交付-终版/映射规则.json'
        inv_path = root / 'checks/示范车间中间清洗-20261126/交付-终版/实体清单-含已展开子图元.json'
        if not (dxf_path.is_file() and map_path.is_file() and inv_path.is_file()):
            self.skipTest('示范车间真实 DXF 或清单不存在')
        inv_raw = inv_path.read_bytes()
        mapping = json.loads(map_path.read_text(encoding='utf-8-sig'))
        mapping['inventory_sha256'] = _sha_bytes(inv_raw)
        wb_state = dict(
            format='CadWorkbench',
            version='0.1',
            id='wb-depot-dxf',
            revision=0,
            mode='inventory',
            reviews={},
            inventory_b64=base64.b64encode(inv_raw).decode('ascii'),
            mapping=mapping,
            source_import=dict(
                source_name='示范车间DWG 中文输入.dwg',
                source_sha256='a' * 64,
                evidence_path=str(dxf_path.parent.parent),
            ),
        )
        vec_pkt = build_raw_overlay(wb_state, root=root, from_source_dxf=True, export_mode='vector_layers')
        vec_names = {g['name'] for g in vec_pkt['drawing_geometry']['fitting_layers']}
        for expected_layer in ('股道', '股道中心线', '轨道中心线', '设备工装', '转向架新增工艺装备', '检修坑'):
            self.assertIn(expected_layer, vec_names)

        full_pkt = build_raw_overlay(wb_state, root=root, from_source_dxf=True, export_mode='full_original')
        img = full_pkt['drawing_geometry']['image_overlay']
        self.assertGreater(img['rendered_layers'], 100)
        self.assertGreater(img['rendered_segments'], 500000)
        png_raw = base64.b64decode(img['data_url'].split(',', 1)[1])
        self.assertEqual(png_raw[:8], b'\x89PNG\r\n\x1a\n')
        self.assertLess(len(png_raw), 3_000_000)

    def test_safe_expand_layers_selects_track_and_skips_giant(self):
        import ezdxf
        from tools.cad_source_extract import safe_expand_layers

        with tempfile.TemporaryDirectory() as tmp:
            dxf_path = Path(tmp) / 'auto_expand.dxf'
            doc = ezdxf.new('R2018', units=4)
            for lname in ('股道', '转向架新增工艺装备', '巨型总成'):
                doc.layers.new(lname)

            track_blk = doc.blocks.new('TRACK_BLOCK')
            track_blk.add_line((0, 0), (5000, 0), dxfattribs={'layer': '0'})
            track_blk.add_line((0, 1435), (5000, 1435), dxfattribs={'layer': '0'})

            equip_blk = doc.blocks.new('BOGIE_BLOCK')
            equip_blk.add_lwpolyline([(0, 0), (1000, 0), (1000, 800), (0, 800)], close=True, dxfattribs={'layer': '0'})

            giant_blk = doc.blocks.new('GIANT_ASM')
            for i in range(350):
                giant_blk.add_line((i * 5, 0), (i * 5, 500), dxfattribs={'layer': '0'})

            msp = doc.modelspace()
            msp.add_blockref('TRACK_BLOCK', (0, 0), dxfattribs={'layer': '股道'})
            msp.add_blockref('BOGIE_BLOCK', (1000, 2000), dxfattribs={'layer': '转向架新增工艺装备'})
            msp.add_blockref('GIANT_ASM', (0, 4000), dxfattribs={'layer': '巨型总成'})
            doc.saveas(dxf_path)

            expand = safe_expand_layers(dxf_path)
            self.assertIn('股道', expand)
            self.assertIn('转向架新增工艺装备', expand)
            self.assertNotIn('巨型总成', expand)

    def test_board_cad_calibration_and_generate_board_raw_overlay(self):
        import ezdxf
        from cad_raw_overlay import board_cad_calibration, board_cad_calibration_summary

        with tempfile.TemporaryDirectory() as tmp:
            tmp_root = Path(tmp)
            src_hash = hashlib.sha256(b'synthetic-dwg-board-cal-bytes').hexdigest()
            cad_dir = tmp_root / 'runtime/cad_sources/sample01/cad'
            cad_dir.mkdir(parents=True)
            dxf_path = cad_dir / 'cad-export.dxf'

            doc = ezdxf.new('R2018', units=4)
            doc.layers.new('股道')
            blk = doc.blocks.new('TRACK_B')
            blk.add_line((0, 0), (12000, 0), dxfattribs={'layer': '0'})
            doc.modelspace().add_blockref('TRACK_B', (360000, -370000), dxfattribs={'layer': '股道'})
            doc.modelspace().add_line((352000, -362000), (380000, -362000), dxfattribs={'layer': '股道'})
            doc.saveas(dxf_path)
            (tmp_root / 'runtime/cad_sources/sample01/实体清单.json').write_text(
                json.dumps(dict(source=dict(file_name='sample_board.dwg', sha256=src_hash)), ensure_ascii=False),
                encoding='utf-8',
            )

            proj = new_project('厂房复刻工程', 40, 25)
            proj['layout'].setdefault('extensions', {})['cad_fitting'] = dict(
                format='CadFittingProject',
                version='0.2.0',
                source=dict(file_name='sample_board.dwg', sha256=src_hash),
                calibration=dict(origin_wcs=[350000, -360000], meters_per_unit=0.001, basis='test-cal'),
            )
            cal = board_cad_calibration(proj, root=tmp_root)
            self.assertIsNotNone(cal)
            self.assertEqual(cal['columns'], 40.0)
            self.assertEqual(cal['rows'], 25.0)
            self.assertEqual(cal['origin_wcs'], [350000.0, -360000.0])
            summary = board_cad_calibration_summary(proj, root=tmp_root)
            self.assertTrue(summary['available'])
            self.assertNotIn('dxf_path', summary)

            prev_root = app.ROOT
            ws = app.Workspace()
            app.ROOT = tmp_root
            ws.cad_workbench.root = tmp_root
            try:
                loaded = ws.dispatch('open', dict(document_id=ws.document_id, content=json.dumps(proj, ensure_ascii=False)))
                self.assertTrue(loaded['board_dxf_overlay']['available'])
                biz_before = layout_reference(ws.editor.project, legacy=False)['content_hash']

                # Test full_original mode
                res_full = ws.dispatch('generate-board-raw-overlay', dict(
                    document_id=ws.document_id,
                    base_revision=ws.editor.layout['revision'],
                    export_mode='full_original',
                ))
                dg_full = res_full['project']['layout']['extensions']['drawing_geometry']
                self.assertEqual(dg_full['kind'], 'full_original')
                self.assertEqual(dg_full['overlay_meta']['frame']['extent_m'], [40.0, 25.0])
                self.assertEqual(dg_full['image_overlay']['bounds_m'], [0.0, 0.0, 40.0, 25.0])
                self.assertEqual(layout_reference(ws.editor.project, legacy=False)['content_hash'], biz_before)

                # Test vector_layers mode
                res_vec = ws.dispatch('generate-board-raw-overlay', dict(
                    document_id=ws.document_id,
                    base_revision=ws.editor.layout['revision'],
                    export_mode='vector_layers',
                ))
                dg_vec = res_vec['project']['layout']['extensions']['drawing_geometry']
                self.assertEqual(dg_vec['kind'], 'raw_dwg')
                layers_by_name = {g['name']: g for g in dg_vec['fitting_layers']}
                self.assertIn('股道', layers_by_name)
                self.assertGreaterEqual(len(layers_by_name['股道']['paths']), 2)

                # Lock enforcement on annotations channel
                with self.assertRaises(LayoutError) as locked_err:
                    ws.dispatch('generate-board-raw-overlay', dict(
                        document_id=ws.document_id,
                        base_revision=ws.editor.layout['revision'],
                        export_mode='full_original',
                        locked=['annotations'],
                    ))
                self.assertEqual(locked_err.exception.issue['code'], 'LAYER_LOCKED')

                # Undo restores previous full_original overlay
                undone = ws.dispatch('undo', dict(document_id=ws.document_id))
                self.assertEqual(undone['project']['layout']['extensions']['drawing_geometry']['kind'], 'full_original')
            finally:
                app.ROOT = prev_root

    def test_workbench_apply_raw_overlay_auto_aligns_to_open_board_calibration(self):
        import ezdxf

        with tempfile.TemporaryDirectory() as tmp:
            tmp_root = Path(tmp)
            src_hash = hashlib.sha256(b'auto-align-dwg-bytes').hexdigest()
            cad_dir = tmp_root / 'runtime/cad_sources/sample02/cad'
            cad_dir.mkdir(parents=True)
            dxf_path = cad_dir / 'cad-export.dxf'

            doc = ezdxf.new('R2018', units=4)
            doc.layers.new('股道')
            doc.modelspace().add_line((355000, -365000), (385000, -365000), dxfattribs={'layer': '股道'})
            doc.saveas(dxf_path)
            (tmp_root / 'runtime/cad_sources/sample02/实体清单.json').write_text(
                json.dumps(dict(source=dict(file_name='align_test.dwg', sha256=src_hash)), ensure_ascii=False),
                encoding='utf-8',
            )

            # Open board uses 40x25 @ [350000, -360000]
            board_proj = new_project('对齐目标板', 40, 25)
            board_proj['layout'].setdefault('extensions', {})['cad_fitting'] = dict(
                format='CadFittingProject',
                version='0.2.0',
                source=dict(file_name='align_test.dwg', sha256=src_hash),
                calibration=dict(origin_wcs=[350000, -360000], meters_per_unit=0.001, basis='board-cal'),
            )

            # Workbench uses a different shifted frame: 20x10 @ [377000, -379000]
            inv = dict(
                version='0.1',
                source=dict(file_name='align_test.dwg', sha256=src_hash),
                capture=dict(coverage='filtered'),
                layers=[],
                entities=[],
            )
            inv_raw = raw_json(inv)
            wb_state = dict(
                format='CadWorkbench',
                version='0.1',
                id='wb-align',
                revision=0,
                mode='inventory',
                reviews={},
                inventory_b64=base64.b64encode(inv_raw).decode('ascii'),
                mapping=dict(
                    version='0.1',
                    name='wb-shifted',
                    inventory_sha256=_sha_bytes(inv_raw),
                    grid=dict(origin_wcs=[377000, -379000], columns=20, rows=10, meters_per_unit=0.001, basis='wb-cal'),
                    rules=[],
                ),
            )

            prev_root = app.ROOT
            ws = app.Workspace()
            app.ROOT = tmp_root
            ws.cad_workbench.root = tmp_root
            try:
                ws.dispatch('open', dict(document_id=ws.document_id, content=json.dumps(board_proj, ensure_ascii=False)))
                ws.cad_workbench.state = wb_state
                applied = ws.dispatch('cad-workbench/apply-raw-overlay', dict(
                    id='wb-align',
                    revision=0,
                    document_id=ws.document_id,
                    base_revision=ws.editor.layout['revision'],
                    export_mode='vector_layers',
                    from_source_dxf=True,
                ))
                self.assertTrue(applied['aligned_to_board'])
                self.assertFalse(applied['overlay_summary']['size_mismatch'])
                dg = applied['project']['layout']['extensions']['drawing_geometry']
                self.assertEqual(dg['overlay_meta']['frame']['extent_m'], [40.0, 25.0])
                self.assertEqual(dg['overlay_meta']['calibration']['origin_wcs'], [350000.0, -360000.0])
                track = next(g for g in dg['fitting_layers'] if g['name'] == '股道')
                # (355000 - 350000) * 0.001 = 5.0m, (-360000 - -365000) * 0.001 = 5.0m
                self.assertEqual(track['paths'][0]['points'], [[5.0, 5.0], [35.0, 5.0]])
            finally:
                app.ROOT = prev_root

    def test_depot_v2_board_calibration_matches_400x205_readonly(self):
        from cad_raw_overlay import board_cad_calibration

        root = Path(__file__).resolve().parents[1]
        v2_path = root / 'projects/示范车间-通道带修正版V2.json'
        if not v2_path.is_file():
            self.skipTest('示范车间-通道带修正版V2.json 不存在')
        proj = json.loads(v2_path.read_text(encoding='utf-8-sig'))
        cal = board_cad_calibration(proj, root=root)
        self.assertIsNotNone(cal)
        self.assertEqual((cal['columns'], cal['rows']), (400.0, 205.0))
        self.assertEqual(cal['origin_wcs'], [350000.0, -360000.0])
        self.assertEqual(cal['meters_per_unit'], 0.001)
        self.assertTrue(cal['dxf_path'].is_file())

    def test_replace_overlay_realigns_shifted_origin_same_sha(self):
        same_sha = 'd' * 64
        other_sha = 'e' * 64
        board_proj = new_project('对齐板', 400, 205)
        board_proj['layout'].setdefault('extensions', {})['cad_fitting'] = dict(
            format='CadFittingProject',
            version='0.2.0',
            source=dict(file_name='plant.dwg', sha256=same_sha),
            calibration=dict(origin_wcs=[350000, -360000], meters_per_unit=0.001, basis='board'),
        )
        png_1x1 = 'data:image/png;base64,iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mP8/x8AAwMCAO+ip1sAAAAASUVORK5CYII='

        def make_pkt(sha_val):
            return dict(
                format='CadRawOverlay',
                version='0.1',
                mode='full_original',
                overlay_id='ov-' + sha_val[:6],
                source=dict(file_name='plant.dwg', sha256=sha_val),
                source_name='plant.dwg',
                frame=dict(unit='m', x_axis='right', y_axis='down', extent_m=[355, 155]),
                calibration=dict(origin_wcs=[377000, -379000], meters_per_unit=0.001),
                drawing_geometry=dict(
                    version='1',
                    kind='full_original',
                    walls=[],
                    aisle_edges=[],
                    routes=[],
                    column_candidates=[],
                    labels=[],
                    image_overlay=dict(
                        mime='image/png',
                        data_url=png_1x1,
                        bounds_m=[0.0, 0.0, 355.0, 155.0],
                        pixel_size=[10, 10],
                        px_per_m=10,
                    ),
                    fitting_layers=[
                        dict(
                            id='raw:股道',
                            name='股道',
                            source_layer='股道',
                            color='#0055aa',
                            paths=[dict(id='p1', points=[[10.0, 1.0], [20.0, 1.0]])],
                            points=[dict(id='t1', at=[15.0, 2.0], text='G1')],
                        )
                    ],
                ),
            )

        with tempfile.TemporaryDirectory() as tmp:
            tmp_root = Path(tmp)
            prev_root = app.ROOT
            ws = app.Workspace()
            app.ROOT = tmp_root
            try:
                ws.dispatch('open', dict(document_id=ws.document_id, content=json.dumps(board_proj, ensure_ascii=False)))
                replaced = ws.dispatch('replace-drawing-overlay', dict(
                    document_id=ws.document_id,
                    base_revision=ws.editor.layout['revision'],
                    payload=make_pkt(same_sha),
                ))
                self.assertEqual(replaced['overlay_summary']['realigned']['shift_m'], [27.0, 19.0])
                self.assertFalse(replaced['overlay_summary']['size_mismatch'])
                dg = replaced['project']['layout']['extensions']['drawing_geometry']
                self.assertEqual(dg['image_overlay']['bounds_m'], [27.0, 19.0, 355.0, 155.0])
                self.assertEqual(dg['fitting_layers'][0]['paths'][0]['points'], [[37.0, 20.0], [47.0, 20.0]])
                self.assertEqual(dg['fitting_layers'][0]['points'][0]['at'], [42.0, 21.0])

                # Different sha256 must NOT be shifted.
                other = ws.dispatch('replace-drawing-overlay', dict(
                    document_id=ws.document_id,
                    base_revision=ws.editor.layout['revision'],
                    payload=make_pkt(other_sha),
                ))
                self.assertNotIn('realigned', other['overlay_summary'])
                self.assertTrue(other['overlay_summary']['size_mismatch'])
                self.assertEqual(other['project']['layout']['extensions']['drawing_geometry']['image_overlay']['bounds_m'], [0.0, 0.0, 355.0, 155.0])
            finally:
                app.ROOT = prev_root


if __name__ == '__main__':
    unittest.main()
