"""Paired HTTP checks for R5 inverse optimizations. Run under bundled python.exe -I.

Prepares two disposable application roots; never launches the installed app or
reads user state. Timing includes POST, job polling and publishing a new export,
excludes process startup, fixture preparation and verification GETs.
"""
import argparse
from contextlib import contextmanager, ExitStack
import hashlib
from http.client import HTTPConnection
from io import BytesIO
import json
import os
from pathlib import Path
import shutil
import statistics
import subprocess
import sys
import tempfile
from time import perf_counter, sleep
from urllib.parse import urlsplit

os.environ.update(OPENBLAS_NUM_THREADS='1', OMP_NUM_THREADS='1', MKL_NUM_THREADS='1')
import numpy as np
from PIL import Image


def digest(data):
    return hashlib.sha256(data).hexdigest()


def signature(data):
    with Image.open(BytesIO(data)) as im:
        assert im.format == 'PNG'
        im.load()
        icc = im.info['icc_profile']
        assert len(icc) >= 128
        # The sRGB profile creation time is stamped separately by each process.
        return {'size':list(im.size), 'mode':im.mode, 'pixels':digest(im.tobytes()),
                'icc_without_clock':digest(icc[:24] + icc[36:])}


@contextmanager
def endpoint(app, root):
    root.mkdir()
    (root/'assets').mkdir()
    for pattern in ('*.py', 'catalog.json', 'default_calibration.json'):
        for p in app.glob(pattern):
            shutil.copy2(p, root/p.name)
    shutil.copytree(app/'icc', root/'icc')
    for path in ('case7_relative.png',):
        shutil.copy2(app/'assets'/path, root/'assets'/path)
    # Invoke the real server.py main and Handler on an ephemeral loopback port.
    proc = subprocess.Popen([
        str(app/'runtime/python/python.exe'), '-B','-I','-c',
        'import sys,os;sys.path.insert(0,os.getcwd());from server import main;main()',
        '--no-open','--port','0'], cwd=root, stdout=subprocess.PIPE, text=True,
        creationflags=getattr(subprocess, 'CREATE_NO_WINDOW', 0))
    token = None
    try:
        line = proc.stdout.readline().strip()
        assert line.startswith('LOCAL_URL http://127.0.0.1:'), line
        port = urlsplit(line.split(' ')[1]).port

        def call(path, payload=None):
            conn = HTTPConnection('127.0.0.1',port,timeout=45)
            try:
                if payload is None:
                    conn.request('GET', path)
                else:
                    conn.request('POST',path,json.dumps(payload).encode('utf8'),
                                 {'X-Hardys-Token':token, 'Content-Type':'application/json'})
                reply = conn.getresponse()
                data = reply.read()
                assert reply.status == 200, (reply.status,data[:400])
                return json.loads(data) if path.startswith('/api/') else data
            finally:
                conn.close()
        token = call('/api/session')['token']
        yield call
    finally:
        if token:
            call('/api/shutdown',{})
        try:
            proc.wait(timeout=10)
        except subprocess.TimeoutExpired:
            proc.terminate()
            proc.wait(timeout=10)


