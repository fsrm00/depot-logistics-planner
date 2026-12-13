"""只读静态测试服务器（DS 自用，不属 GPT 核心、不新增业务端点）。

用途：让 plan-viewer 与 r3 的 snapshot/result 同源加载（避免 file:// 与跨源），
并把请求写进日志，供 Playwright 断言"真实 HTTP 请求"。
只服务 plan-viewer.{html,js,css} 与 data/ 下的 .json，其余 404；不支持任何写方法。
"""
import argparse
import json
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import unquote, urlparse

UI = Path('.')
DATA = Path('.')


class Handler(BaseHTTPRequestHandler):
    def log_message(self, fmt, *args):
        pass

    def do_GET(self):
        path = unquote(urlparse(self.path).path)
        if path.startswith('/data/'):
            name = path[len('/data/'):]
            if not name or name != Path(name).name or not name.endswith('.json'):
                return self.send(404, b'not found', 'text/plain; charset=utf-8')
            file = DATA / name
            if not file.is_file():
                return self.send(404, b'not found', 'text/plain; charset=utf-8')
            return self.send(200, file.read_bytes(), 'application/json; charset=utf-8')
        name = 'plan-viewer.html' if path in ('/', '/plan-viewer.html') else path.lstrip('/')
        kind = {'.html': 'text/html; charset=utf-8', '.js': 'text/javascript; charset=utf-8',
                '.css': 'text/css; charset=utf-8'}.get(Path(name).suffix)
        if not kind or name != Path(name).name:
            return self.send(404, b'not found', 'text/plain; charset=utf-8')
        file = UI / name
        if not file.is_file():
            return self.send(404, b'not found', 'text/plain; charset=utf-8')
        return self.send(200, file.read_bytes(), kind)

    def do_POST(self):
        self.send(405, b'method not allowed', 'text/plain; charset=utf-8')

    def send(self, status, body, kind):
        self.send_response(status)
        self.send_header('Content-Type', kind)
        self.send_header('Content-Length', str(len(body)))
        self.send_header('Cache-Control', 'no-store')
        self.end_headers()
        self.wfile.write(body)


def main():
    global UI, DATA
    parser = argparse.ArgumentParser()
    parser.add_argument('--ui', type=Path, required=True)
    parser.add_argument('--data', type=Path, required=True)
    parser.add_argument('--port', type=int, default=0)
    args = parser.parse_args()
    UI = args.ui.resolve()
    DATA = args.data.resolve()
    server = ThreadingHTTPServer(('127.0.0.1', args.port), Handler)
    print('http://127.0.0.1:%d' % server.server_port, flush=True)
    print(json.dumps({'ui': str(UI), 'data': str(DATA)}, ensure_ascii=False), flush=True)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()


if __name__ == '__main__':
    main()
