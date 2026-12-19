"""Two independently sourced train plans, manually scheduled on one civil date.

Source workbooks remain read-only. A daily draft records intent, never completion.
The existing delivery snapshot builder owns routing, fleet validation and handoff.
"""
from copy import deepcopy
from datetime import date
import hashlib
import json
import re
from uuid import uuid4
from types import SimpleNamespace

from services.delivery_compiler import DeliveryApiError
from services.delivery_demo import DEMO_BACKLOG_PACKAGES, DEMO_PLAN_SHEET
from services.delivery_workspace_service import DeliveryWorkspaceService as DeliveryWorkspace
from delivery_input.model import ProcessRow, ScopeCell
from delivery_input.plan_parser import parse_plan
from delivery_input.bom_parser import parse_bom
from delivery_input.preprocessor import (
    annotate_remark,
    build_train_bom_index,
    evaluate_remark_outbound,
    load_template_rules,
    preprocess_loaded,
    resolve_train_bom_profile,
)
from delivery_input.mapping import parse_mapping
from delivery_input.compiler import compile_inputs
from services.plant_map_overlay_service import MapOverlayError, load_map_layout


def require(ok, message, code='DAILY_INVALID', status=400):
    if not ok:
        raise DeliveryApiError(code, message, status=status)


def digest(value):
    return hashlib.sha256(json.dumps(value, ensure_ascii=False, sort_keys=True).encode('utf-8')).hexdigest()


_OWNER_LINE_RE = re.compile(r'^(?:工序)?负责人\s*[:：]\s*(.+)$')
_TECH_LINE_RE = re.compile(r'^(?:负责)?技术(?:负责人|员)?\s*[:：]\s*(.+)$')
_VENDOR_TECH_RE = re.compile(r'^([^:：]*厂家[^:：]*)\s*[:：]\s*(.+)$')


def parse_owner_tech(owner_raw: str | None) -> dict[str, str]:
    """Extract structured owner (负责人) and technical lead (负责技术) from Excel Column F."""
    raw = str(owner_raw or '').strip()
    if not raw:
        return {'owner': '', 'tech': ''}
    owners: list[str] = []
    techs: list[str] = []
    unlabeled: list[str] = []
    for part in re.split(r'[\r\n;；]+', raw):
        line = part.strip()
        if not line:
            continue
        m_owner = _OWNER_LINE_RE.match(line)
        if m_owner:
            val = m_owner.group(1).strip()
            if val and val not in owners:
                owners.append(val)
            continue
        m_tech = _TECH_LINE_RE.match(line)
        if m_tech:
            val = m_tech.group(1).strip()
            if val and val not in techs:
                techs.append(val)
            continue
        m_vendor = _VENDOR_TECH_RE.match(line)
        if m_vendor:
            label = m_vendor.group(1).strip()
            val = m_vendor.group(2).strip()
            formatted = f'{val}（{label}）' if val else label
            if formatted and formatted not in techs:
                techs.append(formatted)
            continue
        unlabeled.append(line)
    if not owners and unlabeled:
        owners.extend(unlabeled)
    elif unlabeled:
        techs.extend(u for u in unlabeled if u not in techs)
    return {'owner': '、'.join(owners), 'tech': '、'.join(techs)}


def _link_demo_backlog_packages(sheet, nodes, selections, process_meta, resolutions):
    """Keep both work items, but compile a paired demo package only once."""
    if sheet.name != DEMO_PLAN_SHEET:
        return
    backlog = {s['process_id'] for s in selections if s.get('origin') == 'backlog'}
    linked_rows = set()
    for row, code in DEMO_BACKLOG_PACKAGES.items():
        if f'plan:{row}' not in backlog:
            continue
        node = next((n for n in nodes.values() if n.code == code and n.l2_code == 'M_BRANCH_TC'), None)
        if node is None:
            continue
        plan_item = process_meta[row]
        binding = (resolutions.get(f'{sheet.name}:{row}') or resolutions.get(str(row))
                   or resolutions.get(plan_item['process_name']))
        if not binding:
            resolutions[str(row)] = {'action': 'bind_bom_node', 'l2_code': node.l2_code, 'target_code': code}
        elif not isinstance(binding, dict) or (binding.get('action'), binding.get('l2_code'), binding.get('target_code')) != (
                'bind_bom_node', node.l2_code, code):
            continue
        if f'bom:{node.row}' not in backlog:
            continue
        package_row = 100000 + node.row
        package_item = process_meta[package_row]
        if all(plan_item[k] == package_item[k] for k in ('start_hour', 'end_hour', 'delivery_name')):
            plan_item['linked_package_process_id'] = package_item['process_id']
            linked_rows.add(package_row)
    sheet.processes = [p for p in sheet.processes if p.row not in linked_rows]


