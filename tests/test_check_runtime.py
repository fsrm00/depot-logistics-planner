from contextlib import redirect_stdout
import io
import json
from pathlib import Path
import sys
import tempfile
import unittest


from tools.check_runtime import run_recorded, succeeded


class CheckRuntimeTests(unittest.TestCase):
    def test_startup_failure_has_durable_utf8_report(self):
        with tempfile.TemporaryDirectory(prefix='启动失败_') as directory:
            logs = Path(directory)
            with redirect_stdout(io.StringIO()):
                result = run_recorded('中文启动', [str(logs / 'missing-python.exe')], 2, logs)
            self.assertFalse(succeeded(result))
            self.assertEqual(result['status'], '失败')
            self.assertIsNone(result['pid'])
            self.assertIn('startup_error', result)
            reports = list(logs.glob('*_result.json'))
            self.assertEqual(len(reports), 1)
            self.assertEqual(json.loads(reports[0].read_text(encoding='utf-8-sig'))['exit_code'], None)
            self.assertTrue(Path(result['log']).read_text(encoding='utf-8-sig'))

    def test_timeout_records_diagnostics_and_reaps_its_process(self):
        with tempfile.TemporaryDirectory(prefix='超时诊断_') as directory:
            logs = Path(directory)
            with redirect_stdout(io.StringIO()):
                result = run_recorded('timeout', [sys.executable, '-c', 'import time; time.sleep(30)'], 0.2, logs)
            self.assertFalse(succeeded(result))
            self.assertTrue(result['timed_out'])
            self.assertEqual(result['status'], '超时')
            self.assertIsNotNone(result['exit_code'])
            self.assertNotIn('cleanup_error', result)
            self.assertEqual(len(list(logs.glob('*_timeout.json'))), 1)


if __name__ == '__main__':
    unittest.main()
