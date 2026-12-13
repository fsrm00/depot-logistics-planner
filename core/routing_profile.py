"""Routing profile schema and GridError primitives shared by domain, commands, and routing."""
from copy import deepcopy
import math

VERSION = '0.1.0'


class GridError(ValueError):
    def __init__(self, code, message, status=400, cells=None, node_ids=None, details=None):
        super().__init__(message)
        self.status = status
        self.issue = dict(code=code, message=message, cells=cells or [], node_ids=node_ids or [], details=details or {})


def require(condition, message, code='INVALID_GRID_INPUT', status=400, **details):
    if not condition:
        raise GridError(code, message, status, **details)


def fields(value, required, optional=()):
    require(isinstance(value, dict) and set(required) <= value.keys() <= set(required) | set(optional), '字段缺失、类型错误或包含未支持字段')


def profile_checked(profile):
    fields(profile, ('version', 'mode'), ('travel_time_per_step',))
    result = {'travel_time_per_step': 1, **deepcopy(profile)}
    require(result['version'] == VERSION and result['mode'] == 'grid_vrptw', '未支持路由模式或版本')
    factor = result['travel_time_per_step']
    try:
        valid = type(factor) in (int, float) and math.isfinite(factor) and 0 < factor <= 1000000
    except OverflowError:
        valid = False
    require(valid, 'travel_time_per_step须为有限正数且不超过1000000（抽象时间/步）')
    return result

