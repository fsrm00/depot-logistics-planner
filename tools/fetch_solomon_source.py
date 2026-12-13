"""Bounded download of official SINTEF source artifacts, without replacement."""
import argparse
import datetime
import hashlib
from html.parser import HTMLParser
import json
from pathlib import Path
from urllib.parse import urljoin, urlparse
from urllib.request import Request, urlopen


class Links(HTMLParser):
    def __init__(self):
        super().__init__()
        self.links = []
        self.current = None

    def handle_starttag(self, tag, attrs):
        if tag == 'a':
            self.current = dict(attrs).get('href')

    def handle_data(self, data):
        if self.current and data.strip():
            self.links.append(dict(href=self.current, text=data.strip()))

    def handle_endtag(self, tag):
        if tag == 'a':
            self.current = None


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('--url', required=True)
    parser.add_argument('--output', required=True)
    args = parser.parse_args()
    assert urlparse(args.url).scheme == 'https' and urlparse(args.url).hostname == 'www.sintef.no'
    target = Path(args.output).resolve()
    assert not target.exists(), '保留已有原件，不覆盖'
    target.parent.mkdir(parents=True, exist_ok=True)
    started = datetime.datetime.now().astimezone().isoformat()
    request = Request(args.url, headers={'User-Agent': 'WarehousePlanner-C101-import/1.0'})
    with urlopen(request, timeout=20) as response:
        content = response.read(20_000_001)
        assert len(content) <= 20_000_000
        result = dict(url=args.url, final_url=response.url, status=response.status,
                      content_type=response.headers.get('Content-Type'), started=started,
                      retrieved_at=datetime.datetime.now().astimezone().isoformat(),
                      sha256=hashlib.sha256(content).hexdigest(), bytes=len(content), path=str(target))
    with target.open('xb') as output:
        output.write(content)
    target.with_name(target.name + '.source.json').write_text(
        json.dumps(result, ensure_ascii=False, indent=2) + '\n', encoding='utf-8')
    if 'html' in (result['content_type'] or ''):
        parsed = Links()
        parsed.feed(content.decode('utf-8-sig'))
        result['links'] = [dict(url=urljoin(args.url, link['href']), text=link['text'])
                           for link in parsed.links if any(word in (link['href'] + link['text']).lower()
                           for word in ['.zip', 'instance', 'c101', 'distance', 'solomon'])]
    print(json.dumps(result, ensure_ascii=False, indent=2), flush=True)


if __name__ == '__main__':
    main()
