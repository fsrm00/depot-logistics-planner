"""Portal overview and recent-work index for the three-domain entry pages.

Read-only: this module never writes business tables, project files or source
workbooks.  It reuses the existing persistent indexes and statistics
(``ProductionData`` / ``delivery documents`` / saved CAD bundles) and only
returns lightweight summaries for the home page and domain pages.
"""
from __future__ import annotations

import base64
import json
from datetime import date, datetime, time, timezone
from decimal import Decimal
from pathlib import Path
from urllib.parse import quote
from uuid import uuid4
from zoneinfo import ZoneInfo

from core.editor_commands import Editor
from persistence.local_store import DataError, require
from core.storage_codec import fingerprint, load_project


SHANGHAI = ZoneInfo('Asia/Shanghai')
TODAY_FORMAT = '%Y-%m-%d'

# Directories under projects/ that hold technical output, not editable map
# projects.  Skipping them keeps the scan bounded (projects/ is > 1 GB).
PROJECT_SCAN_SKIP = {
    'business',
    'cad-workbench',
    'cad-fitting',
    'cad-layer-reviews',
    'cad-raw-overlays',
    'delivery_drafts',
    'cad-pipeline-independent',
}

PROJECT_TRAIN_CAPACITY = 43


def project_progress(archived_batches):
    # A second overhaul of the same train is another batch, not another train.
    ids = {str(b['train_id']).strip().removesuffix('车').strip().zfill(2)
           for b in archived_batches if str(b.get('train_id') or '').strip()}
    count = len(ids)
    return {'capacity': PROJECT_TRAIN_CAPACITY, 'archived_trains': count,
            'remaining_trains': max(0, PROJECT_TRAIN_CAPACITY - count),
            'percent': round(100 * min(count, PROJECT_TRAIN_CAPACITY) / PROJECT_TRAIN_CAPACITY, 2)}


PLAN_STATUS = {
    'confirmed': '已确认安排',
    'reviewed': '已确认并回顾',
    'withdrawn': '已撤回',
}
DAILY_DRAFT_KINDS = frozenset({'daily_two_train_v1', 'daily_multi_train_v1'})

DOMAIN_NAMES = {
    'foundation': '基础信息导入',
    'production': '生产安排',
    'logistics': '物流规划',
}


def today():
    return datetime.now(SHANGHAI).date().isoformat()


def local_iso(raw):
    """UTC ISO string from the store -> Asia/Shanghai display time."""
    if isinstance(raw, datetime):
        value = raw
    else:
        try:
            value = datetime.fromisoformat(str(raw))
        except (TypeError, ValueError):
            return None
    if value.tzinfo is None:
        value = value.replace(tzinfo=timezone.utc)
    return value.astimezone(SHANGHAI).isoformat(timespec='seconds')


def file_time(path):
    try:
        return datetime.fromtimestamp(path.stat().st_mtime, SHANGHAI).isoformat(timespec='seconds')
    except OSError:
        return None


def file_day(path):
    try:
        return datetime.fromtimestamp(path.stat().st_mtime, SHANGHAI).date().isoformat()
    except OSError:
        return None


def issue(exc):
    return {
        'status': 'error',
        'message': str(exc) or exc.__class__.__name__,
        'code': str(getattr(exc, 'code', '') or ''),
    }


def _text(value):
    return str(value or '').strip()


