"""OR-Tools Routing adapter for the pluggable solver layer.

这个文件只负责「用 OR-Tools 求解」这一件事，不含调度、诊断、HTTP。
新增求解器时复制本文件的结构即可（见 solvers/__init__.py 的注册约定）。
"""
import importlib.metadata
from copy import deepcopy
import math
import time
from uuid import uuid4

from solomon_problem import VERSION, ensure, validate_problem
from solomon_validation import audit

NAME = 'ortools_routing'


def engine_version():
    try:
        return importlib.metadata.version('ortools')
    except importlib.metadata.PackageNotFoundError:
        return None


def capabilities():
    """本适配器自己声明的能力；聚合层只转述，不在此处补默认值。"""
    return dict(name=NAME, engine_version=engine_version(),
                supported_modes=['solomon_vrptw', 'grid_vrptw'],
                max_time_limit_s=dict(solomon_vrptw=60, grid_vrptw=20),
                seed_policy='仅支持 seed=0（兼容哨兵，不承诺随机种子可复现）',
                scale_range=[100, 100000],
                integer_conversion='距离 floor(d*scale+0.5)、时间 ceil(t*scale)，见结果 engine.integer_conversion',
                optimality_claim=False,
                asynchronous=False)


def solve(problem, options, wall_deadline=None, publish=None):
    started = time.perf_counter()
    # 惰性导入避免与 solvers/__init__ 形成导入环；调度层已校验过一次，
    # 这里再校验是为了适配器被直接调用时也安全（校验是幂等的）。
    from solvers import options_checked
    options = options_checked(options)
    deadline = wall_deadline if wall_deadline is not None else started + options['time_limit_s']
    reserve = min(5.0, options['time_limit_s'] * 0.25)
    search_deadline = deadline - reserve
    from ortools.constraint_solver import pywrapcp, routing_enums_pb2

    check_problem, audit_routes = validate_problem, audit
    if problem.get('mode') == 'grid_vrptw':
        from grid_routing import validate_problem as check_problem
        from grid_validation import audit as audit_routes
        ensure(options['time_limit_s'] <= 20, 'Grid solver time_limit_s must be at most 20')
    check_problem(problem)
    scale = options['scale']
    node_count = len(problem['node_ids'])
    maximum_vehicles = len(problem['fleet']['vehicle_ids'])
    lower_bound = max(1, math.ceil(math.fsum(problem['demands']) / problem['fleet']['capacity']))
    distances = problem['matrices']['distance']
    costs = [[math.floor(value * scale + 0.5) for value in row] for row in distances]
    travel = [[math.ceil(value * scale) for value in row] for row in problem['matrices']['travel_time']]
    service = [math.ceil(value * scale) for value in problem['service']]
    windows = [(math.ceil(ready * scale), math.floor(due * scale)) for ready, due in problem['windows']]
    horizon = windows[0][1]
    attempts = []
    best_routes = None
    best_validation = None
    best_objective = None
    run_id = uuid4().hex

    def result(termination):
        valid = best_validation is not None and best_validation['valid']
        return dict(version=VERSION, run_id=run_id, problem_id=problem['problem_id'], input_hash=problem['input_hash'],
                    mode=problem['mode'], scene_hash=problem['scene_hash'], geometry_source=problem['geometry_source'],
                    attributes_source=problem['attributes_source'], status='FEASIBLE' if valid else 'NO_SOLUTION_FOUND',
                    engine=dict(name='ortools_routing', version=importlib.metadata.version('ortools'), options=options,
                                integer_conversion=dict(scale=scale, distance_cost='floor(distance * scale + 0.5)',
                                                        travel_time='ceil(original_travel_time * scale)',
                                                        service_time='ceil(service * scale)',
                                                        ready='ceil(ready * scale)', due='floor(due * scale)'),
                                search=dict(first_solution='PARALLEL_CHEAPEST_INSERTION', local_search='GUIDED_LOCAL_SEARCH',
                                            vehicle_strategy='ascending hard fleet caps from capacity lower bound; first solution per cap up to 3s; independently audit/persist immediately; GLS at most 2s',
                                            capacity_lower_bound=lower_bound, attempts=deepcopy(attempts),
                                            return_reserve_s=reserve, improvement_limit_s=2.0, termination_reason=termination,
                                            minimum_vehicle_count_proven=bool(valid and best_objective['used_vehicles'] == lower_bound),
                                            distance_optimality_proven=False)),
                    elapsed_s=time.perf_counter() - started, objective=deepcopy(best_objective),
                    routes=deepcopy(best_routes) or [], unserved=[] if valid else problem['node_ids'][1:],
                    independent_validation=deepcopy(best_validation) or dict(valid=False, violations=['No complete independently feasible solution found'], tolerance=1e-7),
                    warnings=['No global distance optimality claim. Failed capped searches do not prove infeasibility.',
                              'Conservative integer time rounding may exclude float-feasible routes.',
                              'Reported route schedule, load and distance are recomputed in original float64 units.',
                              'seed=0 is a compatibility sentinel, not a deterministic wall-clock search guarantee.'])

    def extract(assignment, routing, manager, vehicle_cap):
        routes = []
        for vehicle in range(vehicle_cap):
            index = routing.Start(vehicle)
            ordered = []
            while not routing.IsEnd(index):
                ordered.append(problem['node_ids'][manager.IndexToNode(index)])
                index = assignment.Value(routing.NextVar(index))
            ordered.append(problem['node_ids'][0])
            if len(ordered) > 2:
                routes.append(dict(vehicle_id=problem['fleet']['vehicle_ids'][vehicle], node_ids=ordered))
        return audit_routes(problem, routes)

    for vehicle_cap in range(lower_bound, maximum_vehicles + 1):
        remaining = search_deadline - time.perf_counter()
        if remaining <= 0.05:
            break
        manager = pywrapcp.RoutingIndexManager(node_count, vehicle_cap, 0)
        routing = pywrapcp.RoutingModel(manager)
        cost_index = routing.RegisterTransitCallback(lambda first, second: costs[manager.IndexToNode(first)][manager.IndexToNode(second)])
        routing.SetArcCostEvaluatorOfAllVehicles(cost_index)
        time_index = routing.RegisterTransitCallback(lambda first, second: travel[manager.IndexToNode(first)][manager.IndexToNode(second)] + service[manager.IndexToNode(first)])
        routing.AddDimension(time_index, horizon, horizon, False, 'Time')
        dimension = routing.GetDimensionOrDie('Time')
        for node in range(1, node_count):
            dimension.CumulVar(manager.NodeToIndex(node)).SetRange(*windows[node])
        for vehicle in range(vehicle_cap):
            dimension.CumulVar(routing.Start(vehicle)).SetRange(windows[0][0], windows[0][0])
            dimension.CumulVar(routing.End(vehicle)).SetRange(*windows[0])
        demand_index = routing.RegisterUnaryTransitCallback(lambda index: problem['demands'][manager.IndexToNode(index)])
        routing.AddDimensionWithVehicleCapacity(demand_index, 0, [problem['fleet']['capacity']] * vehicle_cap, True, 'Capacity')
        parameters = pywrapcp.DefaultRoutingSearchParameters()
        parameters.first_solution_strategy = routing_enums_pb2.FirstSolutionStrategy.PARALLEL_CHEAPEST_INSERTION
        parameters.local_search_metaheuristic = routing_enums_pb2.LocalSearchMetaheuristic.GUIDED_LOCAL_SEARCH
        parameters.solution_limit = 1
        parameters.time_limit.FromMilliseconds(max(1, int(min(3.0, remaining) * 1000)))
        assignment = routing.SolveWithParameters(parameters)
        attempts.append(dict(vehicle_cap=vehicle_cap, found=assignment is not None, routing_status=routing.status()))
        if assignment is None:
            continue
        validation, normalized, objective = extract(assignment, routing, manager, vehicle_cap)
        if not validation['valid']:
            attempts[-1]['independent_rejection'] = validation['violations']
            continue
        best_routes, best_validation, best_objective = normalized, validation, objective
        attempts[-1]['first_independently_feasible_elapsed_s'] = time.perf_counter() - started
        attempts[-1]['first_objective'] = deepcopy(objective)
        if publish is not None:
            publish(result('first_feasible_persisted_before_improvement'))
        remaining = search_deadline - time.perf_counter()
        if remaining > 0.05:
            parameters.solution_limit = 2**63 - 1
            parameters.time_limit.FromMilliseconds(max(1, int(min(2.0, remaining) * 1000)))
            improved = routing.SolveFromAssignmentWithParameters(assignment, parameters)
            if improved is not None:
                validation, normalized, objective = extract(improved, routing, manager, vehicle_cap)
                if validation['valid'] and (objective['used_vehicles'], objective['distance']) < (best_objective['used_vehicles'], best_objective['distance']):
                    best_routes, best_validation, best_objective = normalized, validation, objective
        break
    return result('bounded_search_complete')
