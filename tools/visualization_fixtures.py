"""Explicit synthetic saved-plan fixtures; never edits real C101 files or solves."""
from copy import deepcopy
import math

from benchmark_scene import UNITS, digest, scene_reference
from business import layout_reference
from domain import new_project
from solomon_validation import audit


def synthetic_fixture(zero_service=False, zero_distance=False):
    project=new_project('SYNTHETIC 只读投影边界样例，不是标准C101',30,30)
    project['project_id']='synthetic-projection-project'
    project['layout']['id']='synthetic-projection-layout'
    ids=['C101:N000','C101:N001','C101:N002']
    coordinates=[dict(x=0.0,y=0.0),dict(x=3.0,y=4.0),dict(x=3.0,y=4.0) if zero_distance else dict(x=6.0,y=8.0)]
    demands=[0,2,3];windows=[[0,40],[10,15],[0,30]];service=[0,0 if zero_service else 2,0 if zero_service else 3]
    mapping=dict(version='grid-to-abstract-v1',origin_x=0,origin_y=20,offset_col=3,offset_row=3,cells_per_unit=1,y_axis='up')
    attributes=[dict(id=node_id,source_node_id=index,role='depot' if index==0 else 'customer',demand=demands[index],
                     ready_time=windows[index][0],due_time=windows[index][1],service_time=service[index]) for index,node_id in enumerate(ids)]
    project['layout']['annotations']=[dict(id=node_id,text='SYNTHETIC '+node_id,
                                         anchor=dict(col=int(coordinates[index]['x'])+3,row=23-int(coordinates[index]['y']))) for index,node_id in enumerate(ids)]
    project['layout']['extensions']=dict(solomon_scene=dict(version='0.1.0',mode='solomon_vrptw',instance_id='C101',mapping=mapping,units=deepcopy(UNITS),
                                                           fleet=dict(vehicle_count=2,capacity=5,homogeneous=True),nodes=attributes,
                                                           provenance=dict(source_sha256='0'*64,kind='synthetic_fixture_not_C101'),import_baseline_hash='0'*64))
    matrices=[[math.hypot(first['x']-second['x'],first['y']-second['y']) for second in coordinates] for first in coordinates]
    profile=dict(single_depot=True,homogeneous_fleet=True,split_demands=False,customers_served_exactly_once=True,waiting_allowed=True,
                 time_window_event='service_start',service_time_included=True,route_start_and_end=ids[0],depot_return_deadline=40,
                 objective_order=['min_used_vehicles','min_total_euclidean_distance'])
    ref=scene_reference(project)
    snapshot=dict(version='0.1.0',mode='solomon_vrptw',instance_id='C101',data_kind='synthetic',scene_payload=project,scene_hash=ref['scene_hash'],scene_ref=ref,
                  geometry_source='synthetic saved annotations',attributes_source='synthetic controlled extension',benchmark_variant='synthetic_fixture',source_sha256='0'*64,
                  layout_ref=layout_reference(project),node_ids=ids,coordinates=coordinates,demands=demands,windows=windows,service=service,
                  fleet=dict(vehicle_ids=['C101:V001','C101:V002'],capacity=5,homogeneous=True),units=deepcopy(UNITS),display_mapping=mapping,
                  matrices=dict(node_ids=ids,dtype='float64',metric='euclidean_scene_coordinates',distance_unit=UNITS['distance'],travel_time_unit=UNITS['time'],
                                travel_time_per_distance=1.0,rounding='none_per_arc',distance=matrices,travel_time=deepcopy(matrices)),hard_constraints=profile,objectives=profile['objective_order'])
    snapshot['input_hash']=digest(snapshot);snapshot['problem_id']='scene-'+snapshot['input_hash'][:24]
    validation,routes,objective=audit(snapshot,[dict(vehicle_id='C101:V001',node_ids=[*ids,ids[0]])])
    assert validation['valid'],validation
    result=dict(version='0.1.0',run_id='synthetic-zero' if zero_service else 'synthetic-wait',problem_id=snapshot['problem_id'],input_hash=snapshot['input_hash'],mode='solomon_vrptw',
                scene_hash=snapshot['scene_hash'],geometry_source=snapshot['geometry_source'],attributes_source=snapshot['attributes_source'],status='FEASIBLE',
                engine=dict(name='synthetic_fixture_no_search',options=dict(time_limit_s=20,seed=0,scale=1000),search=dict(termination_reason='synthetic_fixture')),
                elapsed_s=0.0,objective=objective,routes=routes,unserved=[],independent_validation=validation,warnings=['SYNTHETIC test fixture; no solver was run'])
    return snapshot,result
