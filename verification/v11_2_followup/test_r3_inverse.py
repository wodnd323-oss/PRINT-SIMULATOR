"""Pair R2/candidate inverse results and measure full synchronous API work."""
import argparse
import hashlib
import json
import os
from pathlib import Path
import sys
import tempfile
from time import perf_counter

os.environ.update(OPENBLAS_NUM_THREADS='1', OMP_NUM_THREADS='1', MKL_NUM_THREADS='1')
import numpy as np
from PIL import Image

def measure(app):
    sys.path.insert(0, str(app))
    import inverse_gradient as gradient
    from inverse_color import inverse_color
    doc = json.loads((app/'default_calibration.json').read_text(encoding='utf8'))
    checks = {}
    with tempfile.TemporaryDirectory() as temporary:
        root = Path(temporary)
        gradient.BASE = root
        (root/'exports').mkdir()
        x = np.linspace(0,1,640)
        linear = np.rint([55,116,144] + x[:,None]*[116,-40,-60]).astype('uint8')
        curved = np.column_stack([np.interp(x,[0,.5,1],channel) for channel in ([10,230,20],[30,160,30],[40,70,80])]).round().astype('uint8')
        for index,(mode,strength,tac,rows) in enumerate((
                ('photo',.75,300,linear), ('icc',0,212.55,curved), ('photo',0,300,curved))):
            source = root / f'gradient{index}.png'
            Image.fromarray(np.repeat(rows[None,:,:],64,axis=0)).save(source)
            params = {'model_mode':mode,'strength':strength,'tac':tac}
            for method in ('single','gradient'):
                start = perf_counter()
                if method == 'single':
                    output = inverse_color({**params,'rgb': [65,128,174]},doc)
                else:
                    output = gradient.inverse_gradient(source,params,doc)
                elapsed = perf_counter()-start
                def digest_pngs(value):
                    # Temporary export folder names contain the unique file mtime.
                    # Compare the entire returned document, replacing file paths
                    # with actual decoded pixels, dimensions and color space.
                    if isinstance(value, dict):
                        return {k:digest_pngs(v) for k,v in value.items()}
                    if isinstance(value,list):
                        return [digest_pngs(v) for v in value]
                    if isinstance(value,str) and value.startswith('exports/') and value.endswith('.png'):
                        with Image.open(root/value) as im:
                            return [im.mode,list(im.size),hashlib.sha256(im.tobytes()).hexdigest()]
                    return value
                checks[f'{method}_{index}']={'seconds':elapsed,'result':digest_pngs(output)}
    return checks


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--app',required=True,type=Path)
    parser.add_argument('--out',required=True,type=Path)
    parser.add_argument('--compare',type=Path)
    args=parser.parse_args()
    report=measure(args.app.resolve())
    args.out.parent.mkdir(parents=True,exist_ok=True)
    args.out.write_text(json.dumps(report,ensure_ascii=False,indent=2),encoding='utf8')
    if args.compare:
        prior=json.loads(args.compare.read_text(encoding='utf8'))
        for name,row in report.items():
            assert row['result']==prior[name]['result'], f'{name}: result or pixel mismatch; see JSON receipts'
        print(json.dumps({name:[round(prior[name]['seconds'],4),round(row['seconds'],4)] for name,row in report.items()}),flush=True)

if __name__=='__main__':
    main()
