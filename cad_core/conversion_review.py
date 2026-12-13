"""Evidence and decisions for the whole-drawing CAD review gate."""
from collections import Counter

from core.domain_model import require


PURPOSES = {'layout': '场地底稿', 'transport': '运输场地'}
CHECKS = ('scope', 'scale', 'obstacles', 'passages')


def make_packet(binding, purpose, requirements, drawing, draft, report):
    features = drawing.get('features', []) if drawing else []
    counts = Counter(f['label'] for f in features)
    evidence = {}
    for feature in features:
        label = feature['label']
        examples = evidence.setdefault(label, [])
        if len(examples) < 5:
            examples.append(dict(id=feature['id'], source_ref=feature['source_ref'],
                                 basis=feature.get('basis'), geometry_type=(feature.get('geometry') or {}).get('type')))
    issues = report.get('issues', [])
    blockers = [issue['code'] for issue in issues if issue.get('blocking')]
    cells = report.get('terrain_cells', {})
    anchors = [loc for loc in (draft or {}).get('locations', []) if loc['kind'] in ('workstation', 'access_point')]
    if draft is None:
        blockers.append('NO_VALID_MAP_DRAFT')
    if purpose == 'transport':
        if not counts['aisle'] or not cells.get('T_AISLE'):
            blockers.append('AISLE_EVIDENCE_REQUIRED')
        if len({(p['anchor']['col'], p['anchor']['row']) for p in anchors}) < 2:
            blockers.append('TRANSPORT_ANCHORS_REQUIRED')
    return dict(format='CadConversionReview', version='0.1', binding=binding,
                purpose=purpose, requirements=requirements, source=report.get('source'),
                frame=(drawing or {}).get('frame'), calibration=(drawing or {}).get('calibration'),
                checks=list(CHECKS), blockers=blockers, issues=issues, feature_counts=dict(counts),
                missing_geometry=dict(Counter(f['label'] for f in features if f.get('geometry') is None)),
                source_examples=evidence, terrain_cells=cells, anchors=anchors,
                openings=report.get('opening_checks', {}))


def check_decision(packet, decision):
    require(isinstance(decision, dict) and decision.get('format') == 'CadConversionDecision' and
            decision.get('version') == '0.1' and decision.get('binding') == packet['binding'],
            'CAD_AGENT_REVIEW_STALE', '判定与当前图纸、用途或转换结果不匹配，请重新导出审查资料')
    status = decision.get('status')
    require(status in ('approved', 'revise', 'reference_only'), 'CAD_AGENT_REVIEW_INVALID', '判定状态无效')
    checks = decision.get('checks')
    require(isinstance(checks, dict) and set(checks) == set(CHECKS),
            'CAD_AGENT_REVIEW_INVALID', '请提交范围、比例、障碍和通路四项结论')
    for key, item in checks.items():
        require(isinstance(item, dict) and item.get('status') in ('pass', 'fail', 'unknown') and
                isinstance(item.get('evidence'), str) and 0 < len(item['evidence'].strip()) <= 4000,
                'CAD_AGENT_REVIEW_INVALID', f'检查 {key} 缺少状态或可追溯证据')
    if status == 'approved':
        require(not packet['blockers'] and all(item['status'] == 'pass' for item in checks.values()),
                'CAD_AGENT_REVIEW_BLOCKED', '存在技术阻断或审查缺项，当前只能复核或返工')
    return dict(format=decision['format'], version=decision['version'], binding=decision['binding'],
                status=status, checks={key: dict(status=item['status'], evidence=item['evidence'].strip())
                                       for key, item in checks.items()})
