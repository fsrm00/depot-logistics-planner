"""Actual read-only HTTP and BOM/Chinese offline roundtrip; never invokes solve."""
import datetime
import hashlib
import json
from pathlib import Path
import subprocess
import sys
import threading
import time
import traceback
from urllib.error import HTTPError
from urllib.request import Request, urlopen

ROOT=Path(__file__).resolve().parents[1]
sys.path.insert(0,str(ROOT))


def main():
    import app
    from plan_projection import build_projection, canonical
    from tools.visualization_fixtures import synthetic_fixture

    stamp=datetime.datetime.now().strftime('%Y%m%d-%H%M%S-%f')
    artifacts=ROOT/'checks'/'visualization_runs'/stamp
    artifacts.mkdir(parents=True)
    started=time.perf_counter()
    report=dict(start=datetime.datetime.now().astimezone().isoformat(),checks=[],commands=[])
    exchanges=[]
    sources=ROOT/'examples/solomon/r3-20261104-183926-964590'
    source_paths=[sources/(group+'_'+kind+'.json') for group in ('A','B') for kind in ('problem_snapshot','solve_result')]
    hashes={str(path):hashlib.sha256(path.read_bytes()).hexdigest() for path in source_paths}
    app.WORKSPACE=app.Workspace()
    drawing_before=canonical(app.WORKSPACE.state())
    server=app.ThreadingHTTPServer(('127.0.0.1',0),app.Handler)
    worker=threading.Thread(target=server.serve_forever,daemon=True);worker.start()
    origin=f'http://127.0.0.1:{server.server_port}'
    report['origin']=origin
    exit_code=1

    def save(path,value,bom=False):
        path.write_text(json.dumps(value,ensure_ascii=False,indent=2,allow_nan=False)+'\n',encoding='utf-8-sig' if bom else 'utf-8')

    def checked(label,condition=True):
        assert condition,label
        report['checks'].append(dict(label=label,status='passed'));print(label+': passed',flush=True)

    def request(route,payload,expected=200,bom=False,token=True,raw=None):
        headers={'Content-Type':'application/json'}
        if token:headers['X-Editor-Token']=app.TOKEN
        body=raw if raw is not None else json.dumps(payload,ensure_ascii=False,allow_nan=False).encode('utf-8-sig' if bom else 'utf-8')
        try:response=urlopen(Request(origin+'/api/visualization/'+route,data=body,headers=headers),timeout=15)
        except HTTPError as error:response=error
        with response:status=response.status;result=json.loads(response.read())
        index=len(exchanges)
        request_path=artifacts/f'http_{index:02d}_request.json'
        response_path=artifacts/f'http_{index:02d}_response.json'
        request_path.write_bytes(body);save(response_path,result)
        exchanges.append(dict(route=route,status=status,request_file=request_path.name,response_file=response_path.name))
        assert status==expected,(route,status,str(result)[:1000])
        return result

    try:
        projections={}
        for group in ('A','B'):
            snapshot=json.loads((sources/(group+'_problem_snapshot.json')).read_text(encoding='utf-8-sig'))
            result=json.loads((sources/(group+'_solve_result.json')).read_text(encoding='utf-8-sig'))
            projection=request('load',dict(version='0.1.0',snapshot=snapshot,result=result),bom=True)
            projections[group]=projection
            save(artifacts/(group+'_projection.json'),projection)
            checked(group+'真实r3只读HTTP载入与纯函数一致',projection==build_projection(snapshot,result))
        first=projections['A'];key=first['identity']['projection_id'];unit=first['units']['time']
        state=request('state',dict(version='0.1.0',projection_id=key,t=10,unit=unit))
        checked('实际HTTP半开边界/载荷未知/模型名额语义',state['resources'][0]['phase']=='SERVICE' and state['resources'][0]['load']['current'] is None and state['resources'][10]['phase']=='UNASSIGNED')
        state=request('state',dict(version='0.1.0',projection_id=key,t=-7,unit=unit))
        checked('实际HTTP保留有限域外请求时间',state['t_requested']==-7 and state['before_plan'] and state['t_draw']==0)
        moving=request('state',dict(version='0.1.0',projection_id=key,t=5,unit=unit,spatial_mode='illustrative_linear'))
        checked('插值仅显式示意且有来源警告',moving['warnings'] and moving['resources'][0]['position_source']=='illustrative_interpolation')
        stop=first['stops'][1]
        inspected=request('inspect',dict(version='0.1.0',projection_id=key,kind='stop',id=stop['id']))
        checked('停靠inspect原字段来源真实返回',inspected['source_values'][0]['value']['arrival']==10)
        events=request('events',dict(version='0.1.0',projection_id=key,task_id=stop['task_id'],limit=2))
        checked('派生任务事件过滤和分页',len(events['items'])==2 and events['total']>=2)
        comparison=request('compare',dict(version='0.1.0',left_projection_id=key,right_projection_id=projections['B']['identity']['projection_id'],comparison_kind='scenario'))
        checked('A/B描述性比较但默认不叠图',comparison['comparable'] and not comparison['overlay_allowed'] and len(comparison['input_differences'])==2)
        comparison=request('compare',dict(version='0.1.0',left_projection_id=key,right_projection_id=key,comparison_kind='algorithm'))
        checked('同输入同条件方案可比较',comparison['comparable'])
        first['stops'].clear();first['sources']['result']['objective']['distance']=0
        intact=request('projection',dict(version='0.1.0',projection_id=key))
        checked('HTTP返回副本篡改不改变内部投影',len(intact['stops'])==120 and intact['summary']['distance']>800)
        snapshot,result=synthetic_fixture(zero_service=True,zero_distance=True)
        result['engine']['search']['termination_reason']='wall_clock_cutoff_incumbent_retained'
        synthetic=request('load',dict(version='0.1.0',snapshot=snapshot,result=result))
        save(artifacts/'SYNTHETIC_snapshot.json',snapshot);save(artifacts/'SYNTHETIC_result.json',result)
        checked('合成零服务/零距离/截断可行仍可展示',synthetic['data_kind']=='synthetic' and synthetic['renderable'] and synthetic['search_truncated'])
        positive_wait=request('load',dict(version='0.1.0',snapshot=synthetic_fixture()[0],result=synthetic_fixture()[1]))
        waited=request('state',dict(version='0.1.0',projection_id=positive_wait['identity']['projection_id'],t=7,unit=unit))
        checked('合成正等待实际HTTP可查询',waited['resources'][0]['phase']=='WAIT')
        original_snapshot=json.loads((sources/'A_problem_snapshot.json').read_text(encoding='utf-8-sig'))
        bad_result=json.loads((sources/'B_solve_result.json').read_text(encoding='utf-8-sig'))
        mismatch=request('load',dict(version='0.1.0',snapshot=original_snapshot,result=bad_result),400)
        checked('过期/身份错配明确拒绝非500',mismatch['issue']['code']=='IDENTITY_MISMATCH')
        request('state',dict(version='0.1.0',projection_id=key,t=10,unit='min'),400)
        request('state',dict(version='0.1.0',projection_id=key,t=10,unit=unit,velocity=99),400)
        request('load',dict(version='0.1.0',path='C:/not-authorized.json'),400)
        request('projection',dict(version='0.1.0',projection_id='unknown'),404)
        request('projection',{},403,token=False)
        request('state',{},400,raw=json.dumps(dict(version='0.1.0',projection_id=key,t=float('nan'),unit=unit)).encode('utf-8'))
        checked('路径注入/速度编辑/错误单位/未知身份/无token/NaN拒绝')
        chinese=artifacts/'中文方案与快照';chinese.mkdir()
        snapshot_path=chinese/'原始快照_BOM.json';result_path=chinese/'原始结果_BOM.json';output_path=chinese/'只读投影.json'
        save(snapshot_path,original_snapshot,bom=True);save(result_path,json.loads((sources/'A_solve_result.json').read_text(encoding='utf-8-sig')),bom=True)
        command=[sys.executable,'-X','utf8','-u','tools/project_plan.py','--snapshot',str(snapshot_path),'--result',str(result_path),'--output',str(output_path)]
        cli_started=time.perf_counter()
        completed=subprocess.run(command,cwd=ROOT,capture_output=True,text=True,encoding='utf-8',timeout=15)
        report['commands'].append(dict(command=command,cwd=str(ROOT),exit_code=completed.returncode,timed_out=False,elapsed_s=time.perf_counter()-cli_started,stdout=completed.stdout,stderr=completed.stderr))
        checked('同纯函数离线CLI中文路径/BOM输入/原子输出可重开',completed.returncode==0 and json.loads(output_path.read_text(encoding='utf-8-sig'))==intact)
        saved_bytes=output_path.read_bytes()
        duplicate=subprocess.run(command,cwd=ROOT,capture_output=True,text=True,encoding='utf-8',timeout=15)
        checked('离线拒绝覆盖既有投影且原文件保留',duplicate.returncode!=0 and output_path.read_bytes()==saved_bytes)
        report['commands'].append(dict(command=command,cwd=str(ROOT),exit_code=duplicate.returncode,timed_out=False,stderr=duplicate.stderr))
        checked('加载/查询不改变绘图状态',canonical(app.WORKSPACE.state())==drawing_before)
        checked('四份原始r3输入文件字节hash完全不变',all(hashlib.sha256(Path(path).read_bytes()).hexdigest()==value for path,value in hashes.items()))
        report['source_files_sha256']=hashes
        report['projection_identities']={group:projection['identity'] for group,projection in projections.items()}
        exit_code=0
    except Exception:
        report['error']=traceback.format_exc();print(report['error'],flush=True)
    finally:
        server.shutdown();server.server_close();worker.join(timeout=3)
        report.update(exit_code=exit_code,status='passed' if exit_code==0 else 'failed',elapsed_s=time.perf_counter()-started,end=datetime.datetime.now().astimezone().isoformat())
        save(artifacts/'http_exchanges.json',exchanges);save(artifacts/'result.json',report)
        print(json.dumps(dict(report,artifacts=str(artifacts)),ensure_ascii=False),flush=True)
    return exit_code


if __name__=='__main__':
    raise SystemExit(main())
