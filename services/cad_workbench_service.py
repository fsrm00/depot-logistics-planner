"""Resume reviewed CAD mappings and expose the middle-layer CAD pipeline service."""
import base64
from copy import deepcopy
import json
from pathlib import Path
from uuid import uuid4

from cad_core.bridge import decode, modules, raw_json, sha
from cad_core.conversion_review import PURPOSES, check_decision, make_packet
from core.domain_model import LayoutError, new_project, require
from core.storage_codec import load_project


class CadWorkbench:
    def __init__(self, root):
        self.root = Path(root)
        self.state = None
        self.result = None
        self.saved_path = None
        self.saved_revision = None
        self.history=[]
        from cad_core.source_jobs import SourceJobs
        self.source_jobs = SourceJobs(self.root)
        self.example_dir = self.root / 'checks' / 'cad-middle-20261109' / '示范车间语义归并-094257'

    def dispatch(self, action, data):
        try:
            if action in ('picker-start','picker-status','file-info','source-cancel'):
                method={'picker-start':'picker_start','picker-status':'picker_status','file-info':'file_info','source-cancel':'cancel'}[action]
                return getattr(self.source_jobs,method)(data)
            if action=='undo-edit':
                self.check(data)
                require(self.history,'CAD_UNDO_EMPTY','没有可以撤销的修改')
                revision=self.state['revision']+1
                self.state=self.history.pop()
                self.state['revision']=revision
                self.result=None
                return self.view()
            if action in ('layer-plan','layer-plan-clear','layer-review','layer-export','layer-proposal-check'):
                return getattr(self,action.replace('-','_'))(data)
            if action=='source-start':
                return self.source_jobs.start(data,self.state)
            if action=='source-status':
                return self.source_jobs.status(data)
            if action=='source-adopt':
                job=self.source_jobs.status(data)
                require(job['status']=='ready','CAD_SOURCE_NOT_READY','图纸尚未提取完成')
                require((self.state.get('id') if self.state else None)==job['initial_id'] and
                        (self.state.get('revision') if self.state else None)==job['initial_revision'],
                        'CAD_REVISION_CONFLICT','提取期间处理项目已改变，请保存当前项目后重新导入')
                self.load(dict(inventory_b64=base64.b64encode(Path(job['inventory_path']).read_bytes()).decode(),
                               mapping_b64=base64.b64encode(Path(job['mapping_path']).read_bytes()).decode()))
                self.state['source_import']={k:job[k] for k in ('source_name','source_sha256','evidence_path','scope_note')}
                return self.view()
            if action == 'agent-review':
                return self.agent_review(data)
            if action == 'fitting-generate':
                return self.fitting_generate(data)
            if action == 'raw-overlay-export':
                return self.raw_overlay_export(data)
            if action == 'apply-output-repair':
                return self.apply_output_repair(data)
            require(action in ('info', 'current', 'load', 'example', 'edit', 'configure', 'process', 'save', 'generate'),
                    'CAD_ACTION_UNKNOWN', '未知中间处理操作')
            return getattr(self, action)(data)
        except LayoutError:
            raise
        except (KeyError, ValueError, TypeError, AttributeError, ImportError, OverflowError) as error:
            raise LayoutError('CAD_WORKBENCH_INVALID', str(error)) from error

    def info(self, data):
        return dict(example_available=(self.example_dir / '带平面实体清单.json').exists(),**self.source_jobs.info())

    def current(self, data):
        return dict(workspace=self.view() if self.state else None, result=deepcopy(self.result),
                    saved_path=self.saved_path, saved_revision=self.saved_revision)

    def example(self, data):
        return self.load(dict(example=True))

    def check(self, data):
        require(self.state is not None and data.get('id') == self.state['id'] and
                data.get('revision') == self.state['revision'], 'CAD_REVISION_CONFLICT', '处理项目已改变，请重新载入当前状态')

    def load(self, data):
        mapper, _, converter = modules(self.root)
        if data.get('example'):
            require((self.example_dir / '带平面实体清单.json').exists(), 'CAD_EXAMPLE_MISSING', '本机未找到原示范车间中间成果，请手动选择文件')
            inventory_raw = (self.example_dir / '带平面实体清单.json').read_bytes()
            mapping_raw = (self.example_dir / '带平面映射规则.json').read_bytes()
            bundle = dict(mode='inventory', inventory_b64=base64.b64encode(inventory_raw).decode(),
                          mapping=json.loads(mapping_raw.decode('utf-8-sig')), reviews={})
        elif data.get('bundle_b64'):
            bundle = json.loads(decode(data['bundle_b64']).decode('utf-8-sig'))
            require(bundle.get('format') == 'CadWorkbench' and bundle.get('version') == '0.1',
                    'CAD_BUNDLE_VERSION', '不是本工作台处理项目')
        elif data.get('standard_b64'):
            bundle = dict(mode='standard', standard=json.loads(decode(data['standard_b64']).decode('utf-8-sig')), reviews={})
        else:
            bundle = dict(mode='inventory', inventory_b64=data['inventory_b64'],
                          mapping=json.loads(decode(data['mapping_b64']).decode('utf-8-sig')), reviews={})
        require(bundle.get('mode') in ('inventory', 'standard') and isinstance(bundle.get('reviews'), dict),
                'CAD_BUNDLE_INVALID', '处理项目结构无效')
        if bundle['mode'] == 'inventory':
            raw = decode(bundle['inventory_b64'])
            inventory = json.loads(raw.decode('utf-8-sig'))
            mapping = bundle['mapping']
            require(mapping['inventory_sha256'] == sha(raw), 'CAD_INVENTORY_HASH_MISMATCH', '规则绑定的实体清单哈希不一致，请选择同批次清单和规则')
            mapper.map_entities(inventory, mapping, sha(raw), sha(raw_json(mapping)), False)
        else:
            converter.validate_standard(bundle['standard'])
            require('cleaning' not in bundle['standard'], 'CAD_ALREADY_CLEANED',
                    '请载入归并前 StandardDrawing，或实体清单与规则，以便保留归并成员和重新清洗')
        self.state = dict(format='CadWorkbench', version='0.1', id=uuid4().hex, revision=0,
                          **{key: deepcopy(bundle[key]) for key in ('mode', 'reviews', 'inventory_b64', 'mapping', 'standard','source_import','layer_plan') if key in bundle})
        self.result = None
        self.saved_path = None
        self.saved_revision = None
        self.history=[]
        return self.view()

    def items(self, effective=True):
        mapper, _, _ = modules(self.root)
        state = self.state
        if state['mode'] == 'standard':
            result=[dict(id=f['id'], layer=f['source_ref']['layer'], type=f['source_ref']['type'],
                         geometry=deepcopy(f['geometry']), plane_m=f.get('plane_m'), in_scope=True,
                         rule={key: deepcopy(f[key]) for key in ('label','name','basis','reason','merge_group','width_m') if key in f},
                         review=state['reviews'].get(f['id'], 'pending'), source=deepcopy(f.get('source_refs', [f['source_ref']])))
                    for f in state['standard']['features']]
            if effective:
                from cad_core.layers import effective_rules
                for item,rule in zip(result,[i['rule'] for i in result]):
                    rules=effective_rules([item],[],state.get('layer_plan',{}))
                    if rules:
                        item['rule']={**rule,**{k:v for k,v in rules[0].items() if k not in ('id','match')}}
            return result
        inventory = json.loads(decode(state['inventory_b64']).decode('utf-8-sig'))
        mapping = state['mapping']
        scope = set(mapping.get('entity_ids', [e['id'] for e in inventory['entities']]))
        result = []
        candidates=mapper.rule_index(mapping['rules'])
        for e in inventory['entities']:
            status, ids, rule = mapper.decide(e, candidates(e))
            result.append(dict(id=e['id'], layer=e['layer'], type=e['type'], geometry=e.get('geometry'),
                               text=e.get('text'), block_name=e.get('block_name'), visible=e.get('visible'), in_scope=e['id'] in scope, decision=status, rule_ids=ids,
                               rule=deepcopy(rule or {}), review=state['reviews'].get(e['id'], 'pending'),
                               source=dict(handle=e.get('handle', e['id']), instance_path=e.get('instance_path', []))))
        if effective and state.get('layer_plan'):
            from cad_core.layers import effective_rules
            candidates=mapper.rule_index(effective_rules(result,mapping['rules'],state['layer_plan']))
            for item in result:
                status,ids,rule=mapper.decide(item,candidates(item))
                item.update(decision=status,rule_ids=ids,rule=deepcopy(rule or {}))
        return result

    def view(self):
        state = self.state
        config = state['mapping']['grid'] if state['mode'] == 'inventory' else dict(
            state['standard']['calibration'], columns=state['standard']['frame']['extent_m'][0],
            rows=state['standard']['frame']['extent_m'][1])
        items=self.items()
        from cad_core.layers import overview
        from cad_core.overlay_board import raw_overlay_info
        inventory=json.loads(decode(state['inventory_b64']).decode('utf-8-sig')) if state['mode']=='inventory' else {}
        return dict(id=state['id'], revision=state['revision'], mode=state['mode'], items=items, can_undo=bool(self.history),
                    layer_plan=deepcopy(state.get('layer_plan',{})),layer_overview=overview(items,state.get('layer_plan',{}),inventory.get('layers'),inventory.get('capture')),
                    raw_overlay_info=raw_overlay_info(state, inventory if state['mode']=='inventory' else None, root=self.root),
                    config=deepcopy(config), source_import=deepcopy(state.get('source_import')),
                    name=(state['mapping'] if state['mode'] == 'inventory' else state['standard'])['name'],
                    note='历史规则和范围原样载入；复核状态未记载时保持待核，不自动认定为正式语义。')

    def edit(self, data):
        self.check(data)
        changes = data['changes']
        require(isinstance(changes, dict) and changes.keys() <= {'label','name','basis','reason','merge_group','width_m','review'},
                'CAD_EDIT_INVALID', '修改字段无效')
        _, _, converter = modules(self.root)
        if 'label' in changes:
            require(changes['label'] in converter.LABELS, 'CAD_LABEL_INVALID', '用途标签无效')
        if 'review' in changes:
            require(changes['review'] in ('pending','candidate','confirmed'), 'CAD_REVIEW_INVALID', '复核状态无效')
        ids = data['entity_ids']
        available = {item['id']: item for item in self.items()}
        require(isinstance(ids, list) and ids and len(set(ids)) == len(ids) and all(i in available and available[i]['in_scope'] for i in ids),
                'CAD_EDIT_SCOPE', '请选择既有处理范围内的实体；本轮不自动扩大原范围')
        updated = deepcopy(self.state)
        replacements=[]
        for identifier in ids:
            rule = deepcopy(available[identifier]['rule'])
            for key, value in changes.items():
                if key == 'review':
                    updated['reviews'][identifier] = value
                elif value is None or value == '':
                    rule.pop(key, None)
                else:
                    rule[key] = value
            if 'review' in changes and changes['review'] == 'confirmed':
                require(isinstance(rule.get('basis') or rule.get('reason'), str) and bool((rule.get('basis') or rule.get('reason')).strip()),
                        'CAD_REVIEW_BASIS_REQUIRED', '确认语义时须填写核实依据')
            if updated['mode'] == 'inventory':
                rule.update(id='workbench-' + identifier, match=dict(id=identifier))
                replacements.append(rule)
            else:
                feature = next(f for f in updated['standard']['features'] if f['id'] == identifier)
                for key in ('label','name','basis','reason','merge_group','width_m'):
                    if key in rule:
                        feature[key] = rule[key]
                    else:
                        feature.pop(key, None)
        if updated['mode']=='inventory':
            selected_ids=set(ids)
            updated['mapping']['rules']=[r for r in updated['mapping']['rules'] if r['match'].get('id') not in selected_ids]+replacements
        updated['revision'] += 1
        self.history.append(deepcopy(self.state))
        self.state = updated
        self.result = None
        return self.view()

    def configure(self, data):
        self.check(data)
        self.history.append(deepcopy(self.state))
        # Full calibration object is returned by view; unknown retained fields survive edits.
        config = deepcopy(data['config'])
        if self.state['mode'] == 'inventory':
            self.state['mapping']['grid'] = config
            self.state['mapping']['name'] = data['name']
        else:
            self.state['standard']['calibration'].update({k:v for k,v in config.items() if k not in ('columns','rows')})
            self.state['standard']['frame']['extent_m'] = [config['columns'], config['rows']]
            self.state['standard']['name'] = data['name']
        self.state['revision'] += 1
        self.result = None
        return self.view()

    def layer_selection(self,data):
        layers=data.get('layers')
        require(isinstance(layers,list) and layers and len(layers)==len(set(layers)) and all(isinstance(n,str) for n in layers),
                'CAD_LAYER_SELECTION','请勾选至少一个源图层')
        kind=data.get('entity_type','')
        require(isinstance(kind,str),'CAD_LAYER_TYPE','对象类型无效')
        layer_set=set(layers)
        items=self.items(False)
        chosen=[i for i in items if i['layer'] in layer_set and (not kind or i['type']==kind)]
        require(chosen and layer_set<={i['layer'] for i in items},'CAD_LAYER_SELECTION','所选图层或类型无对象，请重新选择')
        return chosen

    def layer_assignment(self,data):
        from cad_core.layers import DISPOSITIONS
        name=data.get('group_name','').strip()
        basis=data.get('basis','').strip()
        label=data.get('label','')
        require(0<len(name)<=100 and not any(ord(c)<32 for c in name),'CAD_LAYER_GROUP','填写工作组名称（最多100字）')
        require(0<len(basis)<=2000,'CAD_LAYER_BASIS','请记录图面判断依据；排除时说明原因')
        require(data.get('disposition') in DISPOSITIONS,'CAD_LAYER_DISPOSITION','选择保留、参考、排除或待确认')
        require(label in ('','ground','wall','column','obstacle','reference','wall_reference','aisle_reference'),
                'CAD_LAYER_LABEL','图层整合用途无效')
        return dict(group_name=name,basis=basis,label=label,disposition=data['disposition'],visual_checked=True)

    def layer_plan(self,data):
        self.check(data)
        chosen=self.layer_selection(data)
        assignment=self.layer_assignment(data)
        require(data.get('visual_checked') is True,'CAD_LAYER_VISUAL_REQUIRED','先从图面核对本组，再确认应用')
        require(any(i['in_scope'] for i in chosen),'CAD_EDIT_SCOPE','所选对象均在原处理范围外，只能预览')
        from cad_core.layers import plan_key
        updated=deepcopy(self.state)
        plan=updated.setdefault('layer_plan',{})
        if not data.get('entity_type'):
            plan={k:v for k,v in plan.items() if json.loads(k)[0] not in data['layers']}
            updated['layer_plan']=plan
        for layer in data['layers']:
            plan[plan_key(layer,data.get('entity_type',''))]=deepcopy(assignment)
        if assignment['disposition'] in ('reference','exclude') or assignment['label']:
            for item in chosen:
                if item['in_scope']:
                    updated['reviews'][item['id']]='candidate'
        self.history.append(deepcopy(self.state))
        updated['revision']+=1
        self.state=updated
        self.result=None
        return self.view()

    def layer_plan_clear(self,data):
        self.check(data)
        self.layer_selection(data)
        self.history.append(deepcopy(self.state))
        self.state['layer_plan']={k:v for k,v in self.state.get('layer_plan',{}).items() if json.loads(k)[0] not in data['layers']}
        self.state['revision']+=1
        self.result=None
        return self.view()

    def layer_review(self,data):
        self.check(data)
        view=self.view()
        source=json.loads(decode(self.state['inventory_b64']).decode('utf-8-sig'))['source'] if self.state['mode']=='inventory' else self.state['standard']['source']
        return dict(format='CadLayerReview',version='0.1',id=view['id'],revision=view['revision'],
            source_name=(view['source_import'] or {}).get('source_name') or source.get('file_name',view['name']),
            source_sha256=source['sha256'],overview=view['layer_overview'],layer_plan=view['layer_plan'],
            instructions=['统计和来源是事实，suggestion是规则候选；结合图册和原CAD复核。',
                '缺几何不是空层，未展开块/未追踪填充须回查，不得按层名直接排除。',
                '混用层可按entity_type拆分；工作组不会自动成为几何归并组。',
                '请输出CadLayerProposal，逐组给出layers/entity_type/group_name/disposition/basis/label；用户图面确认后逐组应用。'],
            proposal_template=dict(format='CadLayerProposal',version='0.1',id=view['id'],revision=view['revision'],source_sha256=source['sha256'],groups=[]))

    def layer_export(self,data):
        packet=self.layer_review(data)
        from cad_core.layers import contact_sheet
        folder=self.root/'projects/cad-layer-reviews'/self.state['id']/(str(self.state['revision'])+'-'+uuid4().hex[:8])
        folder.mkdir(parents=True)
        path=folder/'图层审查资料.json'
        path.write_bytes(raw_json(packet))
        atlas=folder/'图层抽样图册.html'
        atlas.write_text(contact_sheet(packet),encoding='utf-8')
        return dict(path=str(path),atlas_path=str(atlas),packet=packet)

    def layer_proposal_check(self,data):
        self.check(data)
        packet=self.layer_review(data)
        proposal=data['proposal']
        require(proposal.get('format')=='CadLayerProposal' and proposal.get('version')=='0.1' and
                all(proposal.get(k)==packet[k] for k in ('id','revision','source_sha256')),
                'CAD_LAYER_PROPOSAL_STALE','建议不是当前图纸或版本；请重新导出审查资料')
        groups=proposal.get('groups')
        require(isinstance(groups,list) and 0<len(groups)<=500,'CAD_LAYER_PROPOSAL','建议分组为空或过多')
        checked=[]
        for group in groups:
            chosen=self.layer_selection(group)
            checked.append(dict(self.layer_assignment(group),layers=group['layers'],entity_type=group.get('entity_type',''),count=len(chosen),visual_checked=False))
        return dict(groups=checked,note='仅校验建议；尚未应用，需逐组查看和确认。')

    def process(self, data):
        self.check(data)
        self.result = None
        kind = data.get('output_kind', 'reference')
        require(kind in ('reference','formal'), 'CAD_OUTPUT_KIND', '请选择参考对照或正式场地')
        purpose = data.get('review_purpose', 'layout')
        requirements = data.get('review_requirements', '')
        require(purpose in PURPOSES and isinstance(requirements, str) and len(requirements) <= 2000,
                'CAD_REVIEW_PURPOSE', '请选择审查用途，审查要求最多 2000 字')
        mapper, cleaner, converter = modules(self.root)
        if self.state['mode'] == 'inventory':
            raw = decode(self.state['inventory_b64'])
            mapping=deepcopy(self.state['mapping'])
            if self.state.get('layer_plan'):
                from cad_core.layers import effective_rules
                mapping['rules']=effective_rules(self.items(False),mapping['rules'],self.state['layer_plan'])
            report, standard = mapper.map_entities(json.loads(raw.decode('utf-8-sig')), mapping,
                                                    sha(raw), sha(raw_json(mapping)), True)
            report['source_mapping_sha256']=sha(raw_json(self.state['mapping']))
        else:
            standard = deepcopy(self.state['standard'])
            effective={i['id']:i['rule'] for i in self.items()}
            for feature in standard['features']:
                feature.update({k:v for k,v in effective[feature['id']].items() if k not in ('id','match')})
            standard['features']=[f for f in standard['features'] if f['label']!='ignore']
            report = dict(version='0.1', source=standard['source'], inventory_sha256=standard['inventory_sha256'],
                          mapping_sha256=standard['mapping_sha256'], issues=deepcopy(standard['issues']))
        report['layer_plan']=deepcopy(self.state.get('layer_plan',{}))
        def finish(before, after, cleaning, draft=None, project=None):
            result = dict(ready=project is not None, result_id=uuid4().hex, revision=self.state['revision'],
                          output_kind=kind, report=report, cleaning=cleaning, before=before, after=after,
                          draft=draft, project=project)
            if kind == 'formal':
                binding = dict(project_id=self.state['id'], revision=result['revision'], result_id=result['result_id'],
                               source_sha256=report['source']['sha256'], cleaned_sha256=sha(raw_json(after)) if after else None,
                               draft_sha256=report.get('draft_sha256'), purpose=purpose,
                               requirements_sha256=sha(requirements.strip().encode('utf-8')))
                result['agent_packet'] = make_packet(binding, purpose, requirements.strip(), after, draft, report)
                result['agent_decision'] = None
            self.result = result
            return deepcopy(result)

        if standard is None:
            return finish(None, None, None)
        before = deepcopy(standard)
        try:
            after, cleaning = cleaner.clean(standard, sha(raw_json(standard)))
            cleaning['output_sha256'] = sha(raw_json(after))
        except (ValueError, TypeError, KeyError, ImportError) as error:
            report['issues'].append(dict(code='CLEANING_BLOCKED', detail=str(error), blocking=True))
            return finish(before, None, None)
        if kind == 'formal':
            pending = [f['id'] for f in before['features'] if f['label'] not in converter.REFERENCE and self.state['reviews'].get(f['id']) != 'confirmed']
            if pending:
                report['issues'].append(dict(code='SEMANTICS_UNCONFIRMED', blocking=True, entity_ids=pending,
                                             detail='正式场地所用语义必须逐项确认；候选或待核不能作为正式地形'))
                return finish(before, after, cleaning)
        draft = converter.project(after, sha(raw_json(after)), report, reference_preview=kind == 'reference')
        if draft is None:
            return finish(before, after, cleaning)
        from cad_core.map_draft_codec import validate_draft, build_project
        checked = validate_draft(draft)
        project = build_project(checked, new_project(checked['project_name'], **checked['grid']), sha(raw_json(draft)))
        project['layout']['extensions']['map_import']['cad'] = dict(report_sha256=sha(raw_json(report)),
            inventory_sha256=report['inventory_sha256'], mapping_sha256=report['mapping_sha256'],
            standard_sha256=report['standard_sha256'], feature_grid_spans=report['feature_grid_spans'],
            merged_sources=report.get('merged_sources', {}))
        if kind == 'reference':
            project['layout']['extensions']['drawing_geometry'] = report['drawing_geometry']
        project['layout']['extensions']['map_import']['workbench'] = dict(
            version='0.1', project_id=self.state['id'], revision=self.state['revision'],
            bundle_sha256=sha(raw_json(self.state)), output_kind=kind)
        project = load_project(raw_json(project))
        return finish(before, after, cleaning, draft, project)

    def agent_review(self, data):
        self.check(data)
        result = self.result
        require(result is not None and data.get('result_id') == result['result_id'] and
                result['revision'] == self.state['revision'] and 'agent_packet' in result and not result.get('output_path'),
                'CAD_AGENT_REVIEW_STALE', '请先处理当前正式场地预览；已生成的成果需重新处理后再审查')
        decision = check_decision(result['agent_packet'], data.get('decision'))
        result['agent_decision'] = decision
        return deepcopy(decision)

    def fitting_generate(self, data):
        self.check(data)
        result = self.result
        packet = data['packet']
        require(result is not None and result.get('after') and data.get('result_id') == result['result_id'] and
                packet.get('result_id') == result['result_id'] and packet.get('revision') == self.state['revision'] and
                packet.get('workspace_id') == self.state['id'] and packet.get('source') == result['after']['source'],
                'CAD_RESULT_STALE', '选层结果已过期，请重新清洗并选择')
        mode = data.get('mode', 'native')
        require(mode in ('native', 'reference'), 'CAD_FITTING_INVALID', '请选择导入方式')
        if mode == 'native':
            from cad_core.script_pipeline import build_script_output
            project, native_report = build_script_output(packet, data.get('cell_rules'))
        else:
            from cad_core.fitting import build_fitting_project
            project = build_fitting_project(packet)
            native_report = None
        identifier = uuid4().hex
        folder = self.root / 'projects/cad-fitting' / self.state['id'] / identifier
        folder.mkdir(parents=True)
        for name, content in [('所选拟合图层',packet),('系统图纸',project)]:
            (folder/(name+'.json')).write_bytes(raw_json(content))
        if native_report is not None:
            (folder/'原生对象转换报告.json').write_bytes(raw_json(native_report))
        path = folder/'系统图纸.json'
        require(load_project(path.read_bytes()) == project, 'CAD_SAVE_FAILED', '系统图纸回读失败')
        repair_task = None
        if mode == 'native':
            repair_task = dict(format='CadPostOutputRepairTask', version='0.1',
                               stage='after_script_output', input_path=str(path.resolve()),
                               input_sha256=sha(path.read_bytes()), reference_path=str((folder/'所选拟合图层.json').resolve()),
                               report_path=str((folder/'原生对象转换报告.json').resolve()),
                               plan_format='CadAgentRepairPlan', plan_version='0.1',
                               instruction='对已输出图纸做图面整改；通道在两侧边线之间；保留墙、坑和作业区；无依据部分列unresolved')
            (folder/'输出后Agent整改任务.json').write_bytes(raw_json(repair_task))
        self.result = dict(result, result_id=identifier, output_kind='reference', project=project,
                           output_path=str(path), ready=True, agent_decision=None, native_report=native_report,
                           repair_task=repair_task)
        return dict(path=str(path), evidence_path=str(folder), project=deepcopy(project),
                    mode=mode, native_report=native_report, repair_task=repair_task)

    def raw_overlay_export(self, data):
        self.check(data)
        from cad_core.overlay_board import RAW_OVERLAY_DIR, build_raw_overlay, compact_json

        export_mode = data.get('export_mode', 'vector_layers')
        packet = build_raw_overlay(
            self.state,
            root=self.root,
            layers=data.get('layers'),
            include_hidden=bool(data.get('include_hidden', False)),
            from_source_dxf=bool(data.get('from_source_dxf', False)),
            export_mode=export_mode,
            calibration_override=data.get('calibration_override'),
        )
        identifier = uuid4().hex
        folder = self.root / RAW_OVERLAY_DIR / self.state['id'] / identifier
        folder.mkdir(parents=True)
        path = folder / '原始DWG叠加图层.json'
        path.write_bytes(compact_json(packet))
        require(
            json.loads(path.read_text(encoding='utf-8-sig')) == packet,
            'CAD_SAVE_FAILED',
            '原始 DWG 叠加图层回读失败',
        )
        return dict(
            path=str(path),
            rel_path=str(path.relative_to(self.root)).replace('\\', '/'),
            overlay_id=packet['overlay_id'],
            export_mode=packet.get('mode', export_mode),
            stats=packet['stats'],
            frame=packet['frame'],
            source=packet['source'],
            packet=packet,
        )

    def apply_output_repair(self, data):
        self.check(data)
        result = self.result
        require(result is not None and result.get('output_path') and result.get('repair_task') and
                result['result_id'] == data.get('result_id'),
                'CAD_RESULT_STALE', '先输出当前脚本图纸，再载入对应的Agent整改补丁')
        task = result['repair_task']
        require(task['input_path'] == str(Path(result['output_path']).resolve()),
                'CAD_REPAIR_ALREADY_APPLIED', '此输出已整改，请对新的输出图纸重新审查')
        source = Path(task['input_path'])
        raw = source.read_bytes()
        require(sha(raw) == task['input_sha256'], 'CAD_RESULT_STALE', '输出图纸已变化，请重新生成整改任务')
        from cad_core.agent_repair import apply_repair_plan
        project, report = apply_repair_plan(load_project(raw), data['plan'], sha(raw))
        identifier = uuid4().hex
        folder = source.parent / ('Agent整改-' + identifier)
        folder.mkdir()
        path = folder / 'Agent整改图纸.json'
        project['project_id'] = uuid4().hex
        project['layout']['id'] = uuid4().hex
        project['layout']['extensions']['cad_pipeline']['agent_stage'] = 'repaired_pending_review'
        for name, content in [('Agent整改图纸', project), ('Agent整改计划', data['plan']), ('Agent整改报告', report)]:
            (folder / (name + '.json')).write_bytes(raw_json(content))
        require(load_project(path.read_bytes()) == project, 'CAD_SAVE_FAILED', '整改图纸回读失败')
        self.result = dict(result, result_id=identifier, project=project, output_path=str(path),
                           repair_report=report)
        return dict(path=str(path), evidence_path=str(folder), project=deepcopy(project), mode='native',
                    native_report=result['native_report'], repair_task=task, repair_report=report)

    def save(self, data):
        self.check(data)
        folder = self.root / 'projects/cad-workbench' / self.state['id']
        folder.mkdir(parents=True, exist_ok=True)
        path = folder / ('处理项目-r' + str(self.state['revision']) + '-' + uuid4().hex[:8] + '.json')
        bundle = deepcopy(self.state)
        with path.open('xb') as out:
            out.write(raw_json(bundle))
        require(json.loads(path.read_text(encoding='utf-8-sig')) == bundle, 'CAD_SAVE_FAILED', '处理项目回读失败')
        self.saved_path = str(path)
        self.saved_revision = self.state['revision']
        return dict(path=str(path), bundle=bundle, sha256=sha(path.read_bytes()))

    def generate(self, data):
        self.check(data)
        require(self.result is not None and self.result['ready'] and data.get('result_id') == self.result['result_id'] and
                self.result['revision'] == self.state['revision'], 'CAD_RESULT_STALE', '处理设置已修改，请重新清洗与预览')
        require(self.result['output_kind']=='reference' or data.get('review_confirmed') is True,
                'CAD_VISUAL_REVIEW_REQUIRED', '生成正式场地前请确认已对照图形、来源和关键位置')
        if self.result['output_kind'] == 'formal':
            decision = self.result['agent_decision']
            require(decision is not None and decision['status'] == 'approved',
                    'CAD_AGENT_REVIEW_REQUIRED', '先提交当前结果的整图 Agent 判定，返工或仅作参考的结果不能正式生成')
        folder = self.root / 'projects/cad-workbench' / self.state['id'] / self.result['result_id']
        folder.mkdir(parents=True, exist_ok=True)
        evidence = [('处理项目',self.state), ('归并前标准图形',self.result['before']), ('归并后标准图形',self.result['after']),
                            ('清洗报告',self.result['cleaning']), ('转换报告',self.result['report']),
                            ('MapDraft',self.result['draft']), ('系统视图',self.result['project'])]
        if self.result['output_kind'] == 'formal':
            evidence.extend([('整图审查资料', self.result['agent_packet']), ('整图Agent判定', decision)])
        for name, value in evidence:
            path = folder / (name + '.json')
            raw = raw_json(value)
            if path.exists():
                require(path.read_bytes() == raw, 'CAD_OUTPUT_CHANGED', '既有输出已改变，请保留并重新处理')
            else:
                with path.open('xb') as out:
                    out.write(raw)
        project_path = folder / '系统视图.json'
        require(load_project(project_path.read_bytes()) == self.result['project'], 'CAD_SAVE_FAILED', '场地回读失败')
        self.result['output_path'] = str(project_path)
        return dict(path=str(project_path), evidence_path=str(folder), project=deepcopy(self.result['project']))
