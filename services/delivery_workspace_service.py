"""DeliveryWorkspace core service: presets, source loading, preprocessing, drafts, and snapshot store."""
from __future__ import annotations

from copy import deepcopy
import json
from pathlib import Path
import re
import tempfile
from typing import Any

from delivery_input.bom_parser import parse_bom
from delivery_input.compiler import compile_inputs
from delivery_input.mapping import (
    REQUIRED_TOP_LEVEL,
    MappingError,
    load_mapping,
    parse_mapping,
    validate_against_sources,
)
from delivery_input.mapping_assist import build_mapping_assist
from delivery_input.plan_parser import parse_plan
from delivery_input.preprocessor import load_template_rules, preprocess_loaded
from delivery_input.xlsx import sha256_file
from services.delivery_compiler import (
    DeliveryApiError,
    DeliveryCompilerMixin,
    _count,
    _now,
    _safe_draft_name,
)
from services.delivery_demo import (
    ARCHIVE_MAP_PREFIXES,
    ARCHIVE_MAP_SUBDIRS,
    DEFAULT_ROUTING_MODE,
    DRAFT_DIR,
    DRAFT_SUFFIX,
    DRAFT_VERSION,
    MAX_DRAFT_CHARS,
    MAX_NAMES_PER_PROJECT,
    MAX_SOURCE_BYTES,
    OVERRIDE_KEYS,
    SOURCE_MODES,
    VERSION,
    _write_demo_workbook,
    demo_bom_sheet,
    demo_defaults,
    demo_mapping_payload,
    demo_plan_sheet,
)
from services.plant_map_overlay_service import (
    POINT_KINDS,
    MapOverlayError,
    cached_map_call,
    compute_map_route,
)


