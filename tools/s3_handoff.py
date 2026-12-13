"""Publish actual S3 samples and source identities, without modifying any UI."""
import hashlib
import json
import shutil

from check_runtime import ROOT, source_fingerprints


def main():
    target = ROOT / 'docs' / 'sprints' / 'S3'
    target.mkdir(parents=True, exist_ok=True)
    runs = sorted((ROOT / 'checks' / 'business_runs').glob('*/result.json'))
    result = json.loads(runs[-1].read_text(encoding='utf-8-sig'))
    assert result['exit_code'] == 0
    samples = {}
    names = {'http_examples.json': '真实HTTP样例.json', 'result.json': '业务HTTP结果.json',
             '自造布局_0.2.0.json': '自造布局_0.2.0.json', '自造业务场景_0.1.0.json': '自造业务场景_0.1.0.json'}
    for original_name, name in names.items():
        original = runs[-1].parent / original_name
        destination = target / name
        assert not destination.exists(), '保留已有交接文件；不要覆盖：' + str(destination)
        shutil.copyfile(original, destination)
        fingerprint = hashlib.sha256(destination.read_bytes()).hexdigest()
        assert fingerprint == hashlib.sha256(original.read_bytes()).hexdigest()
        samples[name] = dict(source=str(original), sha256=fingerprint)
    evidence = {}
    sources = source_fingerprints()
    for suite in ('environment', 'domain', 'business', 'ui'):
        files = sorted((ROOT / 'checks').glob(suite + '_*_result.json'))
        report = json.loads(files[-1].read_text(encoding='utf-8-sig'))
        assert report['exit_code'] == 0 and not report['timed_out'] and report['timeout_seconds'] == 60
        assert report['source_sha256'] == sources, '测试后源码发生变化：' + suite
        evidence[suite] = dict(result=str(files[-1].relative_to(ROOT)), log=report['log'],
                               start=report['start'], end=report['end'], elapsed_seconds=report['elapsed_seconds'],
                               exit_code=0, timed_out=False, timeout_seconds=60)
    index = dict(source_sha256=sources, suites=evidence, samples=samples,
                 ui_scope='当前worktree原绘图UI；未集成DS新业务UI',
                 implemented='0.1.0业务结构/引用/单位录入及原子保存重开',
                 not_implemented=['ProblemSnapshot编译', '求解', '约束求值', '库存预留', '多天调度'])
    output = target / '证据索引.json'
    output.write_text(json.dumps(index, ensure_ascii=False, indent=2) + '\n', encoding='utf-8')
    print(json.dumps(dict(index_path=str(output), suites=evidence, samples=list(samples)), ensure_ascii=False), flush=True)


if __name__ == '__main__':
    main()
