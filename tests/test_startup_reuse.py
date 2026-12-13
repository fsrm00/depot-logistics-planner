"""Verify single-instance service metadata, port fallback, and reuse on startup."""
import json
import os
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import patch

from web_api import app_server


class StartupReuseTests(unittest.TestCase):
    def test_bind_preferred_server_falls_back_when_8765_busy(self):
        real_bind = app_server.bind_server
        attempted = []

        def fake_bind(handler, port):
            attempted.append(port)
            if port == 8765:
                raise OSError('Address already in use')
            return real_bind(handler, 0)

        server = None
        try:
            with patch.object(app_server, 'bind_server', side_effect=fake_bind):
                server = app_server._bind_preferred_server(app_server.Handler, None)
            self.assertEqual(attempted[:2], [8765, 8766])
            self.assertIsNotNone(server)
        finally:
            if server is not None:
                server.server_close()

    def test_service_meta_write_discover_and_remove(self):
        with tempfile.TemporaryDirectory(prefix='service_meta_') as tmp:
            base = Path(tmp)
            url = 'http://127.0.0.1:19999'
            app_server._write_service_meta(base, 19999, url)
            meta_file = base / '.service.json'
            self.assertTrue(meta_file.exists())
            data = json.loads(meta_file.read_text(encoding='utf-8'))
            self.assertEqual(data['port'], 19999)
            self.assertEqual(data['url'], url)
            self.assertEqual(data['pid'], os.getpid())

            with patch.object(app_server, '_probe_service_url', return_value=True):
                found = app_server._discover_running_service(base, isolated=True)
            self.assertEqual(found, url)

            app_server._remove_service_meta(base)
            self.assertFalse(meta_file.exists())

    def test_second_instance_reuses_running_isolated_service(self):
        if os.name != 'nt':
            self.skipTest('Windows instance lock reuse test')
        root = Path(__file__).resolve().parents[1]
        with tempfile.TemporaryDirectory(prefix='startup_reuse_', ignore_cleanup_errors=True) as tmp:
            data_dir = Path(tmp) / 'isolated_data'
            cmd = [
                sys.executable,
                '-X', 'utf8',
                '-u', str(root / 'app.py'),
                '--isolated-test',
                '--data-dir', str(data_dir),
                '--port', '0',
                '--no-browser',
            ]
            proc1 = subprocess.Popen(
                cmd,
                cwd=str(root),
                stdout=subprocess.PIPE,
                stderr=subprocess.STDOUT,
            )
            try:
                meta_file = data_dir / '.service.json'
                deadline = time.time() + 15
                meta = None
                while time.time() < deadline:
                    if meta_file.exists():
                        try:
                            meta = json.loads(meta_file.read_text(encoding='utf-8'))
                            if meta.get('url') and app_server._probe_service_url(meta['url']):
                                break
                        except Exception:
                            pass
                    if proc1.poll() is not None:
                        break
                    time.sleep(0.2)
                self.assertIsNotNone(meta, 'First instance did not write .service.json in time')
                expected_url = meta['url']

                proc2 = subprocess.run(
                    cmd,
                    cwd=str(root),
                    capture_output=True,
                    timeout=15,
                )
                out2 = (proc2.stdout or b'').decode('utf-8', errors='replace')
                err2 = (proc2.stderr or b'').decode('utf-8', errors='replace')
                self.assertEqual(proc2.returncode, 0, msg=f'stdout={out2}\nstderr={err2}')
                self.assertIn(expected_url, out2)
                self.assertIn('检测到当前数据目录已有服务运行', out2)
            finally:
                proc1.terminate()
                try:
                    proc1.wait(timeout=5)
                except subprocess.TimeoutExpired:
                    proc1.kill()
                    proc1.wait(timeout=5)
                if proc1.stdout is not None:
                    proc1.stdout.close()


if __name__ == '__main__':
    unittest.main()
