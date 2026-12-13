"""Unified VRPTW & saved-grid result validation facade."""
from core.solomon_audit import TOLERANCE, audit, equivalent, validate_solomon_result


def validate_result(problem, result):
    if isinstance(problem, dict) and problem.get('mode') == 'grid_vrptw':
        from core.grid_validation import validate_result as validate_grid_result
        return validate_grid_result(problem, result)
    return validate_solomon_result(problem, result)


__all__ = ['TOLERANCE', 'audit', 'equivalent', 'validate_result', 'validate_solomon_result']