def run(call, route, payload):
    start = perf_counter()
    answer = call(route, payload)
    if 'job' in answer:
        identifier = answer['job']
        while True:
            sleep(.015)
            assert perf_counter() - start < 90
            answer = call('/api/job?id=' + identifier)
            if answer['status'] in ('running','queued'):
                continue
            assert answer['status'] == 'done', answer
            answer = answer['result']
            break
    elapsed = perf_counter()-start
    pngs = {}
    def inspect(item):
        if isinstance(item,dict):
            for value in item.values():
                inspect(value)
        elif isinstance(item,list):
            for value in item:
                inspect(value)
        elif isinstance(item,str) and item.startswith('exports/') and item.endswith('.png'):
            pngs[Path(item).name] = signature(call('/' + item))
    inspect(answer)
    if route == '/api/inverse-gradient':
        assert len(pngs) == (5 if answer['three_stop'] else 3)
        for item in (answer['two_stop'],answer['three_stop']):
            if item:
                assert item['saved_png_max_ink_percent'] <= payload['tac']
    return elapsed, digest(json.dumps(answer, sort_keys=True, allow_nan=False).encode()), pngs


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument('--base', type=Path, required=True)
    p.add_argument('--app', type=Path, required=True)
    p.add_argument('--out', type=Path, required=True)
    p.add_argument('--repeat',type=int,default=5)
    args = p.parse_args()
    assert args.repeat > 0
    apps = {'before':args.base.resolve(),'after':args.app.resolve()}
    protected = ['prediction.py', 'default_calibration.json', 'color_model.py',
                 'icc/GRACoL2013_CRPC6.icc', 'icc/CoatedFOGRA39.icc']
    hashes = {n:{f:digest((a/f).read_bytes()) for f in protected + ['inverse_color.py','inverse_gradient.py']}
              for n,a in apps.items()}
    assert all(hashes['before'][f] == hashes['after'][f] for f in protected)
    report = {'source':hashes, 'timing':'production HTTP POST to done, 15ms polling, new export per job',
              'pair_order':'alternate AB/BA; bundled Windows runtimes; BLAS threads=1',
              'png':'decoded RGB + dimensions + embedded ICC (excluding creation time)',
              'cases':{}}
    ramp = np.rint(np.linspace([32,80,138],[186,148,64],256)).astype('uint8')
    x = np.linspace(0,1,256)
    curved = np.column_stack([np.interp(x,[0,.5,1],c) for c in
                              ([10,230,20],[30,160,30],[40,70,80])]).round().astype('uint8')
    photo = {'model_mode':'photo','strength':.75,'tac':300}
    icc = {'model_mode':'icc','strength':0,'tac':212.55}
    grad, single, forward = '/api/inverse-gradient','/api/inverse','/api/color'
    cases = [
        ('gradient_photo',grad,photo,ramp,args.repeat),
        ('inverse_photo',single,{**photo,'rgb':[65,128,174]},None,args.repeat),
        ('gradient_icc',grad,icc,curved,min(3,args.repeat)),
        ('inverse_icc',single,{**icc,'rgb':[0,255,255]},None,min(3,args.repeat)),
        ('gradient_manual',grad,{**photo,'line':[[255,20],[0,20]],'tac':180},curved,1),
        ('gradient_zero',grad,{**photo,'strength':0,'rect':[8,4,240,39]},curved,1),
        ('gray_tac_floor',single,{**photo,'rgb':[30,30,30],'tac':100},None,1),
        ('saturated',single,{**photo,'rgb':[255,0,0],'strength':1},None,1),
        ('gray_icc',single,{**icc,'rgb':[128,128,128]},None,1),
        ('rgb_photo',forward,{**photo,'rgb':[0,0,255]},None,1),
        ('rgb_icc',forward,{**icc,'rgb':[255,255,255]},None,1),
        ('cmyk_photo',forward,{**photo,'cmyk':[100,33,5,0]},None,1),
        ('cmyk_icc',forward,{**icc,'cmyk':[0,0,0,70]},None,1),
    ]
    with tempfile.TemporaryDirectory() as temp, ExitStack() as stack:
        roots = {k:Path(temp)/k for k in apps}
        endpoints = {k:stack.enter_context(endpoint(a, roots[k])) for k,a in apps.items()}
        for case,route,options,rows,repeat in cases:
            times = {k:[] for k in apps}
            checks = []
            for i in range(repeat):
                payload = dict(options)
                if rows is not None:
                    payload.update(asset=f'assets/{case}_{i}.png',_cancellable=True)
                    source = roots['before']/payload['asset']
                    Image.fromarray(np.tile(rows[None],(48,1,1))).save(source)
                    shutil.copy2(source,roots['after']/payload['asset'])
                elif route == single:
                    payload.update(_cancellable=True)
                pair = {}
                for k in list(apps)[::1 if i % 2 == 0 else -1]:
                    elapsed,answer,pngs = run(endpoints[k],route,payload)
                    times[k].append(round(elapsed,6))
                    pair[k] = (answer,pngs)
                assert pair['before'] == pair['after'], (case,i,pair)
                checks.append(answer)
            medians = {k:statistics.median(t) for k,t in times.items()}
            report['cases'][case] = {'seconds':times,'median_s':medians,
                                     'equal_json_sha256':checks,'equal_last_pngs':pngs}
            print(case,medians,'pngs',len(pngs),flush=True)
    args.out.parent.mkdir(parents=True,exist_ok=True)
    args.out.write_text(json.dumps(report,indent=2)+'\n',encoding='utf8')


if __name__ == '__main__':
    main()
