"""Exercise the packaged launcher twice and verify the UI assets served by its worker."""
import json
import re
import subprocess
import sys
import time
from html.parser import HTMLParser
from pathlib import Path
from http.client import HTTPConnection
from urllib.parse import urlsplit

app = Path(sys.argv[1]).resolve()
sys.path.insert(0, str(app))
from startup_state import REVISION

class Assets(HTMLParser):
    def __init__(self):
        super().__init__()
        self.paths = set()

    def handle_starttag(self, tag, attrs):
        for key, value in attrs:
            if key in ('src', 'href') and (value or '').startswith('/web/'):
                self.paths.add(value)

def launch():
    output = subprocess.check_output([sys.executable, str(app / 'launch.py'), '--no-open'],
                                     cwd=app, timeout=110, text=True, encoding='utf8')
    return re.search(r'^HARDYS_READY (http://127\.0\.0\.1:\d+)\s*$', output, re.M)[1]

def read(url, data=None, headers=None):
    address = urlsplit(url)
    connection = HTTPConnection(address.hostname, address.port, timeout=10)
    try:
        connection.request('GET' if data is None else 'POST', address.path or '/',
                           body=data, headers=headers or {})
        response = connection.getresponse()
        assert response.status == 200, (address.path, response.status)
        return response.read()
    finally:
        connection.close()

for source in sorted(app.glob('*.py')):
    compile(source.read_bytes(), str(source), 'exec')
for script in sorted((app / 'web').glob('*.js')):
    subprocess.run(['node', '--check', str(script)], check=True, timeout=30)
base = launch()
try:
    identity = json.loads(read(base + '/health'))
    assert identity['revision'] == REVISION == '11.2-followup-20261130-r2'
    assert launch() == base and json.loads(read(base + '/health')) == identity
    assets = Assets()
    assets.feed(read(base + '/').decode('utf8'))
    assert '/web/followup_20261130_r2.html' in assets.paths
    for path in sorted(assets.paths):
        assert read(base + path) == (app / path.lstrip('/')).read_bytes(), path
    print(json.dumps({'startup_and_reuse': True, 'revision': REVISION,
                      'checked_python_modules': len(list(app.glob('*.py'))),
                      'checked_javascript_files': len(list((app/'web').glob('*.js'))),
                      'served_ui_assets': sorted(assets.paths)}))
finally:
    token = json.loads(read(base + '/api/session'))['token']
    read(base + '/api/shutdown', data=b'{}', headers={'X-Hardys-Token': token, 'Content-Type': 'application/json'})
    for _ in range(100):
        try:
            read(base + '/health')
        except OSError:
            break
        time.sleep(.1)
    else:
        raise AssertionError('Worker did not shut down')