class DailyPlanningWorkspace:
    def __init__(self, owner):
        self.owner = owner
        self.sources = {}

    def inspect_bom(self, data):
        mode = data.get('source_mode', 'custom')
        require(mode in ('custom', 'real', 'builtin_demo'), '请选择 BOM 来源或演示样例')
        ws = DeliveryWorkspace(self.owner.root)
        ws._local_store = self.owner.local_store
        if mode == 'builtin_demo':
            _, bom_path, _ = ws._build_demo()
        else:
            real = ws._detect_real_sources()
            bom_path = ws._resolve_source_path(
                data.get('bom_path') or (real['bom']['path'] if mode == 'real' else None),
                'bom_path', ('.xlsx',),
            )
        bom = parse_bom(bom_path)
        sheets = []
        for s in bom.get('sheets') or []:
            nodes = s.get('nodes') or []
            l3_count = sum(1 for n in nodes if n.level == 3 and n.code and n.l2_code)
            sheets.append({'name': s['name'], 'l3_count': l3_count, 'node_count': len(nodes)})
        require(sheets, 'BOM 文件未解析出有效工作表')
        rules = load_template_rules()
        cfg = (rules.get('train_bom_index_rule') or {})
        by_sheet = {}
        for s in bom.get('sheets') or []:
            flags_count = {'delete_marked': 0, 'vendor_supplied': 0, 'changed_or_added': 0, 'qty_zero': 0, 'has_remark': 0}
            rows = []
            for n in s.get('nodes') or []:
                ann = annotate_remark(n.remark, n.qty, rules)
                if not ann.get('flags'):
                    continue
                for fl in ann['flags']:
                    if fl in flags_count:
                        flags_count[fl] += 1
                pol = evaluate_remark_outbound(n.remark, n.qty, rules)
                is_key = any(fl in ('vendor_supplied', 'qty_zero', 'changed_or_added') for fl in ann['flags'])
                if is_key or len(rows) < 120:
                    rows.append({
                        'row': n.row,
                        'code': n.code,
                        'name': n.name,
                        'qty': n.qty,
                        'unit': n.unit,
                        'l2_name': n.l2_name,
                        'remark': n.remark or '',
                        'flags': ann['flags'],
                        'labels': ann['labels'],
                        'highlight_level': ann['level'],
                        'outbound_included': pol['outbound_included'],
                        'outbound_policy_label': pol['policy_label'],
                    })
            by_sheet[s['name']] = {'total': len(rows), 'flags': flags_count, 'rows': rows[:200]}
        return {
            'source_mode': mode,
            'bom_path': str(bom_path),
            'sha256': bom['sha256'],
            'sheets': sheets,
            'index_rule': str(cfg.get('description') or '1–27车 A批次 · 28–50车 B批次 · 1/4/7...(1+3x)车为轮缘润滑'),
            'train_bom_index': build_train_bom_index(rules),
            'remark_audit': {'by_sheet': by_sheet},
        }

    def load(self, data, action="load"):
        import re as _re
        slot = str(data.get('slot') or 'A').strip()
        require(bool(_re.fullmatch(r'[A-Za-z0-9_-]{1,16}', slot)), '列车输入槽位标识无效（例如 A、B、C 或 T1）')
        mode = data.get('source_mode', 'custom')
        require(mode in ('custom', 'real', 'builtin_demo'), '请选择 Excel 来源或演示样例')
        ws = DeliveryWorkspace(self.owner.root)
        ws._local_store = self.owner.local_store
        if mode == 'builtin_demo':
            require(self.owner.local_store.env_mode() != 'production',
                    '正式生产库禁止载入内置演示数据，请选择已启用车辆', 'DEMO_FORBIDDEN')
            plan_path, bom_path, _ = ws._build_demo()
        else:
            real = ws._detect_real_sources()
            def source_path(kind):
                raw = data.get(kind + '_path') or (real[kind]['path'] if mode == 'real' else None)
                if raw and str(raw).startswith('dbfile:'):
                    return self.owner.local_store.archived_path(raw[7:])
                if raw:
                    from pathlib import Path
                    probe = Path(raw)
                    if not probe.is_absolute():
                        probe = ws.root / probe
                    info = (data.get('sources') or {}).get(kind) or {}
                    if not probe.is_file() and info.get('sha256'):
                        raw = str(self.owner.local_store.archived_path(info['sha256']))
                return ws._resolve_source_path(raw, kind + '_path', ('.xlsx',))
            plan_path, bom_path = source_path('plan'), source_path('bom')
        from persistence.local_store import cached_parse
        plan = cached_parse(self.owner.local_store, 'plan', plan_path, parse_plan)
        bom = cached_parse(self.owner.local_store, 'bom', bom_path, parse_bom)
        names = [s.name for s in plan['sheets']]
        require(names, '未找到有效计划工作表')
        selected = data.get('plan_sheet') or names[0]
        require(selected in names, '计划工作表不存在，请重新载入')
        plan['sheets'] = [s for s in plan['sheets'] if s.name == selected]
        train_id = str(data.get('train_id') or selected.removesuffix('车')).strip().removesuffix('车')
        require(train_id.isdecimal() and 1 <= int(train_id) <= 99, '请输入1至99的列车车号')
        train_id = f'{int(train_id):02d}'
        profile_plan = {'sheets': [SimpleNamespace(name=f'{train_id}车')]}
        selected_bom, profile = resolve_train_bom_profile(profile_plan, bom, bom_sheet_name=data.get('bom_sheet') or None)
        resolutions = deepcopy(data.get('reconciliation_resolutions') or {})
        # Resolve the BOM for this train only, never for both workbooks together.
        pre = preprocess_loaded(plan, bom, bom_sheet_name=selected_bom['name'],
                                include_empty_schedule=True,
                                reconciliation_resolutions=resolutions)
        pre['train_bom_profile'] = profile
        ws.plan, ws.bom, ws.mode = plan, bom, mode
        ws.preprocessed = pre
        ws.mapping = parse_mapping(pre['generated_mapping'])
        ws.compiled = compile_inputs(plan, bom, ws.mapping)
        ws.sources = {k: {'path': str(p), 'sha256': obj['sha256'], 'unchanged': obj['source_unchanged']}
                      for k, p, obj in [('plan', plan_path, plan), ('bom', bom_path, bom)]}
        records = pre['classified_by_sheet'].get(selected, [])
        by_row = {r['row']: r for r in records}
        ev_by_row = {}
        for ev in (pre['hourly_material_by_sheet'].get(selected) or {}).get('events', []):
            ev_by_row.setdefault(ev['process_row'], ev)
        sheet = plan['sheets'][0]
        catalog, objects = [], {}
        for proc in sheet.processes:
            key = f'plan:{proc.row}'
            info = by_row.get(proc.row, {})
            ev = ev_by_row.get(proc.row) or {}
            tpl = info.get('transport_template') or ev.get('transport_template') or {}
            people = parse_owner_tech(proc.owner_raw)
            catalog.append({
                'process_id': key, 'name': proc.name, 'source': 'plan', 'row': proc.row,
                'region': proc.region_title, 'workstation': (proc.workstation or '').strip(),
                'owner_raw': (proc.owner_raw or '').strip(),
                'owner': people['owner'], 'tech': people['tech'],
                'category': info.get('category'),
                'category_label': info.get('category_label', '待匹配'),
                'tier_key': info.get('tier_key') or ev.get('tier_key'),
                'tier_label': tpl.get('label'),
                'outbound_bom_line_count': ev.get('outbound_bom_line_count'),
                'vendor_excluded_count': ev.get('vendor_excluded_count', 0),
                'merged_bom_packages': list(ev.get('merged_bom_packages') or []),
                'outbound_bom_preview': list(ev.get('outbound_bom_preview') or [])[:12],
                'schedule': [vars(deepcopy(sc)) for sc in proc.scopes],
            })
            objects[key] = proc
        active_bom = next(s for s in bom['sheets'] if s['name'] == pre['bom_sheet'])
        nodes = {}
        for node in active_bom.get('nodes', []):
            if node.level != 3 or not node.code or not node.l2_code:
                continue
            key = f'bom:{node.row}'
            nodes[key] = node
            catalog.append({'process_id': key, 'name': node.name, 'source': 'bom', 'row': node.row,
                            'region': None, 'workstation': '', 'owner_raw': '', 'owner': '', 'tech': '',
                            'category_label': 'BOM工序 / 物料包',
                            'branch': node.l2_name, 'code': node.code, 'schedule': []})
        rec_sheet = (pre.get('reconciliation_by_sheet') or {}).get(selected) or {}
        source_id = uuid4().hex
        result = {'slot': slot, 'source_id': source_id, 'source_mode': mode, 'train_id': train_id,
                  'plan_path': str(plan_path), 'bom_path': str(bom_path), 'plan_sheet': selected,
                  'plan_sheets': names, 'bom_sheet': pre['bom_sheet'],
                  'bom_sheets': pre['available_bom_sheets'], 'train_bom_profile': pre['train_bom_profile'],
                  'bom_confirmed': bool(data.get('bom_sheet')),
                  'days': [{'index': b.index, 'number': b.label_number, 'label': b.label_raw,
                            'date_iso': b.date_iso} for b in sheet.day_blocks],
                  'reconciliation': deepcopy(rec_sheet.get('alert_groups') or {}),
                  'reconciliation_resolutions': deepcopy(resolutions),
                  'remark_summary': {
                      'total': (pre.get('summary') or {}).get('bom_remark_total', 0),
                      'flags': deepcopy((pre.get('summary') or {}).get('bom_remark_flags') or {}),
                  },
                  'catalog': catalog, 'sources': ws.sources}
        from persistence.production_repo import ProductionData
        if action!='load' or mode!='builtin_demo':
            from services.library_service import bind
            bind(self,result,data,bom,pre['generated_mapping'],action)
            if action!='load':
                return result
            source_id=result['source_id']
        else:
            from persistence.workbook_repo import bindings as current_bindings
            require(not any(b['train_id']==train_id for b in current_bindings(self.owner.local_store)),'已启用的车辆不可载入演示数据')
            ProductionData(self.owner.local_store).register_catalog(result, data, bom=bom, mapping=pre['generated_mapping'])
        self.sources[slot] = {'id': source_id, 'workspace': ws, 'catalog': catalog,
                              'objects': objects, 'nodes': nodes, 'result': result,
                              'resolutions': deepcopy(resolutions)}
        return deepcopy(result)

    def prepare(self, data):
        import re as _re
        from delivery_input.preprocessor import NON_DELIVERY_RESOLUTION_ACTIONS, PROCESS_ANOMALY_CATEGORIES
        try:
            plan_date = date.fromisoformat(data.get('plan_date', '')).isoformat()
        except (TypeError, ValueError):
            raise DeliveryApiError('DAILY_DATE_REQUIRED', '请选择当日计划日期') from None
        raw_trains = data.get('trains')
        require(isinstance(raw_trains, list) and 1 <= len(raw_trains) <= 12 and all(isinstance(t, dict) for t in raw_trains),
                '请载入至少 1 列车（最多 12 列）并选择工序')
        trains = [dict(t, slot=str(t.get('slot') or '').strip()) for t in raw_trains]
        slots = [t['slot'] for t in trains]
        require(all(_re.fullmatch(r'[A-Za-z0-9_-]{1,16}', s) for s in slots) and len(set(slots)) == len(slots),
                '各列车输入槽位不能为空且不能重复')
        train_ids = [str(t.get('train_id') or '').strip().removesuffix('车') for t in trains]
        require(all(n.isdecimal() and 1 <= int(n) <= 99 for n in train_ids), '请输入1至99的列车车号')
        train_ids = [f'{int(n):02d}' for n in train_ids]
        require(all(train_ids) and len(set(train_ids)) == len(train_ids), '在修列车车号不能为空且不能重复')
        events, candidates, records, intent, gaps, bindings = [], [], [], [], [], {}
        all_sources = {}
        first_mapping = None
        for idx, t in enumerate(trains):
            src = self.sources.get(t['slot'])
            if not src or src['result']['source_mode']!='builtin_demo' or src['id']!=t.get('source_id'):
                from persistence.workbook_repo import bindings as current_bindings
                active=next((x for x in current_bindings(self.owner.local_store) if x['source_id']==t.get('source_id') and x['batch_id']==(t.get('batch_id') or (src or {}).get('result',{}).get('batch_id'))),None)
                require(active,'资料版本未启用或已更换，请重新载入')
                if not src or src['id']!=active['source_id'] or src['result']['batch_id']!=active['batch_id']:
                    self.load(dict(active,slot=t['slot']))
                    src=self.sources[t['slot']]
            require(src and src['id'] == t.get('source_id'), f"{t['slot']}列数据已失效，请重新载入或恢复草稿")
            require(src['result']['source_mode'] != 'builtin_demo' or self.owner.local_store.env_mode() != 'production',
                    '正式生产库不能使用演示来源，请重新载入已启用车辆', 'DEMO_FORBIDDEN')
            require(train_ids[idx] == src['result']['train_id'], '车号已改变，请重新载入以核对适用BOM')
            selections = t.get('selections')
            require(isinstance(selections, list), '工序选择须为列表')
            if selections and src['result']['source_mode'] != 'builtin_demo' and src['result']['train_bom_profile'].get('warning') and not src['result'].get('bom_confirmed'):
                gaps.append({'code': 'daily_bom_profile_unconfirmed', 'message': f"{train_ids[idx]}车：{src['result']['train_bom_profile']['warning']} 请核对并显式选择BOM工作表后重新载入"})
            require(len({s.get('process_id') for s in selections if isinstance(s, dict)}) == len(selections), '同一列车的工序不能重复选择')
            ws = src['workspace']
            plan = deepcopy(ws.plan)
            sheet = plan['sheets'][0]
            original_name = sheet.name
            sheet.processes = []
            block = deepcopy(plan['sheets'][0].day_blocks[0])
            block.index, block.label_raw, block.label_number = 1, '当日计划', 1
            block.date_iso, block.date_kind, block.date_raw = plan_date, 'text', plan_date
            block.formula, block.anomalies = None, []
            sheet.day_blocks, sheet.anomalies = [block], []
            resolutions = deepcopy(src.get('resolutions') or {})
            if src['result']['source_mode'] == 'builtin_demo':
                resolutions = deepcopy(t.get('reconciliation_resolutions') or resolutions)
            elif 'reconciliation_resolutions' in t:
                def nonempty(mapping):
                    return {k: v for k, v in (mapping or {}).items() if v}
                require(nonempty(t['reconciliation_resolutions']) == nonempty(resolutions),
                        '映射已变化，请在基础信息中重新核对并启用')
            resolutions.setdefault('plan_unmapped', {})
            resolutions.setdefault('bom_unscheduled', {})
            process_meta = {}
            for pos, selection in enumerate(selections):
                require(isinstance(selection, dict), '工序选择格式错误')
                pid = selection.get('process_id')
                require(pid in src['objects'] or pid in src['nodes'], '所选工序不在当前计划或BOM中')
                cars = selection.get('cars')
                require(isinstance(cars, list) and cars and all(type(c) is int and 1 <= c <= 6 for c in cars)
                        and len(set(cars)) == len(cars), '请为每道工序选择车厢范围（1至6，不重复）')
                start, end = selection.get('start_hour'), selection.get('end_hour')
                require(type(start) is int and type(end) is int and 1 <= start <= end <= 8, '作业时段应在H1至H8内，结束不得早于开始')
                if pid in src['objects']:
                    proc = deepcopy(src['objects'][pid])
                    # Exact-name matches outside template rules still need explicit binding.
                    existing_res = (
                        resolutions['plan_unmapped'].get(f'{original_name}:{proc.row}')
                        or resolutions['plan_unmapped'].get(str(proc.row))
                    )
                    if not existing_res:
                        matches = [n for n in src['nodes'].values() if n.name == proc.name]
                        if len(matches) == 1:
                            node = matches[0]
                            resolutions['plan_unmapped'][str(proc.row)] = {'action': 'bind_bom_node', 'l2_code': node.l2_code, 'target_code': node.code}
                else:
                    node = src['nodes'][pid]
                    proc = ProcessRow(original_name, 100000 + node.row, None, f'BOM · {node.name}', None, None, None, None, None)
                    resolutions['plan_unmapped'][str(proc.row)] = {'action': 'bind_bom_node', 'l2_code': node.l2_code, 'target_code': node.code}
                proc.scopes = [ScopeCell(f'manual:{pid}', '今日人工排程', 1, '当日计划', 1, '当日计划',
                                         cars, False, [], 'cars', None, start_hour=start, end_hour=end,
                                         duration_hours=end - start + 1)]
                sheet.processes.append(proc)
                catalog_item = next(c for c in src['catalog'] if c['process_id'] == pid)
                meta = {'train_id': train_ids[idx], 'slot': t['slot'], 'process_id': pid,
                        'task_id': catalog_item['task_id'], 'batch_id': src['result']['batch_id'],
                        'bom_sheet': src['result']['bom_sheet'],
                        'source_plan_sheet': original_name, 'source_row': int(pid.split(':')[1]),
                        'plan_date': plan_date, 'maintenance_day': t.get('maintenance_day'),
                        'process_name': proc.name, 'cars': cars, 'start_hour': start, 'end_hour': end,
                        'workstation': catalog_item.get('workstation') or '',
                        'owner_raw': catalog_item.get('owner_raw') or '',
                        'owner': catalog_item.get('owner') or '',
                        'tech': catalog_item.get('tech') or '',
                        'delivery_name': str(selection.get('delivery_name') or '').strip(),
                        'planned_status': 'planned', 'operation_id': catalog_item['task_id']}
                intent.append(meta)
                process_meta[proc.row] = meta
            if src['result']['source_mode'] == 'builtin_demo':
                _link_demo_backlog_packages(sheet, src['nodes'], selections, process_meta, resolutions['plan_unmapped'])
            pre = preprocess_loaded(plan, ws.bom, bom_sheet_name=ws.preprocessed['bom_sheet'],
                                    reconciliation_resolutions=resolutions)
            mapping = parse_mapping(pre['generated_mapping'])
            compiled = compile_inputs(plan, ws.bom, mapping, days=[1])
            case = compiled['cases'][0]
            hourly = (pre['hourly_material_by_sheet'].get(original_name) or {}).get('events', [])
            event_rows = {ev['process_row'] for ev in hourly}
            base_by_row = {r['row']: r for r in ws.preprocessed['classified_by_sheet'].get(original_name, [])}
            branch_cars = {
                b['l2_code']: list((b.get('car_scope') or {}).get('cars') or [])
                for b in (ws.preprocessed.get('generated_mapping') or {}).get('branches', [])
            }
            for entry in pre['classified_by_sheet'].get(original_name, []):
                if entry['row'] not in event_rows and entry['category'] in ('external_or_unmapped', 'material_delivery'):
                    allowed_cars: set[int] = set()
                    base_entry = base_by_row.get(entry['row'])
                    if base_entry and base_entry.get('category') == 'material_delivery':
                        for target in base_entry.get('targets') or []:
                            allowed_cars.update(branch_cars.get(target.get('l2_code'), []))
                    res = (
                        resolutions['plan_unmapped'].get(f"{original_name}:{entry['row']}")
                        or resolutions['plan_unmapped'].get(str(entry['row']))
                        or resolutions['plan_unmapped'].get(entry['process_name'])
                    )
                    res_act = res.get('action') if isinstance(res, dict) else None
                    if res_act in NON_DELIVERY_RESOLUTION_ACTIONS:
                        continue
                    if res:
                        allowed_cars.update(branch_cars.get(res.get('l2_code'), []))
                    meta = process_meta.get(entry['row'])
                    if meta and meta['process_id'] in src['nodes']:
                        allowed_cars.update(branch_cars.get(src['nodes'][meta['process_id']].l2_code, []))
                    selected_cars = (meta or {}).get('cars') or []
                    if allowed_cars and selected_cars and not (set(selected_cars) & allowed_cars):
                        gaps.append({
                            'code': 'daily_car_scope_mismatch',
                            'train_id': train_ids[idx],
                            'slot': t['slot'],
                            'source_sheet': original_name,
                            'source_row': entry['row'],
                            'process_id': f"plan:{entry['row']}",
                            'process_name': entry['process_name'],
                            'message': (
                                f"{train_ids[idx]}车：{entry['process_name']} 所选车厢"
                                f"（{'/'.join(map(str, selected_cars))}厢）不在其BOM适用车厢"
                                f"（{'/'.join(map(str, sorted(allowed_cars)))}厢）内，请调整车厢范围"
                            ),
                        })
                    else:
                        gaps.append({
                            'code': 'daily_process_unmapped',
                            'anomaly_category': 'mapping_pending_review',
                            'anomaly_label': PROCESS_ANOMALY_CATEGORIES['mapping_pending_review']['label'],
                            'allowed_dispositions': list(PROCESS_ANOMALY_CATEGORIES.keys()),
                            'train_id': train_ids[idx],
                            'slot': t['slot'],
                            'source_sheet': original_name,
                            'source_row': entry['row'],
                            'process_id': f"plan:{entry['row']}",
                            'process_name': entry['process_name'],
                            'workstation': entry.get('workstation') or '',
                            'region_title': entry.get('region_title') or '',
                            'message': f"{train_ids[idx]}车（行 {entry['row']}）：{entry['process_name']} 未关联BOM，请按五分类确认无需配送/厂家直供/委外或绑定对应BOM包",
                        })
            offset = idx * 1000000
            for ev in hourly:
                ev = deepcopy(ev)
                meta = process_meta[ev['process_row']]
                ev['event_id'] = f"{t['slot']}:{ev['event_id']}"
                ev['process_row'] += offset
                ev['train_id'] = train_ids[idx]
                ev['daily_meta'] = meta
                events.append(ev)
                if meta['delivery_name']:
                    bindings[ev['event_id']] = {'delivery_name': meta['delivery_name']}
            for rec in case['day_records']:
                rec = deepcopy(rec)
                rec['row'] += offset
                records.append(rec)
            for candidate in case['delivery_candidates']:
                candidate = deepcopy(candidate)
                candidate['process_row'] += offset
                candidate['candidate_id'] = f"{t['slot']}:{candidate['candidate_id']}"
                candidates.append(candidate)
            first_mapping = first_mapping or mapping
            all_sources[t['slot']] = deepcopy(ws.sources)
        require(intent, '请至少选择一道今日要完成的工序')
        case = {'case_id': f'daily-{plan_date}', 'plan_sheet': ' + '.join(train_ids),
                'day_blocks': [{'index': 1, 'date_iso': plan_date}], 'day_records': records,
                'delivery_candidates': candidates, 'gaps': []}
        for index, event in enumerate(events):
            targets = {(n['bom_sheet'], n['l2_code'], n['target_code']) for n in event.get('targets', [])}
            for prior in events[:index]:
                prior_targets = {(n['bom_sheet'], n['l2_code'], n['target_code']) for n in prior.get('targets', [])}
                if (event['train_id'] == prior['train_id'] and targets & prior_targets
                        and set(event['cars']) & set(prior['cars'])
                        and max(event['start_hour'], prior['start_hour']) <= min(event['end_hour'], prior['end_hour'])):
                    gaps.append({'code': 'daily_duplicate_material', 'message': f"{event['train_id']}车：{prior['process_name']} 与 {event['process_name']} 的BOM、车厢及时段重叠，请取消重复选择"})
        return {'plan_date': plan_date, 'trains': train_ids, 'operations': intent,
                'events': events, 'case': case, 'mapping': first_mapping,
                'compiled': {'compiler': {'mapping_sha256': digest([data, all_sources])}},
                'sources': all_sources, 'bindings': bindings, 'blocking_gaps': gaps}

    def preview(self, data):
        p = self.prepare(data)
        return {k: p[k] for k in ('plan_date', 'trains', 'operations', 'events', 'blocking_gaps')}

    def _auto_zone_deliveries(self, params, events):
        mb = params.get('map_binding')
        if not isinstance(mb, dict) or not mb.get('map_path') or params.get('zone_deliveries'):
            return
        try:
            layout_info = load_map_layout(mb['map_path'], self.owner.root, store=self.owner.local_store)
        except MapOverlayError:
            return
        point_names = {pt['name'] for pt in (layout_info.get('points') or []) if isinstance(pt, dict) and pt.get('name')}
        zones = ((load_template_rules().get('zone_dropoff_rules') or {}).get('zones') or [])
        resolved = {}
        for ev in events:
            region = str(ev.get('region_title') or '').strip()
            if not region or region in resolved:
                continue
            for zdef in zones:
                if any(kw in region for kw in (zdef.get('keywords') or [])):
                    pname = next((n for n in (zdef.get('preferred_names') or []) if n in point_names), None)
                    if pname:
                        resolved[region] = {'delivery_name': pname}
                        break
        if resolved:
            params['zone_deliveries'] = resolved

    def build_confirmed(self, data):
        """Rebuild a persisted revision without depending on the browser or another page's slots."""
        from persistence.production_repo import ProductionData
        from services.delivery_demo import demo_defaults
        plan_id, revision = data.get('confirmed_plan_id'), data.get('confirmed_plan_revision')
        require(isinstance(plan_id, str) and plan_id, '请选择已确认的生产安排')
        state = ProductionData(self.owner.local_store).confirmed_input(plan_id, revision)
        state['confirmed_plan_id'] = plan_id
        state['confirmed_plan_revision'] = revision
        if 'parameter_version_id' in data:
            state['parameter_version_id'] = data['parameter_version_id']
            state.pop('overlay_params', None)
        if state.get('parameter_version_id'):
            state.pop('overlay_params', None)
        elif not state.get('overlay_params'):
            state['overlay_params'] = demo_defaults()

        # prepare() resolves active workbook versions by their durable binding, not by slot.
        isolated = DailyPlanningWorkspace(self.owner)
        for train in state['trains']:
            source = train.get('source') or {}
            train.setdefault('batch_id', source.get('batch_id'))
            if source.get('source_mode') == 'builtin_demo':
                loaded = isolated.load(dict(source, slot=train['slot'], train_id=train['train_id']))
                train['source_id'] = loaded['source_id']
        result = isolated.build(state)
        if not result.get('ready'):
            return result
        return {'ready': True, 'snapshot_id': result['snapshot_id'], 'task_count': len(result['snapshot']['tasks']),
                'plan_id': plan_id, 'revision': revision}

    def build(self, data):
        p = self.prepare(data)
        from persistence.production_repo import ProductionData
        p = ProductionData(self.owner.local_store).remaining_events(p, data.get('confirmed_plan_id'))
        if data.get('confirmed_plan_revision') is not None:
            require(p.get('confirmed_plan_revision') == data['confirmed_plan_revision'],
                    '计划版本已更新，请刷新后重新生成', 'REVISION_CONFLICT', 409)
        if p['blocking_gaps']:
            return {'ready': False, 'blocked': True, 'blocking_gaps': p['blocking_gaps']}
        if not p['events']:
            return {'ready': False, 'blocked': False, 'blocking_gaps': [],
                    'delivery_notices': p['delivery_notices'],
                    'message': '今日生产安排可以确认；没有需要新生成的配送任务（已送达、已占用或无配送需求）。'}
        template = None
        if data.get('parameter_version_id'):
            require(data['parameter_version_id'] in self.owner.local_store.document_keys('parameters'), '参数版本不存在')
            template = self.owner.local_store.get_document('parameters', data['parameter_version_id'])
            tpl_regime = str(template['overlay_params'].get('parameter_regime')
                             or template['overlay_params'].get('scenario_kind') or 'synthetic').strip()
            require(tpl_regime in ('synthetic', 'field_trial', 'field_verified'),
                    '现场参数请明确选择「现场试算（field_trial）」或「全项已核实（field_verified）」版本后再生成求解快照',
                    'FIELD_REGIME_REQUIRED', 400)
        params = deepcopy(data.get('overlay_params') or (template or {}).get('overlay_params') or {})
        regime = str(params.get('parameter_regime') or params.get('scenario_kind') or 'synthetic').strip()
        require(regime in ('synthetic', 'field_trial', 'field_verified'),
                '现场参数请明确选择「现场试算（field_trial）」或「全项已核实（field_verified）」后再生成求解快照',
                'FIELD_REGIME_REQUIRED', 400)
        # Older synthetic presets kept routing defaults even when no map was selected.
        binding = params.get('map_binding')
        if regime == 'synthetic' and isinstance(binding, dict) and not str(binding.get('map_path') or '').strip():
            params.pop('map_binding')
        params['scenario_kind'] = regime
        params['parameter_regime'] = regime
        params['use_hourly_events'] = True
        params['use_hourly_windows'] = True
        cand_dest = params.setdefault('candidate_deliveries', {})
        if not isinstance(cand_dest, dict):
            cand_dest = {}
            params['candidate_deliveries'] = cand_dest
        for b_key, b_val in p['bindings'].items():
            prev_c = cand_dest.get(b_key)
            cand_dest[b_key] = {**(prev_c if isinstance(prev_c, dict) else {}), **b_val}
        self._auto_zone_deliveries(params, p['events'])
        # Use a separate workspace for metadata; only snapshots are shared with the viewer.
        builder = DeliveryWorkspace(self.owner.root)
        builder.mode, builder.sources = 'daily_manual', p['sources']
        builder._local_store = self.owner.local_store
        # Publish once, only after the task links and confirmed revision have been attached.
        result = builder._build_prepared_snapshot(p['mapping'], p['compiled'], p['case'], [1],
                    {'hourly_material_events': p['events']}, params)
        if result.get('ready'):
            record = builder.snapshots[result['snapshot_id']]
            by_id = {e['event_id']: e['daily_meta'] for e in p['events']}
            for task in record['provenance']['sidecar']['tasks']:
                meta = deepcopy(by_id[task['event_id']])
                meta['production_task_id'] = meta.pop('task_id')
                if not meta.get('delivery_name') and task.get('delivery_name'):
                    meta.pop('delivery_name', None)
                task.update(meta)
                task['car_label'] = f"{task['train_id']}-" + '/'.join(map(str, task['cars']))
            record['provenance']['overlay_params'] = deepcopy(params)
            confirmed_pid = data.get('confirmed_plan_id')
            record['provenance']['confirmed_plan_id'] = confirmed_pid
            if confirmed_pid:
                rev_val = p.get('confirmed_plan_revision')
                if rev_val is None:
                    plan_info = ProductionData(self.owner.local_store).plan_status(confirmed_pid)
                    rev_val = int(plan_info['revision']) if plan_info else None
                record['provenance']['confirmed_plan_revision'] = rev_val
            else:
                record['provenance']['confirmed_plan_revision'] = None
            if template:
                record['provenance']['parameter_version_id']=template['id']
                record['provenance']['solver']=template['solver']
            record['provenance']['daily_plan'] = {
                k: deepcopy(p[k]) for k in ('plan_date', 'trains', 'operations')
            }
            if isinstance(data.get('production_brief'), dict):
                record['provenance']['daily_plan']['production_brief'] = deepcopy(data['production_brief'])
            self.owner.snapshots[result['snapshot_id']] = record
            result = {'ready': True, 'blocked': False, **deepcopy(record)}
        return result

    def dispatch(self, route, data):
        if route == 'confirm':
            from persistence.production_repo import ProductionData
            state = deepcopy(data.get('state') or {})
            prepared = self.prepare(state)
            return ProductionData(self.owner.local_store).confirm_plan(state, prepared, data)
        if route == 'inspect-bom':
            return self.inspect_bom(data)
        if route == 'load':
            return self.load(data)
        if route == 'preview':
            return self.preview(data)
        if route == 'build-confirmed':
            return self.build_confirmed(data)
        if route == 'build':
            if not data.get('confirmed_plan_id'):
                from persistence.workbook_repo import bindings as current_bindings
                active_ids = {b['batch_id'] for b in current_bindings(self.owner.local_store)}
                for t in (data.get('trains') or []):
                    if not isinstance(t, dict):
                        continue
                    slot_src = (self.sources.get(t.get('slot')) or {}).get('result') or {}
                    mode = (t.get('source') or {}).get('source_mode') or slot_src.get('source_mode')
                    bid = t.get('batch_id') or slot_src.get('batch_id')
                    if (mode and mode != 'builtin_demo') or (bid and bid in active_ids):
                        require(False, '请先确认今日安排后再生成配送求解快照', 'PLAN_CONFIRM_REQUIRED', 409)
            return self.build(data)
        if route == 'save':
            self.prepare(data.get('state') or {})
            state = deepcopy(data['state'])
            state['draft_kind'] = 'daily_two_train_v1'
            return self.owner.save_draft({'draft_name': data.get('draft_name'), 'state': state})
        if route == 'rename-draft':
            return self.owner.rename_draft(data)
        if route == 'delete-draft':
            return self.owner.delete_draft(data)
        if route == 'restore':
            saved = self.owner._read_draft(data.get('draft_name'))
            state = deepcopy(saved['state'])
            require(state.get('draft_kind') in ('daily_two_train_v1', 'daily_multi_train_v1'), '此草稿不是当日排产计划草稿')
            from persistence.production_repo import ProductionData
            repo = ProductionData(self.owner.local_store)
            confirmed = state.get('confirmed_plan')
            if isinstance(confirmed, dict) and confirmed.get('plan_id'):
                plan = repo.plan_status(confirmed['plan_id'])
                require(plan and plan['status'] == 'confirmed',
                        '草稿关联计划已回顾、撤回或删除。请从待办池选择剩余工序，原草稿已保留。', 'PLAN_INACTIVE', 409)
                require(plan['revision'] == confirmed.get('revision'),
                        '计划已更新，不能用旧版草稿覆盖。请核对最新计划，原草稿已保留。', 'REVISION_CONFLICT', 409)
            old = self.sources.copy()
            loaded = []
            try:
                for t in state['trains']:
                    request = dict(t['source'], slot=t['slot'], train_id=t['train_id'])
                    if t.get('reconciliation_resolutions'):
                        request['reconciliation_resolutions'] = deepcopy(t['reconciliation_resolutions'])
                    if request.get('bom_confirmed') is False:
                        request.pop('bom_sheet', None)
                    from persistence.workbook_repo import bindings as current_bindings
                    bound=next((a for a in current_bindings(self.owner.local_store) if (a['batch_id']==request.get('batch_id') or not request.get('batch_id') and a['source_id']==t.get('source_id'))),None)
                    if bound:
                        require(all(request['sources'][k]['sha256']==bound[k+'_version_id'] for k in ('plan','bom')) and
                                request['plan_sheet']==bound['plan_sheet'] and request.get('bom_sheet',bound['bom_sheet'])==bound['bom_sheet'],
                                '草稿来源与现行版本不匹配，请重新核对')
                        request.update(bound)
                        t['batch_id']=bound['batch_id']
                    item = self.load(request)
                    require(all(item['sources'][k]['sha256'] == t['source']['sources'][k]['sha256'] for k in ('plan', 'bom')), '原始计划或BOM已改变，请重新载入核对，未恢复旧选择')
                    t['source_id'] = item['source_id']
                    loaded.append(item)
                prepared = self.prepare(state)
                current = repo.confirmation_current(prepared, confirmed)
            except Exception:
                self.sources = old
                raise
            return {'state': state, 'loaded': loaded, 'draft_name': saved['draft_name'], 'confirmation_current': current}
        raise DeliveryApiError('UNKNOWN_DELIVERY_ENDPOINT', '未知当日计划操作', status=404)