class DeliveryWorkspaceService(DeliveryCompilerMixin):
    """Delivery workbench with a portable embedded history store."""

    def __init__(self, root: Path):
        self.root = Path(root)
        self._local_store = None
        self.drafts_dir = self.root / DRAFT_DIR
        self.plan = None
        self.bom = None
        self.mapping = None
        self.assist = None
        self.compiled = None
        self.preprocessed: dict[str, Any] | None = None
        self.mode = None
        self.sources: dict[str, Any] = {}
        self.snapshots: dict[str, dict[str, Any]] = {}
        self.demo_dir: Path | None = None
        self._map_file_cache: dict[str, tuple[int, int, bytes, dict[str, Any] | None]] = {}
        self._map_projects_cache: list[dict] | None = None
        self._drafts_summary_cache: tuple[int, tuple[str, ...], list[dict[str, Any]]] | None = None
        self._snapshots_summary_cache: tuple[int, tuple[str, ...], list[dict[str, Any]]] | None = None
        self.daily_planning = None

    def _facade_attr(self, name: str, default: Any) -> Any:
        return globals().get(name, default)

    @property
    def local_store(self):
        if self._local_store is None:
            from persistence.local_store import LocalStore, DurableMapping
            self._local_store = LocalStore(self.root)
            previous = self.snapshots
            self.snapshots = DurableMapping(self._local_store, 'delivery_snapshots')
            for key, value in previous.items():
                self.snapshots[key] = value
        return self._local_store

    # ------------------------------------------------------------------ #
    # read-only discovery
    # ------------------------------------------------------------------ #
    def _detect_real_sources(self) -> dict[str, Any]:
        from persistence.workbook_repo import sources
        files = sources(self.local_store)
        result = {}
        for kind in ('plan','bom'):
            row = next((r for r in files if r['kind']==kind),None)
            result[kind] = dict(path='dbfile:'+row['id'] if row else None,exists=bool(row),sha256_expected=row['id'] if row else None)
        result['mapping'] = dict(path=None,exists=False)
        return result

    def _parse_map_project_entry(self, path: Path, display_path=None) -> dict[str, Any] | None:
        try:
            text = path.read_text(encoding='utf-8-sig')
        except OSError:
            return None
        try:
            payload = json.loads(text)
        except ValueError:
            return None
        layout = payload.get('layout') if isinstance(payload, dict) else None
        if not isinstance(layout, dict):
            return None
        workstations, access_points, points = [], [], []
        for mark in layout.get('annotations') or []:
            if not isinstance(mark, dict):
                continue
            # A map annotation stores its label in ``text``; older
            # exports also carry ``name``.  Accept either, never invent.
            raw_name = mark.get('text') or mark.get('name')
            if not raw_name:
                continue
            name = str(raw_name).strip()
            if not name:
                continue
            kind = str(mark.get('kind') or '')
            if kind == 'workstation' and name not in workstations:
                workstations.append(name)
            elif kind == 'access_point' and name not in access_points:
                access_points.append(name)
            anchor = mark.get('anchor')
            if kind in POINT_KINDS and isinstance(anchor, dict):
                col, row = anchor.get('col'), anchor.get('row')
                if (isinstance(col, int) and not isinstance(col, bool)
                        and isinstance(row, int) and not isinstance(row, bool)):
                    points.append({
                        'id': str(mark.get('id') or name),
                        'kind': kind,
                        'name': name,
                        'col': col,
                        'row': row,
                    })
        zones = []
        for zone in layout.get('zones') or []:
            if isinstance(zone, dict):
                raw_name = zone.get('name') or zone.get('text')
                if not raw_name:
                    continue
                name = str(raw_name).strip()
                if name and name not in zones:
                    zones.append(name)
        rel_path = display_path or str(path.relative_to(self.root)).replace('\\', '/')
        category = self._classify_map_project(rel_path)
        max_names = self._facade_attr('MAX_NAMES_PER_PROJECT', MAX_NAMES_PER_PROJECT)
        return {
            'path': rel_path,
            'name': str(layout.get('name') or payload.get('name') or path.name),
            'category': category,
            'workstations': workstations[:max_names],
            'access_points': access_points[:max_names],
            'zones': zones[:max_names],
            'points': points[:max_names * 2],
        }

    @staticmethod
    def _merged_cand_entry(cand_map: Any, primary_key: str, secondary_key: str) -> dict[str, Any]:
        if not isinstance(cand_map, dict):
            return {}
        sec = cand_map.get(secondary_key) if secondary_key else None
        pri = cand_map.get(primary_key) if primary_key else None
        out: dict[str, Any] = {}
        if isinstance(sec, dict):
            out.update(sec)
        if isinstance(pri, dict):
            out.update(pri)
        return out

    @staticmethod
    def _classify_map_project(rel_path: str) -> str:
        """Separate active workspace layouts from historical acceptance/test artifacts."""
        parts = Path(rel_path).parts
        # Expected shape: ('projects', ..., '<filename>.json')
        subparts = parts[1:-1] if len(parts) > 2 else ()
        fname = parts[-1] if parts else ''
        if any(
            sub in ARCHIVE_MAP_SUBDIRS or re.match(r'^(?:s5|r3)-\d{8}-', sub, re.IGNORECASE)
            for sub in subparts
        ):
            return 'archive'
        if any(fname.startswith(prefix) for prefix in ARCHIVE_MAP_PREFIXES):
            return 'archive'
        return 'workspace'

    def _scan_map_projects(self) -> list[dict[str, Any]]:
        """Read-only map catalogue; caches immutable content-hash entries to avoid re-reading 5.5 MB blobs."""
        from persistence.map_repo import list_maps
        from services.plant_map_overlay_service import resolve_map_path
        if not hasattr(self, '_map_catalogue_cache'):
            self._map_catalogue_cache: dict[str, dict[str, Any] | None] = {}
        entries = []
        for item in list_maps(self.local_store):
            cache_key = f"{item['id']}:{item['path']}"
            if cache_key in self._map_catalogue_cache:
                base_entry = self._map_catalogue_cache[cache_key]
            else:
                base_entry = self._parse_map_project_entry(
                    resolve_map_path(item['path'], self.root, store=self.local_store),
                    item['path'],
                )
                self._map_catalogue_cache[cache_key] = deepcopy(base_entry) if base_entry else None
            if base_entry:
                entry = deepcopy(base_entry)
                entry['name'] += ' · v' + str(item['version'])
                entries.append(entry)
        return entries

    def _list_drafts(self) -> list[dict[str, Any]]:
        rev = self.local_store.revision()
        keys = tuple(self.local_store.document_keys('delivery_drafts'))
        cached = self._drafts_summary_cache
        if cached is not None and cached[0] == rev and cached[1] == keys:
            return deepcopy(cached[2])
        items: list[dict[str, Any]] = []
        for name in keys:
            payload = self.local_store.get_document('delivery_drafts', name)
            state = payload.get('state') if isinstance(payload.get('state'), dict) else {}
            items.append({'draft_name': name, 'saved_at': payload.get('saved_at'), 'readable': True,
                          'draft_kind': state.get('draft_kind'), 'plan_date': state.get('plan_date'),
                          'size_bytes': len(json.dumps(payload, ensure_ascii=False).encode('utf-8'))})
        self._drafts_summary_cache = (rev, keys, items)
        return deepcopy(items)

    def _default_map_path(self, map_projects: list[dict[str, Any]]) -> str | None:
        # Keep empty drafts visible, but never prefer one over a routable layout.
        workspace = [p for p in map_projects if p.get('category') != 'archive' and p.get('points')]
        for item in workspace:
            if '/最终版（真的）/' in item.get('path', ''):
                return item['path']
        for item in workspace:
            aps = item.get('access_points') or []
            if '物料库-发料接入点' in aps and '运输车辆待命点-AGV' in aps:
                return item['path']
        for item in workspace:
            if '物料库-发料接入点' in (item.get('access_points') or []):
                return item['path']
        return workspace[0]['path'] if workspace else None

    def _scan_local_xlsx(self) -> dict[str, list[dict[str, Any]]]:
        from persistence.workbook_repo import sources
        return {kind+'_files':[dict(name=r['name'],group='资料库',path='dbfile:'+r['id'])
                              for r in sources(self.local_store) if r['kind']==kind] for kind in ('plan','bom')}

    def pick_file(self, data: dict[str, Any]) -> dict[str, Any]:
        """Degrade safely on HTTP worker threads unless native picker is explicitly enabled."""
        import os
        if os.environ.get('LOGISTICS_ENABLE_TK_PICKER') != '1':
            return {
                'supported': False,
                'cancelled': False,
                'path': None,
                'message': 'Web 服务默认使用网页上传或资料库下拉选择，避免阻塞后台服务线程。',
            }
        kind = str(data.get('kind') or 'plan').strip().lower()
        title = '选择 BOM 清单 (.xlsx)' if kind == 'bom' else '选择生产计划 (.xlsx)'
        try:
            import tkinter as tk
            from tkinter import filedialog
            root = tk.Tk()
            try:
                root.withdraw()
                root.attributes('-topmost', True)
                initial_dir = self.root / '系统输入'
                if not initial_dir.is_dir():
                    initial_dir = self.root
                chosen = filedialog.askopenfilename(
                    parent=root,
                    title=title,
                    initialdir=str(initial_dir),
                    filetypes=[('Excel 文件', '*.xlsx')],
                )
            finally:
                root.destroy()
        except Exception:
            return {
                'supported': False,
                'cancelled': False,
                'path': None,
                'message': '当前环境不支持系统文件窗口，请使用快捷下拉或手动填写路径。',
            }
        if not chosen:
            return {'supported': True, 'cancelled': True, 'path': None}
        return {'supported': True, 'cancelled': False, 'path': str(Path(chosen))}

    def presets(self) -> dict[str, Any]:
        real = self._detect_real_sources()
        map_projects = self._scan_map_projects()
        rules = load_template_rules()
        return {
            'version': VERSION,
            'defaults': {
                'source_mode': 'real' if (real['plan']['exists'] and real['bom']['exists']) else 'builtin_demo',
                'real_sources': real,
                'mapping_path': real['mapping']['path'],
                'draft_name': '配送试点草稿',
                'synthetic_overlay': demo_defaults(),
                'draft_dir': str(DRAFT_DIR).replace('\\', '/'),
                'default_map_path': self._default_map_path(map_projects),
                'default_routing_mode': DEFAULT_ROUTING_MODE,
                'depot_field_preset': deepcopy(rules.get('depot_field_preset') or {}),
                'zone_dropoff_rules': deepcopy(rules.get('zone_dropoff_rules') or {}),
                'material_tiers': deepcopy(rules.get('material_tiers') or {}),
            },
            'drafts': self._list_drafts(),
            'local_sources': self._scan_local_xlsx(),
            'map_projects': map_projects,
            'workflow': [
                '第 1 步：载入计划与 BOM（或内置演示样例 / 恢复草稿），原始文件只读。',
                '第 2 步：选择案例与单日，核对双向差异报警并应用到当前视图，可保存处理进度（草稿 JSON）。',
                '第 3 步：选择示范车间最终地图与严格已铺地面通道，配置多车型车队与 5 区接驳点并算距。',
                '第 4 步：缺项清零后生成 1:1 小时级求解快照，再打开厂内求解与回放（快照保存在本机数据目录，原始资料不变）。',
            ],
        }

    # ------------------------------------------------------------------ #
    # loading
    # ------------------------------------------------------------------ #
    def _resolve_source_path(self, raw: Any, where: str, suffixes: tuple[str, ...]) -> Path:
        if raw is None or raw == '':
            raise DeliveryApiError('MISSING_FIELD', f'{where} 必填')
        if not isinstance(raw, str):
            raise DeliveryApiError('BAD_FIELD', f'{where} 必须是路径字符串')
        if raw.startswith('dbfile:') and '.xlsx' in suffixes:
            return self.local_store.archived_path(raw[7:])
        path = Path(raw)
        if not path.is_absolute():
            path = self.root / path
        try:
            path = path.resolve()
        except OSError as exc:
            raise DeliveryApiError('SOURCE_NOT_FOUND', f'{where} 路径无法解析：{exc}') from exc
        if path.suffix.lower() not in suffixes:
            raise DeliveryApiError('SOURCE_TYPE_INVALID',
                                   f'{where} 只支持 {" / ".join(suffixes)}：{path.name}')
        if not path.is_file():
            raise DeliveryApiError('SOURCE_NOT_FOUND', f'{where} 文件不存在：{path}')
        if path.stat().st_size > self._facade_attr('MAX_SOURCE_BYTES', MAX_SOURCE_BYTES):
            raise DeliveryApiError('SOURCE_TOO_LARGE', f'{where} 文件过大：{path.name}')
        return path

    def _build_demo(self) -> tuple[Path, Path, Path]:
        if self.demo_dir is None or not self.demo_dir.is_dir():
            self.demo_dir = Path(tempfile.mkdtemp(prefix='delivery-demo-'))
        plan_path = self.demo_dir / '内置演示_01车计划.xlsx'
        bom_path = self.demo_dir / '内置演示_BOM.xlsx'
        mapping_path = self.demo_dir / '内置演示_mapping.json'
        _write_demo_workbook(plan_path, [demo_plan_sheet()])
        _write_demo_workbook(bom_path, [demo_bom_sheet()])
        mapping_path.write_text(json.dumps(demo_mapping_payload(), ensure_ascii=False, indent=2),
                                encoding='utf-8-sig')
        return (plan_path, bom_path, mapping_path)

    def _parse(self, plan_path: Path, bom_path: Path, mapping_path: Path) -> None:
        try:
            mapping = load_mapping(mapping_path)
        except MappingError as exc:
            raise DeliveryApiError(exc.code, f'映射文件不可用：{exc}') from exc
        try:
            plan = parse_plan(plan_path, [entry['sheet'] for entry in mapping.plan_sheets])
        except (OSError, ValueError, KeyError) as exc:
            raise DeliveryApiError('PLAN_PARSE_FAILED', f'计划表解析失败：{exc}') from exc
        if not plan['sheets']:
            raise DeliveryApiError('PLAN_SHEET_MISSING',
                                   '映射登记的日计划工作表在文件中不存在：'
                                   + ', '.join(entry['sheet'] for entry in mapping.plan_sheets))
        try:
            bom = parse_bom(bom_path, mapping.bom_sheets)
        except (OSError, ValueError, KeyError) as exc:
            raise DeliveryApiError('BOM_PARSE_FAILED', f'BOM 解析失败：{exc}') from exc
        if not any(not entry.get('skipped') for entry in bom['sheets']):
            raise DeliveryApiError('BOM_SHEET_MISSING',
                                   '映射登记的 BOM 工作表未解析出任何节点：' + ', '.join(mapping.bom_sheets))
        self.plan, self.bom, self.mapping = plan, bom, mapping
        self.assist = build_mapping_assist(plan, bom, mapping)
        self.compiled = compile_inputs(plan, bom, mapping)
        self.preprocessed = None
        self.sources = {
            'plan': {'path': str(plan_path), 'sha256': plan['sha256'], 'unchanged': plan['source_unchanged']},
            'bom': {'path': str(bom_path), 'sha256': bom['sha256'], 'unchanged': bom['source_unchanged']},
            'mapping': {'path': str(mapping_path), 'sha256': sha256_file(mapping_path),
                        'version': mapping.raw.get('mapping_version')},
        }

    def _parse_with_preprocess(
        self,
        plan_path: Path,
        bom_path: Path,
        *,
        bom_sheet: str | None = None,
        car_formation: dict | None = None,
        mapping_override: dict | None = None,
        reconciliation_resolutions: dict | None = None,
        source_json_path: Path | None = None,
    ) -> dict[str, Any]:
        """Parse plan + BOM directly and run deterministic fixed-template preprocessing on load."""
        try:
            plan = parse_plan(plan_path)
        except (OSError, ValueError, KeyError) as exc:
            raise DeliveryApiError('PLAN_PARSE_FAILED', f'计划表解析失败：{exc}') from exc
        if not plan['sheets']:
            raise DeliveryApiError('PLAN_SHEET_MISSING', '计划表未解析出任何有效日计划工作表')
        try:
            bom = parse_bom(bom_path)
        except (OSError, ValueError, KeyError) as exc:
            raise DeliveryApiError('BOM_PARSE_FAILED', f'BOM 解析失败：{exc}') from exc
        if not any(not entry.get('skipped') for entry in bom['sheets']):
            raise DeliveryApiError('BOM_SHEET_MISSING', 'BOM 文件未解析出任何有效工作表')
        try:
            result = preprocess_loaded(
                plan,
                bom,
                bom_sheet_name=bom_sheet,
                car_formation=car_formation,
                reconciliation_resolutions=reconciliation_resolutions,
            )
            mapping_raw = mapping_override if isinstance(mapping_override, dict) else result['generated_mapping']
            mapping = parse_mapping(deepcopy(mapping_raw))
        except (MappingError, ValueError, KeyError) as exc:
            raise DeliveryApiError('PREPROCESS_FAILED', f'固定模板预处理失败：{exc}') from exc

        self.plan, self.bom, self.mapping = plan, bom, mapping
        self.assist = build_mapping_assist(plan, bom, mapping)
        self.compiled = compile_inputs(plan, bom, mapping)
        self.preprocessed = result
        self.sources = {
            'plan': {'path': str(plan_path), 'sha256': plan['sha256'], 'unchanged': plan['source_unchanged']},
            'bom': {'path': str(bom_path), 'sha256': bom['sha256'], 'unchanged': bom['source_unchanged']},
            'mapping': {
                'path': str(source_json_path) if source_json_path else '(内置固定模板中间处理)',
                'sha256': sha256_file(source_json_path) if source_json_path else None,
                'version': mapping.raw.get('mapping_version'),
            },
        }
        return result

    def load(self, data: dict[str, Any]) -> dict[str, Any]:
        if data.get('draft_name'):
            return self._restore_draft(data['draft_name'])
        mode = data.get('source_mode') or 'builtin_demo'
        if mode not in SOURCE_MODES:
            raise DeliveryApiError('SOURCE_MODE_INVALID', f'source_mode 只支持 {SOURCE_MODES}')
        auto_preprocess = data.get('auto_preprocess', mode=='real' and not data.get('mapping_path'))
        if not isinstance(auto_preprocess, bool):
            raise DeliveryApiError('BAD_FIELD', 'auto_preprocess 必须是布尔值')
        bom_sheet = data.get('bom_sheet')
        if bom_sheet == '':
            bom_sheet = None
        if bom_sheet is not None and not isinstance(bom_sheet, str):
            raise DeliveryApiError('BAD_FIELD', 'bom_sheet 必须是字符串或 null')
        car_formation = data.get('car_formation')
        if car_formation is not None and not isinstance(car_formation, dict):
            raise DeliveryApiError('BAD_FIELD', 'car_formation 必须是对象或 null')
        resolutions = data.get('reconciliation_resolutions')
        if resolutions is not None and not isinstance(resolutions, dict):
            raise DeliveryApiError('BAD_FIELD', 'reconciliation_resolutions 必须是对象或 null')

        real = self._detect_real_sources()

        if mode == 'preprocessed_json':
            raw_payload = data.get('preprocessed_payload')
            raw_path = data.get('preprocessed_path')
            source_json_path: Path | None = None
            if isinstance(raw_payload, dict):
                pre_obj = raw_payload
            elif raw_path:
                source_json_path = self._resolve_source_path(raw_path, 'preprocessed_path', ('.json',))
                try:
                    pre_obj = json.loads(source_json_path.read_text(encoding='utf-8-sig'))
                except (OSError, ValueError) as exc:
                    raise DeliveryApiError('PREPROCESSED_JSON_INVALID', f'标准中间 JSON 读取失败：{exc}') from exc
            else:
                raise DeliveryApiError('MISSING_FIELD', '请选择标准中间 JSON 文件或填写 preprocessed_path')

            if not isinstance(pre_obj, dict) or not isinstance(pre_obj.get('generated_mapping'), dict):
                raise DeliveryApiError(
                    'PREPROCESSED_JSON_INVALID',
                    '标准中间 JSON 格式不正确（缺少 generated_mapping 对象）',
                )
            src_files = pre_obj.get('source_files') if isinstance(pre_obj.get('source_files'), dict) else {}
            plan_candidate = data.get('plan_path') or src_files.get('plan_path') or (
                real['plan']['path'] if real['plan']['exists'] else None
            )
            bom_candidate = data.get('bom_path') or src_files.get('bom_path') or (
                real['bom']['path'] if real['bom']['exists'] else None
            )
            plan_path = self._resolve_source_path(plan_candidate, 'plan_path', ('.xlsx',))
            bom_path = self._resolve_source_path(bom_candidate, 'bom_path', ('.xlsx',))
            self.mode = mode
            pre_res = self._parse_with_preprocess(
                plan_path,
                bom_path,
                bom_sheet=bom_sheet or pre_obj.get('bom_sheet'),
                car_formation=car_formation or pre_obj.get('car_formation'),
                mapping_override=pre_obj['generated_mapping'],
                reconciliation_resolutions=resolutions or pre_obj.get('reconciliation_resolutions'),
                source_json_path=source_json_path,
            )
            notes = [
                f"已直接载入标准中间 JSON（规则 v{pre_res['rules_version']} · BOM表 {pre_res['bom_sheet']}），原件只读。",
                f"正向发料匹配 {pre_res['summary']['material_delivery_mapped']} 条工序；"
                f"保留全部 BOM 明细行并标记 {pre_res['summary']['bom_remark_total']} 条备注记录。",
            ]
            payload = self._load_payload(notes)
            payload['source_mode'] = mode
            payload['preprocess'] = pre_res
            return payload

        if mode == 'builtin_demo':
            plan_path, bom_path, mapping_path = self._build_demo()
            notes = ['内置演示样例：只读 OOXML 由后端生成，用于无外部 Excel 时走通全流程。']
        elif mode == 'real':
            plan_path = self._resolve_source_path(data.get('plan_path') or real['plan']['path'],
                                                 'plan_path', ('.xlsx',))
            bom_path = self._resolve_source_path(data.get('bom_path') or real['bom']['path'],
                                                'bom_path', ('.xlsx',))
            mapping_path = (None if auto_preprocess
                            else self._resolve_source_path(data.get('mapping_path') or real['mapping']['path'],
                                                           'mapping_path', ('.json',)))
            notes = ['真实 06 车计划 + BOM：只读解析，原件与基准文件均不写回。']
        else:
            plan_path = self._resolve_source_path(data.get('plan_path'), 'plan_path', ('.xlsx',))
            bom_path = self._resolve_source_path(data.get('bom_path'), 'bom_path', ('.xlsx',))
            explicit_mapping = data.get('mapping_path')
            if auto_preprocess or (not explicit_mapping and not real['mapping']['exists']):
                auto_preprocess = True
                mapping_path = None
            else:
                mapping_path = self._resolve_source_path(explicit_mapping or real['mapping']['path'],
                                                       'mapping_path', ('.json',))
            notes = ['自定义来源：只读解析调用方给定的计划/BOM。']

        self.mode = mode
        if auto_preprocess:
            pre_res = self._parse_with_preprocess(
                plan_path,
                bom_path,
                bom_sheet=bom_sheet,
                car_formation=car_formation,
                reconciliation_resolutions=resolutions,
            )
            notes = notes + [
                f"已自动运行固定模板中间处理（v{pre_res['rules_version']} · BOM表 {pre_res['bom_sheet']}）。",
                f"正向发料匹配 {pre_res['summary']['material_delivery_mapped']} 条工序；"
                f"保留全部 BOM 明细行并标记 {pre_res['summary']['bom_remark_total']} 条备注记录。",
            ]
            payload = self._load_payload(notes)
            payload['source_mode'] = mode
            payload['preprocess'] = pre_res
            return payload

        self._parse(plan_path, bom_path, mapping_path)
        payload = self._load_payload(notes)
        payload['source_mode'] = mode
        return payload

    def _load_payload(self, notes: list[str] | None = None) -> dict[str, Any]:
        plan, bom, mapping, compiled, assist = self.plan, self.bom, self.mapping, self.compiled, self.assist
        cases = []
        for case in compiled['cases']:
            cases.append({
                'case_id': case['case_id'],
                'plan_sheet': case['plan_sheet'],
                'summary': case['summary'],
                'day_blocks': [
                    {'index': block['index'], 'label_raw': block['label_raw'],
                     'date_iso': block['date_iso'], 'date_kind': block['date_kind'],
                     'start_col': block['start_col'], 'end_col': block['end_col']}
                    for block in case['day_blocks']
                ],
                'gap_codes': dict(sorted(_count(gap['code'] for gap in case['gaps']).items())),
            })
        return {
            'version': VERSION,
            'source_mode': self.mode,
            'sources': deepcopy(self.sources),
            'parsed_summary': {
                'plan': {
                    'path': plan['path'],
                    'sha256': plan['sha256'],
                    'sheets': [{'name': sheet.name, 'visible': sheet.visible,
                                'day_block_count': len(sheet.day_blocks),
                                'process_count': len(sheet.processes),
                                'region_count': len(sheet.regions),
                                'anomaly_count': len(sheet.anomalies)}
                               for sheet in plan['sheets']],
                },
                'bom': {
                    'path': bom['path'],
                    'sha256': bom['sha256'],
                    'sheets': [{'name': entry['name'], 'state': entry['state'],
                                'skipped': entry.get('skipped', False),
                                'node_count': len(entry.get('nodes') or [])}
                               for entry in bom['sheets']],
                },
                'mapping': {
                    'version': mapping.raw.get('mapping_version'),
                    'plan_sheets': [entry['sheet'] for entry in mapping.plan_sheets],
                    'case_ids': [entry['case_id'] for entry in mapping.plan_sheets],
                    'branch_count': len(mapping.branches),
                    'instance_count': len(mapping.instances),
                    'bom_sheets': list(mapping.bom_sheets),
                },
            },
            'cases': cases,
            'recommended_days': deepcopy(assist['day_pilots']['top']),
            'mapping_assist': {
                'summary': assist['summary'],
                'rules': assist['rules'],
                'classes': assist['classes'],
                'day_pilots': assist['day_pilots'],
            },
            'mapping': deepcopy(mapping.raw),
            'compiled': compiled,
            'notes': list(notes or []),
            'loaded_at': self._facade_attr('_now', _now)(),
        }

    # ------------------------------------------------------------------ #
    # mapping override
    # ------------------------------------------------------------------ #
    def _resolve_mapping(self, override: Any):
        """Return the mapping to compile with, without mutating the workspace.

        A *complete* mapping override (all required top-level keys) replaces the
        working copy and becomes the new in-memory state — that is what the UI's
        「应用到当前视图」 sends.  A *partial* override is merged for **this request
        only** so a one-off probe can never silently become the standing state.
        """
        if override is None:
            return self.mapping
        if not isinstance(override, dict):
            raise DeliveryApiError('MAPPING_OVERRIDE_INVALID', 'mapping_override 必须是对象')
        unknown = sorted(set(override) - OVERRIDE_KEYS)
        if unknown:
            raise DeliveryApiError('MAPPING_OVERRIDE_INVALID',
                                   f'mapping_override 含未知键：{unknown}', details={'keys': unknown})
        complete = REQUIRED_TOP_LEVEL <= set(override)
        merged = deepcopy(override) if complete else deepcopy(self.mapping.raw)
        if not complete:
            for key, value in override.items():
                merged[key] = deepcopy(value)
        try:
            mapping = parse_mapping(merged)
        except MappingError as exc:
            raise DeliveryApiError(exc.code, f'mapping_override 校验失败：{exc}') from exc
        if not complete:
            return mapping
        self.mapping = mapping
        self.assist = build_mapping_assist(self.plan, self.bom, mapping)
        self.compiled = compile_inputs(self.plan, self.bom, mapping)
        return mapping

    def _apply_override(self, override: Any) -> None:
        """Promote a complete override into the working copy (draft restore only)."""
        self._resolve_mapping(override)

    # ------------------------------------------------------------------ #
    # day filtering
    # ------------------------------------------------------------------ #
    def _normalize_days(self, raw: Any) -> list[int] | None:
        if raw is None:
            return None
        if not isinstance(raw, list) or not raw:
            raise DeliveryApiError('DAYS_INVALID', 'days 必须是正整数数组或 null')
        days: list[int] = []
        for value in raw:
            if isinstance(value, bool) or not isinstance(value, int) or value < 1:
                raise DeliveryApiError('DAYS_INVALID', f'days 只能包含 >= 1 的整数：{value!r}')
            if value not in days:
                days.append(value)
        return sorted(days)

    def _case(self, compiled: dict, case_id: Any) -> dict:
        if not isinstance(case_id, str) or not case_id:
            raise DeliveryApiError('CASE_ID_REQUIRED', '请选择案例（case_id）')
        case = next((item for item in compiled['cases'] if item['case_id'] == case_id), None)
        if case is None:
            raise DeliveryApiError('CASE_NOT_FOUND', f'案例不存在：{case_id}',
                                   details={'cases': [item['case_id'] for item in compiled['cases']]})
        return case

    def _assist_for(self, plan_sheet: str, days: list[int] | None) -> dict[str, list[dict]]:
        wanted = set(days) if days else None
        buckets: dict[str, list[dict]] = {
            'already_mapped': [], 'exact_name_candidates': [],
            'fuzzy_candidates': [], 'unmatched_or_non_material': [],
        }
        if self.assist is None:
            return buckets
        for name, entries in self.assist['classes'].items():
            for entry in entries:
                if entry.get('plan_sheet') != plan_sheet:
                    continue
                if wanted is not None and not (set(entry.get('day_indices') or []) & wanted):
                    continue
                buckets[name].append(deepcopy(entry))
        return buckets

    def filter_day(self, data: dict[str, Any]) -> dict[str, Any]:
        self._require_loaded('filter-day')
        days = self._normalize_days(data.get('days'))
        mapping = self._resolve_mapping(data.get('mapping_override'))
        try:
            problems = validate_against_sources(mapping, self.plan, self.bom)
            compiled = compile_inputs(self.plan, self.bom, mapping, days=days)
        except (ValueError, KeyError) as exc:
            raise DeliveryApiError('COMPILE_FAILED', f'编译失败：{exc}') from exc
        case = self._case(compiled, data.get('case_id'))
        return {
            'version': VERSION,
            'case_id': case['case_id'],
            'plan_sheet': case['plan_sheet'],
            'days': days,
            'case': case,
            'gaps': case['gaps'],
            'gap_codes': dict(sorted(_count(gap['code'] for gap in case['gaps']).items())),
            'mapping_problems': problems,
            'day_mapping_assist': self._assist_for(case['plan_sheet'], days),
            'day_preprocess': self._preprocess_for_day(case['plan_sheet'], case),
            'compiled_summary': compiled['summary'],
            'mapping_version': mapping.raw.get('mapping_version'),
            'filtered_at': self._facade_attr('_now', _now)(),
        }

    # ------------------------------------------------------------------ #
    # fixed-template preprocessing
    # ------------------------------------------------------------------ #
    def _preprocess_for_day(self, plan_sheet: str, case: dict[str, Any]) -> dict[str, Any] | None:
        if self.preprocessed is None:
            return None
        by_row = {
            item['row']: item
            for item in (self.preprocessed.get('classified_by_sheet') or {}).get(plan_sheet, [])
        }
        day_rows = {rec['row'] for rec in (case.get('day_records') or [])}
        processes: dict[str, dict[str, Any]] = {}
        day_remarks: list[dict[str, Any]] = []
        tier_rank = {'A_heavy_major': 3, 'B_medium_component': 2, 'C_light_consumable': 1}
        highest_tier: dict[str, Any] | None = None
        for row in sorted(day_rows):
            entry = by_row.get(row)
            if entry is None:
                continue
            processes[str(row)] = {
                'row': entry['row'],
                'process_name': entry['process_name'],
                'category': entry['category'],
                'category_label': entry['category_label'],
                'reason': entry.get('reason'),
                'rule_id': entry.get('rule_id'),
                'tier_key': entry.get('tier_key'),
                'transport_template': deepcopy(entry.get('transport_template')),
                'package_stats': deepcopy(entry.get('package_stats')),
                'highlighted_remark_count': entry.get('highlighted_remark_count', 0),
                'remark_highlights': deepcopy(entry.get('remark_highlights') or []),
            }
            for hl in entry.get('remark_highlights') or []:
                item = deepcopy(hl)
                item['process_name'] = entry['process_name']
                item['process_row'] = entry['row']
                day_remarks.append(item)
            tkey = entry.get('tier_key')
            if tkey and (highest_tier is None or tier_rank.get(tkey, 0) > tier_rank.get(highest_tier['tier_key'], 0)):
                highest_tier = deepcopy(entry['transport_template'])
        selected_day_indices = {
            b['index'] for b in (case.get('day_blocks') or [])
            if isinstance(b, dict) and isinstance(b.get('index'), int)
        }
        hourly_mat = (self.preprocessed.get('hourly_material_by_sheet') or {}).get(plan_sheet) or {}
        day_hourly_events = [
            deepcopy(ev)
            for ev in (hourly_mat.get('events') or [])
            if not selected_day_indices or ev.get('day_index') in selected_day_indices
        ]
        reconcile = (self.preprocessed.get('reconciliation_by_sheet') or {}).get(plan_sheet)
        reconcile_summary = None
        if reconcile is not None:
            reconcile_summary = {
                'plan_sheet': reconcile.get('plan_sheet'),
                'bom_sheet': reconcile.get('bom_sheet'),
                'counts': deepcopy(reconcile.get('counts') or {}),
                'exact_match': deepcopy(reconcile.get('exact_match') or []),
                'rule_aligned': deepcopy(reconcile.get('rule_aligned') or []),
                'plan_only': deepcopy(reconcile.get('plan_only') or []),
                'unscheduled_plan_rows': deepcopy(reconcile.get('unscheduled_plan_rows') or []),
                'bom_only_or_unscheduled': deepcopy(reconcile.get('bom_only_or_unscheduled') or []),
                'alert_groups': deepcopy(reconcile.get('alert_groups') or {}),
            }

        return {
            'rules_version': self.preprocessed.get('rules_version'),
            'bom_sheet': self.preprocessed.get('bom_sheet'),
            'train_bom_profile': deepcopy(self.preprocessed.get('train_bom_profile')),
            'shift_model': deepcopy(self.preprocessed.get('daily_shift_model')),
            'processes_by_row': processes,
            'day_remarks': day_remarks,
            'recommended_tier_template': highest_tier,
            'calendar_days': deepcopy(hourly_mat.get('calendar_days') or []),
            'hourly_material_events': day_hourly_events,
            'reconciliation_summary': reconcile_summary,
        }

    def preprocess(self, data: dict[str, Any]) -> dict[str, Any]:
        """Run deterministic fixed-template preprocessing on the currently loaded plan & BOM."""
        self._require_loaded('preprocess')
        bom_sheet = data.get('bom_sheet')
        if bom_sheet is not None and not isinstance(bom_sheet, str):
            raise DeliveryApiError('BAD_FIELD', 'bom_sheet 必须是字符串或 null')
        car_formation = data.get('car_formation')
        if car_formation is not None and not isinstance(car_formation, dict):
            raise DeliveryApiError('BAD_FIELD', 'car_formation 必须是对象或 null')
        apply_mapping = data.get('apply_mapping', True)
        if not isinstance(apply_mapping, bool):
            raise DeliveryApiError('BAD_FIELD', 'apply_mapping 必须是布尔值')
        if 'reconciliation_resolutions' in data:
            resolutions = data.get('reconciliation_resolutions')
            if resolutions is not None and not isinstance(resolutions, dict):
                raise DeliveryApiError('BAD_FIELD', 'reconciliation_resolutions 必须是对象或 null')
        else:
            resolutions = (self.preprocessed or {}).get('reconciliation_resolutions')
        try:
            result = preprocess_loaded(
                self.plan,
                self.bom,
                bom_sheet_name=bom_sheet,
                car_formation=car_formation,
                base_mapping=self.mapping,
                reconciliation_resolutions=resolutions,
            )
        except (ValueError, KeyError) as exc:
            raise DeliveryApiError('PREPROCESS_FAILED', f'固定模板预处理失败：{exc}') from exc
        self.preprocessed = result
        loaded = None
        if apply_mapping:
            self._resolve_mapping(result['generated_mapping'])
            loaded = self._load_payload([
                f"已按固定模板规则（v{result['rules_version']}）自动预处理并应用到内存映射（不改动原件与基准 mapping.json）。",
                f"正向发料匹配 {result['summary']['material_delivery_mapped']} 条工序；"
                f"保留全部 BOM 明细行并标记 {result['summary']['bom_remark_total']} 条备注记录。",
            ])
        return {
            'version': VERSION,
            'applied': apply_mapping,
            'preprocess': result,
            'loaded': loaded,
        }

    def _require_loaded(self, where: str) -> None:
        if self.mapping is None or self.plan is None or self.bom is None or self.compiled is None:
            raise DeliveryApiError('NOT_LOADED', f'请先载入数据源再执行 {where}')

    # ------------------------------------------------------------------ #
    # drafts
    # ------------------------------------------------------------------ #
    def _draft_path(self, name: str) -> Path:
        stem = name
        target = (self.drafts_dir / f'{stem}{DRAFT_SUFFIX}')
        try:
            resolved_parent = target.resolve().parent
        except OSError as exc:
            raise DeliveryApiError('DRAFT_PATH_INVALID', f'草稿路径不可用：{exc}') from exc
        expected = self.drafts_dir.resolve()
        if resolved_parent != expected:
            raise DeliveryApiError('DRAFT_PATH_INVALID', '草稿路径越界，已拦截')
        return target

    def save_draft(self, data: dict[str, Any]) -> dict[str, Any]:
        name, _stem = _safe_draft_name(data.get('draft_name'))
        state = data.get('state')
        if not isinstance(state, dict):
            raise DeliveryApiError('DRAFT_STATE_INVALID', 'state 必须是对象')
        text = json.dumps(state, ensure_ascii=False, allow_nan=False)
        max_draft_chars = self._facade_attr('MAX_DRAFT_CHARS', MAX_DRAFT_CHARS)
        if len(text) > max_draft_chars:
            raise DeliveryApiError('DRAFT_TOO_LARGE', f'草稿内容过大（>{max_draft_chars} 字符）')
        saved_at = self._facade_attr('_now', _now)()
        payload = {'draft_version': DRAFT_VERSION, 'draft_name': name,
                   'saved_at': saved_at, 'state': state}
        saved_path = 'draft:'+name
        self.local_store.put_document('delivery_drafts', name, payload)
        return {
            'saved_path': saved_path,
            'draft_name': name,
            'saved_at': saved_at,
            'size_bytes': len(text.encode('utf8')), 'draft_id': name,
        }

    def _read_draft(self, raw_name: Any) -> dict[str, Any]:
        name, _stem = _safe_draft_name(raw_name)
        try:
            return self.local_store.get_document('delivery_drafts', name)
        except KeyError:
            raise DeliveryApiError('DRAFT_NOT_FOUND', '草稿不存在', 404) from None

    def rename_draft(self, data: dict[str, Any]) -> dict[str, Any]:
        old_name, _ = _safe_draft_name(data.get('draft_name'))
        new_name, _ = _safe_draft_name(data.get('new_name'))
        draft = self._read_draft(old_name)
        if new_name != old_name:
            if new_name in self.local_store.document_keys('delivery_drafts'):
                raise DeliveryApiError('DRAFT_EXISTS', f'已存在同名草稿：{new_name}', 409)
            updated = dict(draft, draft_name=new_name, saved_at=self._facade_attr('_now', _now)())
            self.local_store.put_document('delivery_drafts', new_name, updated)
            self.local_store.delete_document('delivery_drafts', old_name)
        return {'renamed': True, 'old_name': old_name, 'draft_name': new_name}

    def delete_draft(self, data: dict[str, Any]) -> dict[str, Any]:
        name, _ = _safe_draft_name(data.get('draft_name'))
        if name not in self.local_store.document_keys('delivery_drafts'):
            raise DeliveryApiError('DRAFT_NOT_FOUND', '草稿不存在', 404)
        self.local_store.delete_document('delivery_drafts', name)
        return {'deleted': True, 'draft_name': name}

    def _restore_draft(self, raw_name: Any) -> dict[str, Any]:
        draft = self._read_draft(raw_name)
        state = draft['state']
        mode = state.get('source_mode') or 'builtin_demo'
        if mode not in SOURCE_MODES:
            raise DeliveryApiError('SOURCE_MODE_INVALID', f'草稿记录的 source_mode 无效：{mode}')
        request: dict[str, Any] = {'source_mode': mode}
        for key in ('plan_path', 'bom_path', 'mapping_path', 'preprocessed_path', 'bom_sheet'):
            if state.get(key):
                request[key] = state[key]
        if state.get('auto_preprocess') is True:
            request['auto_preprocess'] = True
        if isinstance(state.get('reconciliation_resolutions'), dict):
            request['reconciliation_resolutions'] = state['reconciliation_resolutions']
        if mode == 'preprocessed_json' and not request.get('preprocessed_path'):
            request['source_mode'] = 'custom' if (request.get('plan_path') and request.get('bom_path')) else 'real'
            request['auto_preprocess'] = True
        loaded = self.load(request)
        # Only re-apply saved manual mapping when auto_preprocess wasn't run with resolutions
        if isinstance(state.get('mapping'), dict) and not state.get('auto_preprocess'):
            self._apply_override(state['mapping'])
            loaded = self._load_payload(['已按草稿恢复内存映射（未写回基准 mapping.json）。'])
            loaded['source_mode'] = mode
        days = self._normalize_days(state.get('days'))
        case_id = state.get('case_id')
        if case_id or days is not None:
            filtered = self.filter_day({'case_id': case_id or self.compiled['cases'][0]['case_id'],
                                        'days': days})
            loaded['draft_filter'] = {'case_id': filtered['case_id'], 'days': filtered['days'],
                                      'case': filtered['case'],
                                      'gaps': filtered['gaps'],
                                      'gap_codes': filtered['gap_codes'],
                                      'mapping_problems': filtered['mapping_problems'],
                                      'day_mapping_assist': filtered['day_mapping_assist'],
                                      'day_preprocess': filtered.get('day_preprocess')}
        loaded['draft_state'] = {
            'draft_name': draft.get('draft_name'),
            'saved_at': draft.get('saved_at'),
            'draft_version': draft.get('draft_version'),
            'state': deepcopy(state),
            'saved_path': str(self._draft_path(str(draft.get('draft_name') or raw_name))
                              .relative_to(self.root)).replace('\\', '/'),
        }
        loaded['notes'] = list(loaded.get('notes') or []) + ['已恢复草稿：内存映射与参数来自草稿，原始文件未被改写。']
        return loaded


    def map_route(self, data: dict[str, Any]) -> dict[str, Any]:
        """Compute 4-neighbour obstacle-avoiding grid route over a saved layout."""
        try:
            speed_raw = data.get('speed_mps', 1.5)
            speed_mps = float(1.5 if speed_raw in (None, '') else speed_raw)
            extra = data.get('extra_destinations') if isinstance(data.get('extra_destinations'), list) else None
            extra_depots = data.get('extra_depots') if isinstance(data.get('extra_depots'), list) else None
            return cached_map_call(self.local_store, compute_map_route,
                data.get('map_path', ''),
                self.root,
                pickup_name=str(data.get('pickup_name') or ''),
                delivery_name=str(data.get('delivery_name') or ''),
                depot_name=data.get('depot_name'),
                extra_destinations=extra,
                extra_depots=extra_depots,
                routing_mode=str(data.get('routing_mode') or DEFAULT_ROUTING_MODE),
                speed_mps=speed_mps,
            )
        except MapOverlayError as exc:
            raise DeliveryApiError(exc.code, exc.message, status=exc.status, details=exc.details) from exc
        except (TypeError, ValueError) as exc:
            raise DeliveryApiError('INVALID_MAP_ROUTE_PARAMS', f'地图算路参数无效：{exc}') from exc

    def build_snapshot(self, data: dict[str, Any]) -> dict[str, Any]:
        self._require_loaded('build-snapshot')
        if self.mode != 'builtin_demo':
            raise DeliveryApiError('UNIFIED_PRODUCTION_ENTRY', '业务配送需求已统一到当日生产安排。请进入生产安排选择工序、车厢和时段后生成；原BOM核对草稿与历史快照保留。')
        return self._compile_snapshot(data)


    def list_snapshots(self) -> list[dict[str, Any]]:
        """Return persisted snapshots for cross-page discovery, newest first."""
        from persistence.local_store import DurableMapping
        store = self.local_store
        use_cache = isinstance(self.snapshots, DurableMapping)
        if use_cache:
            rev = store.revision()
            keys = tuple(store.document_keys('delivery_snapshots'))
            cached = self._snapshots_summary_cache
            if cached is not None and cached[0] == rev and cached[1] == keys:
                return deepcopy(cached[2])
        items: list[dict[str, Any]] = []
        for snapshot_id, record in reversed(list(self.snapshots.items())):
            snap = record.get('snapshot') or {}
            prov = record.get('provenance') or {}
            plan_sheet = prov.get('plan_sheet') or prov.get('case_id') or record.get('problem_id')
            days = prov.get('days') or []
            day_text = f"块{','.join(str(d) for d in days)}" if days else '全计划'
            task_count = len(snap.get('tasks') or [])
            has_map = bool(record.get('map_context'))
            map_tag = ' · 已绑图' if has_map else ''
            built_at = str(prov.get('built_at') or '')
            time_tag = built_at[11:19] if len(built_at) >= 19 else ''
            custom_label = str(prov.get('custom_label') or '').strip()
            label = custom_label or (f"BOM快照 · {plan_sheet} · {day_text} · {task_count}单{map_tag}" + (f" ({time_tag})" if time_tag else ''))
            daily = prov.get('daily_plan') or {}
            if daily.get('plan_date') and not custom_label:
                trains = ' / '.join(str(t) + '车' for t in daily.get('trains') or [])
                rev_tag = f" · Rev {prov['confirmed_plan_revision']}" if prov.get('confirmed_plan_revision') else ''
                label = f"{daily['plan_date']} · {trains}{rev_tag} · {task_count}单{map_tag} · {snapshot_id[:8]}"
            items.append({
                'plan_id': prov.get('confirmed_plan_id'),
                'revision': prov.get('confirmed_plan_revision'),
                'plan_date': daily.get('plan_date'),
                'snapshot_id': snapshot_id,
                'problem_id': record.get('problem_id'),
                'input_hash': record.get('input_hash'),
                'scenario_kind': record.get('scenario_kind', 'synthetic'),
                'plan_sheet': prov.get('plan_sheet'),
                'delivery_case_id': prov.get('case_id'),
                'days': list(days),
                'tasks': task_count,
                'vehicles': len(snap.get('vehicles') or []),
                'tools': len(snap.get('carrier_tools') or []),
                'has_map': has_map,
                'built_at': built_at,
                'label': label,
            })
        if use_cache:
            self._snapshots_summary_cache = (rev, keys, items)
            return deepcopy(items)
        return items

    def get_snapshot(self, snapshot_id: Any) -> dict[str, Any]:
        self.local_store
        if not isinstance(snapshot_id, str) or not snapshot_id:
            raise DeliveryApiError('SNAPSHOT_ID_REQUIRED', '缺少 snapshot_id')
        record = self.snapshots.get(snapshot_id)
        if record is None:
            raise DeliveryApiError('SNAPSHOT_NOT_FOUND', f'快照不存在或已失效：{snapshot_id}', status=404)
        return deepcopy(record)

    def rename_snapshot(self, data: dict[str, Any]) -> dict[str, Any]:
        snapshot_id = str(data.get('snapshot_id') or '').strip()
        label = str(data.get('label') or '').strip()
        if not snapshot_id:
            raise DeliveryApiError('SNAPSHOT_ID_REQUIRED', '缺少 snapshot_id')
        if not label or len(label) > 120:
            raise DeliveryApiError('SNAPSHOT_LABEL_INVALID', '快照名称须为 1～120 个字符')
        record = self.snapshots.get(snapshot_id)
        if record is None:
            raise DeliveryApiError('SNAPSHOT_NOT_FOUND', f'快照不存在：{snapshot_id}', status=404)
        updated = deepcopy(record)
        prov = dict(updated.get('provenance') or {})
        prov['custom_label'] = label
        updated['provenance'] = prov
        self.snapshots[snapshot_id] = updated
        self._snapshots_summary_cache = None
        return {'renamed': True, 'snapshot_id': snapshot_id, 'label': label}

    def delete_snapshot(self, data: dict[str, Any]) -> dict[str, Any]:
        snapshot_id = str(data.get('snapshot_id') or '').strip()
        if not snapshot_id:
            raise DeliveryApiError('SNAPSHOT_ID_REQUIRED', '缺少 snapshot_id')
        if snapshot_id not in self.snapshots:
            raise DeliveryApiError('SNAPSHOT_NOT_FOUND', f'快照不存在：{snapshot_id}', status=404)
        del self.snapshots[snapshot_id]
        self._snapshots_summary_cache = None
        return {'deleted': True, 'snapshot_id': snapshot_id}