class PortalWorkspace:
    """Owner-scoped read model; no global state beyond an in-memory summary cache."""

    def __init__(self, owner):
        self.owner = owner
        self.root = Path(owner.delivery.root)
        self._snapshot_cache = {}

    # ------------------------------------------------------------------ #
    # bootstrap / overview
    # ------------------------------------------------------------------ #
    def bootstrap(self):
        from persistence.local_store import ENV_MODE_LABELS
        day = date.fromisoformat(today())
        store = self.owner.delivery.local_store
        mode = store.env_mode()
        return {
            'version': '0.1.0',
            'date': day.isoformat(),
            'weekday': '一二三四五六日'[day.weekday()],
            'timezone': 'Asia/Shanghai',
            'env_mode': mode,
            'env_mode_label': ENV_MODE_LABELS.get(mode, mode),
            'dataset_label': store.get_metadata('dataset_label') or '',
            'database_id': store.database_id,
            'restart_required': store.restored,
            'domains': [
                {'id': 'foundation', 'name': DOMAIN_NAMES['foundation'], 'path': '/foundation',
                 'description': 'CAD 导入整理、场地图纸/点位、计划与 BOM 导入核对'},
                {'id': 'production', 'name': DOMAIN_NAMES['production'], 'path': '/production',
                 'description': '当日多车排期、待办池、完成回顾、完成日历、车辆整体进度'},
                {'id': 'logistics', 'name': DOMAIN_NAMES['logistics'], 'path': '/logistics',
                 'description': '配送需求和参数、求解/校验、地图时间轴回放、已保存方案'},
            ],
        }

    def overview(self, data):
        from persistence.local_store import ENV_MODE_LABELS
        day = self._day(data.get('date'))
        overall = self._overall()
        store = self.owner.delivery.local_store
        mode = store.env_mode()
        return {
            'date': day,
            'weekday': '一二三四五六日'[date.fromisoformat(day).weekday()],
            'timezone': 'Asia/Shanghai',
            'env_mode': mode,
            'env_mode_label': ENV_MODE_LABELS.get(mode, mode),
            'dataset_label': store.get_metadata('dataset_label') or '',
            'generated_at': datetime.now(SHANGHAI).isoformat(timespec='seconds'),
            'overall': overall,
            'day': {
                'production': self._day_production(day),
                'actual': self._day_actual(day),
                'logistics': self._day_logistics(day),
            },
            'domains': {
                'foundation': self._domain_foundation(),
                'production': self._domain_production(overall),
                'logistics': self._domain_logistics(),
            },
            'notes': [
                '整体进度只按已确认回顾去重统计；自然日跨度不是完成率。',
                '没有确认记录显示为“无记录”，不推断为未完成。',
                '合成/案例数据在条目上单独标识，不与真实业务数据混同。',
            ],
        }

    def _day(self, raw):
        text = _text(raw) or today()
        try:
            return date.fromisoformat(text).isoformat()
        except ValueError:
            raise DataError('DATE_REQUIRED', '请选择有效日期') from None

    def _overall(self):
        try:
            result = self.owner.production_data.vehicle_progress({'train_ids': [], 'batch_ids': {}})
        except Exception as exc:  # one block must not blank the whole portal
            return issue(exc)
        rows = result.get('rows') or []
        if not rows:
            return {'status': 'empty', 'rows': [], 'trains': 0, 'total': 0, 'completed': 0,
                    'remaining': 0, 'unreported': 0, 'unknown_tasks': 0, 'optional_tasks': 0,
                    'percent': None,
                    'message': '暂无检修批次或车辆记录，尚不能计算整体进度。'}
        totals = {
            'trains': len(rows),
            'total': sum(int(row.get('total') or 0) for row in rows),
            'completed': sum(int(row.get('completed') or 0) for row in rows),
            'remaining': sum(int(row.get('remaining') or 0) for row in rows),
            'unreported': sum(int(row.get('unreported') or 0) for row in rows),
            'unknown_tasks': sum(int(row.get('unknown_tasks') or 0) for row in rows),
            'optional_tasks': sum(int(row.get('optional_tasks') or 0) for row in rows),
        }
        spans = [row for row in rows if row.get('start_date') and row.get('end_date')]
        start = min((row['start_date'] for row in spans), default=None)
        end = max((row['end_date'] for row in spans), default=None)
        span_days = None
        if start and end:
            span_days = (date.fromisoformat(end) - date.fromisoformat(start)).days + 1
        total = totals['total']
        payload = {
            **totals,
            'percent': round(totals['completed'] * 100 / total, 1) if total else None,
            'start_date': start,
            'end_date': end,
            'span_days': span_days,
            'basis': result.get('basis'),
            'rows': [{
                'train_id': row.get('train_id'),
                'batch_id': row.get('batch_id'),
                'batch_label': row.get('batch_label'),
                'batch_status': row.get('batch_status'),
                'created_at': row.get('created_at'),
                'last_actual_date': row.get('last_actual_date'),
                'completed_date': row.get('completed_date'),
                'delivered_date': row.get('delivered_date'),
                'source_modes': row.get('source_modes') or [],
                'total': row.get('total'),
                'completed': row.get('completed'),
                'remaining': row.get('remaining'),
                'unreported': row.get('unreported'),
                'unknown_tasks': row.get('unknown_tasks'),
                'percent': row.get('percent'),
                'has_actual': bool(row.get('total')) and int(row.get('unreported') or 0) < int(row.get('total') or 0),
                'status': row.get('status'),
                'start_date': row.get('start_date'),
                'end_date': row.get('end_date'),
                'duration_days': row.get('duration_days'),
                'days': row.get('days') or [],
            } for row in rows],
            'batches': result.get('batches') or [],
        }
        if total == 0:
            payload.update(status='empty', percent=None,
                           message='已有检修批次，但尚未登记可统计的任务车厢范围；不推断为 0% 完成。')
        elif totals['unreported'] >= total:
            # No confirmed actuals at all: a mathematical 0/465 must not be
            # presented as "everything is unfinished".
            payload.update(status='empty', percent=None,
                           message='已有任务车厢范围，但尚无已确认完成记录；不推断为 0% 完成，也不推断全部未完成。')
        else:
            payload['status'] = 'ok'
        return payload

    def _plans(self):
        return self.owner.production_data.plans().get('plans') or []

    def _drafts(self):
        items = self.owner.delivery._list_drafts()
        result = []
        for item in items:
            name = _text(item.get('draft_name'))
            kind = _text(item.get('draft_kind')) or 'delivery'
            result.append({
                'draft_name': name,
                'saved_at': local_iso(item.get('saved_at')) or file_time(self._draft_file(name)),
                'plan_date': _text(item.get('plan_date')) or None,
                'draft_kind': kind,
                'readable': bool(item.get('readable', True)),
                'source_mode': item.get('source_mode'),
                'size_bytes': item.get('size_bytes'),
                'file_mtime': item.get('file_mtime'),
            })
        result.sort(key=lambda draft: draft.get('saved_at') or '', reverse=True)
        return result

    def _draft_file(self, name):
        if not name:
            return self.root / 'projects' / 'delivery_drafts' / '__missing__'
        return self.root / 'projects' / 'delivery_drafts' / (name + '.json')

    def _day_production(self, day):
        try:
            plans = [p for p in self._plans()
                     if p.get('plan_date') == day and p.get('status') != 'withdrawn']
            drafts = [d for d in self._drafts()
                      if d.get('draft_kind') in DAILY_DRAFT_KINDS and d.get('plan_date') == day]
        except Exception as exc:
            return issue(exc)
        confirmed = [p for p in plans if p.get('status') in ('confirmed', 'reviewed')]
        payload = {
            'status': 'ok' if plans or drafts else 'empty',
            'count': len(plans),
            'confirmed_count': len(confirmed),
            'draft_count': len(drafts),
            'items': [{
                'plan_id': p.get('plan_id'),
                'display_name': p.get('display_name'),
                'status': p.get('status'),
                'status_label': PLAN_STATUS.get(p.get('status'), p.get('status')),
                'revision': p.get('revision'),
                'review_url': f"/completion-review?plan_id={quote(str(p.get('plan_id')))}&domain=production&focus=production",
            } for p in plans[:6]],
            'drafts': [{
                'draft_name': d.get('draft_name'),
                'saved_at': d.get('saved_at'),
                'resume': '/daily-plan?draft=' + quote(str(d.get('draft_name'))),
            } for d in drafts[:6]],
        }
        if not plans and not drafts:
            payload['message'] = '所选日期没有已确认生产安排，也没有当日草稿。'
        elif not plans:
            payload['message'] = '仅有未确认草稿；草稿不等于已确认安排。'
        return payload

    def _day_actual(self, day):
        try:
            calendar = self.owner.production_data.calendar({'month': day[:7]})
        except Exception as exc:
            return issue(exc)
        row = next((item for item in calendar.get('days') or [] if item.get('date') == day), None)
        if row is None:
            return {'status': 'empty', 'message': '该日期没有可用的已确认实绩记录；空白不代表全部未完成。'}
        production = row.get('production') or {}
        deliveries = row.get('deliveries') or {}
        has_records = any(int(value or 0) for value in production.values()) or \
            any(int(value or 0) for value in deliveries.values())
        return {
            'status': 'ok' if has_records else 'empty',
            'production': production,
            'deliveries': deliveries,
            'operations': row.get('operations') or 0,
            'completed_operations': row.get('completed_operations') or 0,
            'plans': [{
                'plan_id': p.get('plan_id'),
                'display_name': p.get('display_name'),
                'review_url': p.get('review_url'),
                'completed_cars': p.get('completed_cars'),
                'total_cars': p.get('total_cars'),
                'delivery_lines': p.get('delivery_lines'),
            } for p in (row.get('plans') or [])[:6]],
            'train_ids': row.get('train_ids') or [],
            'message': None if has_records else '该日期没有已确认的实际完成记录；空白不代表全部未完成。',
        }

    def _day_logistics(self, day):
        try:
            count, latest = self._snapshot_day(day)
            solved = self._solved_day(day)
            replays = [p for p in self._replays() if p['saved_at'][:10] == day]
        except Exception as exc:
            return issue(exc)
        has_records = bool(count or solved or replays)
        return {
            'status': 'ok' if has_records else 'empty',
            'snapshots': count,
            'solved_results': solved,
            'saved_replays': len(replays),
            'latest_snapshot_id': latest,
            'message': None if has_records else
            '该日期没有已生成的配送快照、已求解结果或已保存回放；草稿和未求解计划不计为已生成。',
        }

    def _domain_foundation(self):
        try:
            maps = self._maps()
            cad = self._cad_bundles()
            drafts = [d for d in self._drafts() if d.get('draft_kind') not in DAILY_DRAFT_KINDS]
        except Exception as exc:
            return issue(exc)
        payload = {
            'status': 'ok' if maps or cad or drafts else 'empty',
            'maps': len(maps),
            'cad_progress': len(cad),
            'drafts': len(drafts),
            'latest_map': maps[0]['title'] if maps else None,
            'latest_map_at': maps[0]['saved_at'] if maps else None,
            'latest_cad': cad[0]['title'] if cad else None,
            'latest_cad_at': cad[0]['saved_at'] if cad else None,
            'latest_draft': drafts[0]['draft_name'] if drafts else None,
            'latest_draft_at': drafts[0]['saved_at'] if drafts else None,
        }
        if not (maps or cad or drafts):
            payload['message'] = '尚无可恢复的图纸、CAD 处理进度或计划/BOM 核对草稿。'
        return payload

    def _domain_production(self, overall):
        try:
            batches = self.owner.production_data.batches().get('batches') or []
            plans = self._plans()
            drafts = [d for d in self._drafts() if d.get('draft_kind') in DAILY_DRAFT_KINDS]
        except Exception as exc:
            return issue(exc)
        day = today()
        todays = [p for p in plans if p.get('plan_date') == day and p.get('status') != 'withdrawn']
        active = [p for p in plans if p.get('status') in ('confirmed', 'reviewed')]
        payload = {
            'status': 'ok' if plans or drafts or batches else 'empty',
            'batches': len(batches),
            'plans': len(plans),
            'confirmed_plans': len(active),
            'today_plans': len(todays),
            'drafts': len(drafts),
            'overall_completed': overall.get('completed') if overall.get('status') == 'ok' else None,
            'overall_total': overall.get('total') if overall.get('status') == 'ok' else None,
        }
        if not (plans or drafts or batches):
            payload['message'] = '尚无检修批次、生产安排或当日草稿。'
        return payload

    def _domain_logistics(self):
        try:
            total = self._snapshot_total()
            today_count, latest = self._snapshot_day(today())
            solved = self._solved_total()
            replays = self._replays()
            drafts = [d for d in self._drafts() if d.get('draft_kind') not in DAILY_DRAFT_KINDS]
        except Exception as exc:
            return issue(exc)
        payload = {
            'status': 'ok' if total or solved or replays or drafts else 'empty',
            'snapshots': total,
            'today_snapshots': today_count,
            'solved_results': solved,
            'saved_replays': len(replays),
            'drafts': len(drafts),
            'latest_snapshot_id': latest,
            'latest_replay': replays[0]['title'] if replays else None,
            'latest_replay_at': replays[0]['saved_at'] if replays else None,
        }
        if not (total or solved or replays or drafts):
            payload['message'] = '尚无配送草稿、配送快照、已求解结果或已保存回放。'
        return payload

    # ------------------------------------------------------------------ #
    # recent work
    # ------------------------------------------------------------------ #
    def recent(self, data):
        domain = _text(data.get('domain'))
        require(domain in ('', 'foundation', 'production', 'logistics'), '请选择有效域')
        maximum = 5 if domain else 10
        try:
            limit = int(data.get('limit') or maximum)
        except (TypeError, ValueError):
            limit = maximum
        limit = max(1, min(limit, maximum))
        warnings, items = [], []

        def collect(source, function):
            try:
                items.extend(function())
            except Exception as exc:
                warnings.append({'source': source, 'message': str(exc) or exc.__class__.__name__,
                                 'code': str(getattr(exc, 'code', '') or '')})

        if domain in ('', 'foundation'):
            collect('maps', self._maps)
            collect('cad', self._cad_bundles)
        collect('drafts', self._draft_items)
        if domain in ('', 'production'):
            collect('plans', self._plan_items)
        if domain in ('', 'logistics'):
            collect('snapshots', lambda: self._snapshot_items(limit))
            collect('replays', self._replay_items)
        if domain:
            items = [item for item in items
                     if item.get('domain') == domain or domain in (item.get('domains') or [])]
            if domain == 'logistics':
                adjusted = []
                for item in items:
                    if item.get('kind') == 'delivery_draft' and item.get('resume'):
                        item = dict(item)
                        item['resume'] = item['resume'].split('&domain=')[0] + '&domain=logistics'
                        item['domain'] = 'logistics'
                    adjusted.append(item)
                items = adjusted
        items.sort(key=lambda item: item.get('saved_at') or '', reverse=True)
        return {
            'items': items[:limit],
            'warnings': warnings,
            'limit': limit,
            'domain': domain or None,
            'generated_at': datetime.now(SHANGHAI).isoformat(timespec='seconds'),
        }

    def _maps(self):
        from persistence.map_repo import list_maps
        return [dict(kind='map',id=m['path'],domain='foundation',title=m['name'],saved_at=m.get('created_at',''),
                     status='地图库 v'+str(m['version']),size_bytes=m.get('size_bytes',0),
                     resume='/map-editor?project='+quote(m['path']),object_label=m['path'])
                for m in list_maps(self.owner.delivery.local_store)]

    def _cad_bundles(self):
        folder = self.root / 'projects' / 'cad-workbench'
        if not folder.is_dir():
            return []
        result = []
        for path in folder.glob('*/处理项目-r*.json'):
            if not path.is_file():
                continue
            try:
                rel = path.relative_to(self.root / 'projects').as_posix()
                size = path.stat().st_size
            except (OSError, ValueError):
                continue
            result.append({
                'kind': 'cad', 'id': rel, 'domain': 'foundation',
                'title': f'{path.stem} · 项目 {path.parent.name[:8]}',
                'saved_at': file_time(path), 'status': '已保存处理进度',
                'size_bytes': size, 'resume': '/cad-workbench?bundle=' + quote(rel),
                'object_label': rel,
            })
        result.sort(key=lambda item: item.get('saved_at') or '', reverse=True)
        return result

    def _draft_items(self):
        result = []
        for draft in self._drafts():
            daily = draft.get('draft_kind') in DAILY_DRAFT_KINDS
            name = draft.get('draft_name') or '未命名草稿'
            if not draft.get('readable', True):
                status = '草稿不可读'
            elif daily:
                status = '未确认草稿'
            else:
                status = '核对草稿'
            result.append({
                'kind': 'daily_draft' if daily else 'delivery_draft',
                'id': name,
                'domain': 'production' if daily else 'foundation',
                'title': name,
                'saved_at': draft.get('saved_at'),
                'status': status,
                'resume': '' if not draft.get('readable', True) else
                ('/daily-plan?draft=' if daily else '/delivery-workbench?draft=') + quote(name),
                'object_label': name,
                'domains': ['production'] if daily else ['foundation', 'logistics'],
                'summary': {'plan_date': draft.get('plan_date'), 'source_mode': draft.get('source_mode')},
            })
        return result

    def _plan_items(self):
        result = []
        for plan in self._plans():
            if plan.get('status') == 'withdrawn':
                continue
            plan_id = plan.get('plan_id')
            result.append({
                'kind': 'plan', 'id': plan_id, 'domain': 'production',
                'title': plan.get('display_name') or f'生产安排 {str(plan_id)[:8]}',
                'saved_at': local_iso(plan.get('created_at')) or plan.get('plan_date'),
                'status': PLAN_STATUS.get(plan.get('status'), str(plan.get('status') or '未知')),
                'resume': f'/completion-review?plan_id={quote(str(plan_id))}&domain=production&focus=production',
                'object_label': plan.get('display_name'),
                'summary': {'plan_date': plan.get('plan_date'), 'revision': plan.get('revision'),
                            'train_ids': plan.get('train_ids')},
            })
        return result

    def _snapshot_total(self):
        return self.owner.delivery.local_store.document_count('delivery_snapshots')

    def _solved_total(self):
        return self.owner.delivery.local_store.document_count('plant_results')

    def _solved_day(self, day):
        start = datetime.combine(date.fromisoformat(day), time.min, SHANGHAI).astimezone(timezone.utc)
        end = datetime.combine(date.fromisoformat(day), time.max, SHANGHAI).astimezone(timezone.utc)
        return self.owner.delivery.local_store.document_count(
            'plant_results',
            since=start.isoformat(timespec='microseconds'),
            until=end.isoformat(timespec='microseconds'),
        )

    def _snapshot_day(self, day):
        start = datetime.combine(date.fromisoformat(day), time.min, SHANGHAI).astimezone(timezone.utc).isoformat(timespec='microseconds')
        end = datetime.combine(date.fromisoformat(day), time.max, SHANGHAI).astimezone(timezone.utc).isoformat(timespec='microseconds')
        store = self.owner.delivery.local_store
        count = store.document_count('delivery_snapshots', since=start, until=end)
        latest = store.document_entries('delivery_snapshots', limit=1, desc=True, since=start, until=end)
        return count, (latest[0]['id'] if latest else None)

    def _snapshot_items(self, limit):
        rows = self.owner.delivery.local_store.document_entries(
            'delivery_snapshots', limit=max(1, int(limit)), desc=True)
        result = []
        for row in rows:
            summary = self._snapshot_summary(row)
            result.append({
                'kind': 'delivery_snapshot', 'id': row['id'], 'domain': 'logistics',
                'title': summary['label'], 'saved_at': local_iso(row['created_at']),
                'status': summary['status'], 'scenario_kind': summary.get('scenario_kind'),
                'resume': '' if not summary.get('recoverable', True) else
                '/plant-viewer?delivery_snapshot=' + quote(str(row['id'])),
                'object_label': summary['label'],
                'summary': {'plan_sheet': summary.get('plan_sheet'), 'days': summary.get('days')},
            })
        return result

    def _snapshot_summary(self, row):
        store = self.owner.delivery.local_store
        key = (row['id'],row['created_at'])
        if key and key in self._snapshot_cache:
            return self._snapshot_cache[key]
        fallback = {
            'label': f"配送快照 · {str(row['id'])[:8]}",
            'status': '已生成快照（摘要不可读）',
            'scenario_kind': 'unknown',
            'recoverable': False,
        }
        try:
            record = store.get_document('delivery_snapshots',row['id'])
            snap = record.get('snapshot') or {}
            prov = record.get('provenance') or {}
            plan_sheet = prov.get('plan_sheet') or prov.get('case_id') or record.get('problem_id')
            days = prov.get('days') or []
            day_text = '块' + ','.join(str(d) for d in days) if days else '全计划'
            tasks = len(snap.get('tasks') or [])
            scenario = str(record.get('scenario_kind') or 'synthetic')
            label = f"配送快照 · {plan_sheet or '未标来源'} · {day_text} · {tasks}单"
            status = '已生成快照' + ('（合成）' if scenario == 'synthetic' else '')
            summary = {'label': label, 'status': status, 'scenario_kind': scenario,
                       'plan_sheet': plan_sheet, 'days': days}
        except (OSError, ValueError, TypeError, KeyError):
            summary = fallback
        if key:
            self._snapshot_cache[key] = summary
        return summary

    def _replays(self):
        entries = self.owner.delivery.local_store.document_entries('legacy_replays', desc=True)
        return [dict(name=Path(r['id']).name, title=Path(r['id']).stem.removesuffix('.bundle'),
                     saved_at=local_iso(r['created_at']))
                for r in entries]

    def _replay_items(self):
        return [{
            'kind': 'saved_replay', 'id': item['name'], 'domain': 'logistics',
            'title': item['title'], 'saved_at': item['saved_at'],
            'status': '已保存回放',
            'resume': '/plant-viewer?replay=' + quote(item['name']),
            'object_label': item['title'],
        } for item in self._replays()]

    # ------------------------------------------------------------------ #
    # explicit recovery
    # ------------------------------------------------------------------ #
    def resume(self, data):
        kind = _text(data.get('kind'))
        identifier = _text(data.get('id'))
        require(kind in ('map', 'cad'), '不支持的恢复类型')
        require(identifier, '缺少恢复对象标识')
        if kind == 'map':
            return self._resume_map(identifier, data)
        return self._resume_cad(identifier)

    def _inside(self, base, candidate):
        try:
            candidate.relative_to(base)
            return candidate
        except ValueError:
            raise DataError('INVALID_RESUME_PATH', '恢复对象必须位于本工具目录内') from None

    def _resume_map(self, identifier, data):
        from services.plant_map_overlay_service import resolve_map_path
        editor = self.owner.editor
        # A saved project is dirty when its content changed.  A brand-new
        # unsaved project has saved=None, so fall back to the real revision:
        # painting/inspecting commands advance layout.revision, while a fresh
        # untouched canvas stays at 0.
        edited = (self.owner.saved is not None and fingerprint(editor.project) != self.owner.saved) or \
            (self.owner.saved is None and int((editor.project.get('layout') or {}).get('revision') or 0) > 0)
        if edited and data.get('discard_confirmed') is not True:
            raise DataError('UNSAVED_PROJECT', '当前画板有未保存内容，请先保存或确认放弃后继续', 409)
        require(identifier, '缺少恢复对象标识')
        candidates = [identifier]
        if not identifier.startswith(('dbmap:', 'archive-map:')) and not Path(identifier).is_absolute():
            # Legacy recovery links used paths relative to projects/.
            candidates.insert(0, str(self.root / 'projects' / identifier))
        target = None
        last_error = None
        for candidate in candidates:
            try:
                target = resolve_map_path(candidate, self.root)
                break
            except Exception as exc:
                last_error = exc
        if target is None:
            raise DataError('REOPEN_NOT_FOUND', str(last_error) or '地图库中没有该版本') from None
        try:
            raw = target.read_bytes()
            project = load_project(raw)
        except Exception as exc:
            raise DataError('REOPEN_INVALID', f'图纸文件无法重新打开：{exc}') from None
        self.owner.editor = Editor(project)
        self.owner.saved = fingerprint(project)
        self.owner.path = str(target)
        self.owner.document_id = uuid4().hex
        return {'kind': 'map', 'id': identifier, 'path': str(target), 'state': self.owner.state()}

    def _resume_cad(self, identifier):
        base = (self.root / 'projects').resolve()
        target = (base / identifier).resolve()
        self._inside(base, target)
        require(target.suffix.lower() == '.json' and target.is_file(),
                f'找不到 CAD 处理项目：{identifier}', 'REOPEN_NOT_FOUND')
        try:
            raw = target.read_bytes()
            bundle = json.loads(raw.decode('utf-8-sig'))
            require(bundle.get('format') == 'CadWorkbench' and bundle.get('version') == '0.1',
                    '不是本工作台处理项目', 'CAD_BUNDLE_VERSION')
            encoded = base64.b64encode(raw).decode('ascii')
            workspace = self.owner.cad_workbench.load({'bundle_b64': encoded})
        except DataError:
            raise
        except Exception as exc:
            raise DataError('REOPEN_INVALID', f'CAD 处理项目无法重新载入：{exc}') from None
        return {'kind': 'cad', 'id': identifier, 'path': str(target),
                'workspace': workspace, 'saved_path': str(target)}

    def dashboard(self, data):
        from persistence.local_store import ENV_MODE_LABELS
        sys_today = self._day((data or {}).get('date')) if (data or {}).get('date') else today()
        store = self.owner.delivery.local_store
        mode = store.env_mode()
        prod = self.owner.production_data
        archive = prod.archive_list({})
        active_batches = archive.get('active_batches') or []
        archived_batches = archive.get('archived_batches') or []
        all_batches = active_batches + archived_batches
        total_scope = sum(int(b.get('total') or 0) for b in all_batches)
        total_completed = sum(int(b.get('completed') or 0) for b in all_batches)
        overall_percent = round(total_completed * 100 / total_scope, 1) if total_scope else None

        today_plans, today_ops = [], []
        today_deliveries = {'total': 0, 'delivered': 0, 'received': 0, 'in_transit': 0, 'pending': 0, 'failed': 0}
        today_trains = set()
        recent_completed = []
        total_reviewed_plans = 0
        with store.connection() as con:
            total_reviewed_plans = con.execute("SELECT count(*) FROM plans WHERE status='reviewed'").fetchone()[0]
            rows = con.execute(
                "SELECT * FROM plans WHERE plan_date=? AND status<>'withdrawn' ORDER BY created_at DESC",
                (sys_today,),
            ).fetchall()
            for r in rows:
                info = prod._plan_info(con, r)
                today_plans.append(info)
                for tid in info.get('train_ids') or []:
                    today_trains.add(str(tid))
                asgs = con.execute(
                    'SELECT a.*, t.name, b.train_id FROM assignments a '
                    'JOIN tasks t ON t.id=a.task_id JOIN batches b ON b.id=t.batch_id '
                    'WHERE a.plan_id=? AND a.active=1 ORDER BY a.start_hour, b.train_id, a.rowid',
                    (r['id'],),
                ).fetchall()
                for asg in asgs:
                    cars = json.loads(asg['cars_json'])
                    actuals = {
                        c['car']: c['status']
                        for c in con.execute('SELECT car, status FROM car_actuals WHERE assignment_id=?', (asg['id'],))
                    }
                    today_ops.append({
                        'plan_id': r['id'], 'plan_status': r['status'],
                        'train_id': asg['train_id'], 'name': asg['name'],
                        'cars': cars, 'start_hour': asg['start_hour'], 'end_hour': asg['end_hour'],
                        'completed_cars': sorted(c for c, st in actuals.items() if st == 'completed'),
                        'blocked_cars': sorted(c for c, st in actuals.items() if st == 'blocked'),
                        'in_progress_cars': sorted(c for c, st in actuals.items() if st == 'in_progress'),
                        'not_started_cars': sorted(c for c, st in actuals.items() if st == 'not_started'),
                    })
                for alloc in con.execute('SELECT status,planned_qty,received_qty FROM allocations WHERE plan_id=?', (r['id'],)):
                    today_deliveries['total'] += 1
                    if Decimal(alloc['received_qty']) == Decimal(alloc['planned_qty']) > 0:
                        today_deliveries['received'] += 1
                    st = alloc['status']
                    if st in today_deliveries:
                        today_deliveries[st] += 1
            rev_rows = con.execute(
                "SELECT p.*, r.confirmed_json FROM plans p JOIN reviews r ON r.plan_id=p.id "
                "WHERE p.status='reviewed' AND r.confirmed_json IS NOT NULL "
                "ORDER BY p.plan_date DESC, r.updated_at DESC LIMIT 6"
            ).fetchall()
            for rr in rev_rows:
                info = prod._plan_info(con, rr)
                actual = json.loads(rr['confirmed_json'])
                prods = actual.get('production') or []
                done_cars = sum(1 for item in prods if item.get('status') == 'completed')
                blocked_cars = sum(1 for item in prods if item.get('status') == 'blocked')
                recent_completed.append({
                    'plan_id': rr['id'], 'display_name': info['display_name'],
                    'plan_date': rr['plan_date'], 'actual_date': actual.get('actual_date') or rr['plan_date'],
                    'train_ids': info['train_ids'], 'op_count': info['op_count'],
                    'completed_cars': done_cars, 'total_cars': len(prods), 'blocked_cars': blocked_cars,
                })

        day_prod = self._day_production(sys_today)
        backlog_data = prod.backlog({}).get('tasks') or []
        selectable_backlog = [t for t in backlog_data if t.get('available_cars')]
        blocked_backlog = sum(1 for t in selectable_backlog if t.get('blocked_cars') or t.get('status') == 'blocked')
        overdue_backlog = sum(1 for t in selectable_backlog if t.get('planned_end_date') and t['planned_end_date'] < sys_today)

        return {
            'date': sys_today,
            'weekday': '一二三四五六日'[date.fromisoformat(sys_today).weekday()],
            'timezone': 'Asia/Shanghai',
            'env_mode': mode,
            'env_mode_label': ENV_MODE_LABELS.get(mode, mode),
            'dataset_label': store.get_metadata('dataset_label') or '',
            'generated_at': datetime.now(SHANGHAI).isoformat(timespec='seconds'),
            'project_progress': project_progress(archived_batches),
            'completed_work': {
                'archived_count': len(archived_batches),
                'active_count': len(active_batches),
                'total_scope_cars': total_scope,
                'total_completed_cars': total_completed,
                'overall_percent': overall_percent,
                'total_reviewed_plans': total_reviewed_plans,
                'total_records': int(archive.get('total_records') or 0),
                'archived_batches': archived_batches[:8],
                'active_batches': active_batches[:8],
                'recent_completed_plans': recent_completed,
            },
            'today_work': {
                'date': sys_today,
                'plan_count': len(today_plans),
                'reviewed_count': sum(1 for p in today_plans if p['status'] == 'reviewed'),
                'pending_review_count': sum(1 for p in today_plans if p['status'] == 'confirmed'),
                'draft_count': int(day_prod.get('draft_count') or 0),
                'train_ids': sorted(today_trains),
                'plans': today_plans,
                'operations': today_ops,
                'deliveries': today_deliveries,
                'backlog_alerts': {
                    'selectable': len(selectable_backlog),
                    'blocked': blocked_backlog,
                    'overdue': overdue_backlog,
                },
            },
        }

    # ------------------------------------------------------------------ #
    # dispatch
    # ------------------------------------------------------------------ #
    def dispatch(self, route, data):
        require(isinstance(data, dict), 'INVALID_SCHEMA', '请求须为JSON对象')
        if route == 'overview':
            return self.overview(data)
        if route == 'dashboard':
            return self.dashboard(data)
        if route == 'recent':
            return self.recent(data)
        if route == 'resume':
            return self.resume(data)
        raise DataError('UNKNOWN_PORTAL_ENDPOINT', '未知门户操作', 404)
