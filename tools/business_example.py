"""Synthetic teaching fixture, not site data and not a Solomon instance."""
from business import empty_scenario
from domain import new_project


def example():
    project = new_project('S3自造场地_非现场_非Solomon', 8, 5)
    layout = project['layout']
    layout['zones'] = [dict(id='ZA', name='示例起点区', category='other', color='#22AA88', note='自造示例'),
                       dict(id='ZB', name='示例终点区', category='other', color='#3388CC', note='自造示例')]
    layout['cells'] = [dict(col=column, row=row, terrain_id='T_GROUND',
                            zone_id='ZA' if (column, row) == (1, 1) else 'ZB' if (column, row) == (6, 3) else None)
                       for row in range(5) for column in range(8)]
    scenario = empty_scenario(project, 'S3自造业务示例_非真实现场_非Solomon')

    def definition(key, label, unit, purposes):
        return dict(key=key, label=label, value_type='number', unit=unit, nullable=True,
                    required=False, purposes=purposes)

    scenario['types'] = [
        dict(id='type-location', kind='location', name='可配置交接点', attributes=[]),
        dict(id='type-cargo', kind='cargo', name='示例货物', quantity_unit='piece',
             attributes=[definition('unit_mass', '单件重量（待补录）', 'kg', ['validation'])]),
        dict(id='type-vehicle', kind='vehicle', name='自定义搬运器Z（示例）',
             attributes=[definition('rated_payload', '额定载荷', 'kg', ['eligibility'])]),
        dict(id='type-tool', kind='carrier_tool', name='自定义承载工装（示例）',
             attributes=[definition('tare', '自重（待补录）', 'kg', ['validation'])]),
        dict(id='type-container', kind='container', name='可配置包装容器', attributes=[]),
        dict(id='type-site', kind='site', name='可配置场地属性',
             attributes=[definition('clear_height', '净高（待补录）', 'm', ['display', 'validation'])]),
        dict(id='type-zone', kind='zone', name='可配置区域属性', attributes=[]),
    ]
    scenario['objects'] = [
        dict(id='loc-A', type_id='type-location', name='示例发货点', attributes={}, zone_id='ZA', access_points=[dict(col=1, row=1)]),
        dict(id='loc-B', type_id='type-location', name='示例收货点', attributes={}, zone_id='ZB', access_points=[dict(col=6, row=3)]),
        dict(id='cargo-1', type_id='type-cargo', name='示例批次', attributes={'unit_mass': dict(value=None, unit='kg')}),
        dict(id='vehicle-1', type_id='type-vehicle', name='示例运输工具', attributes={'rated_payload': dict(value=500, unit='kg')}),
        dict(id='tool-1', type_id='type-tool', name='示例工装', attributes={'tare': dict(value=None, unit='kg')}),
        dict(id='site-1', type_id='type-site', name='示例场地', attributes={'clear_height': dict(value=None, unit='m')}),
        dict(id='zone-1', type_id='type-zone', name='示例起点区属性', attributes={}, zone_id='ZA'),
    ]
    scenario['day'] = dict(id='day-demo', date='2026-11-04', time_zone='Asia/Shanghai',
                           resource_states=[dict(object_id=object_id, count=dict(value=1, unit='unit'),
                                                 location_id='loc-A', available=True)
                                            for object_id in ('vehicle-1', 'tool-1')],
                           inventory=[dict(id='stock-1', cargo_id='cargo-1', location_id='loc-A',
                                           quantity=dict(value=5, unit='piece'))])
    scenario['tasks'] = [dict(id='job-1', name='自造搬运任务（未调度）', from_location_id='loc-A', to_location_id='loc-B',
                              cargo_id='cargo-1', quantity=dict(value=2, unit='piece'),
                              resource_requirements=[dict(type_id=type_id, count=dict(value=1, unit='unit'))
                                                     for type_id in ('type-vehicle', 'type-tool')])]
    return project, scenario
