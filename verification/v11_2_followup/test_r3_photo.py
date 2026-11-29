"""Compare all image proof outputs from two extracted Windows installations."""
import argparse
import hashlib
import json
import os
from pathlib import Path
import statistics
import subprocess
import sys
import tempfile
import time

sys.path.insert(0,str(Path(__file__).resolve().parent))
from benchmark_model_review import peak_working_set


def make_fixtures(app, folder):
    import numpy as np
    from PIL import Image
    import shutil

    shutil.copyfile(app / 'assets/printed_case_reference.png', folder / 'case7.png')
    width,height=3072,2048
    y,x=np.ogrid[:height,:width]
    pixels=np.empty((height,width,3),dtype=np.uint8)
    pixels[:,:,0]=(x//5+y//31)%256
    pixels[:,:,1]=(x//17+y//3)%256
    pixels[:,:,2]=(x^y)%256
    image=Image.fromarray(pixels)
    image.save(folder/'large_rgb.png')
    image.convert('CMYK').save(folder/'large_cmyk.jpg',quality=91,
        icc_profile=(app/'icc/CoatedFOGRA39.icc').read_bytes())
    image.crop((0,0,513,601)).save(folder/'rgb_transparent_color.png',transparency=(0,0,0))
    small=image.crop((0,0,471,329)).convert('RGBA')
    small.putalpha(Image.fromarray(pixels[:329,:471,2]))
    small.save(folder/'alpha.png')
    small.convert('RGB').quantize(colors=64).save(folder/'palette.png',transparency=7)
    small.convert('CMYK').save(folder/'gracol.jpg',quality=91,
        icc_profile=(app/'icc/GRACoL2013_CRPC6.icc').read_bytes())
    gray=np.arange(65536,dtype=np.uint16).reshape(256,256)
    Image.fromarray(gray).save(folder/'gray16.png',
        icc_profile=(app/'runtime/ghostscript/iccprofiles/default_gray.icc').read_bytes())
    Image.new('RGB',(513,601),(130,130,130)).save(folder/'neutral.png')


def pixels_and_profile(path):
    from PIL import Image
    with Image.open(path) as im:
        digest=hashlib.sha256()
        for top in range(0,im.height,128):
            with im.crop((0,top,im.width,min(im.height,top+128))) as strip:
                digest.update(strip.tobytes())
        icc=im.info['icc_profile']
        # LCMS sets the creation date when creating the standard sRGB profile.
        # The entire header outside that date and all tag bytes must be identical.
        assert icc[36:40]==b'acsp'
        return [list(im.size),im.mode,digest.hexdigest(),
                hashlib.sha256(icc[:24]+bytes(12)+icc[36:]).hexdigest()]


def worker(app,original,output):
    sys.path.insert(0,str(app))
    from proof_rgb_image import proof_image
    start=time.perf_counter()
    proof_image(original,output)
    seconds=time.perf_counter()-start
    peak=peak_working_set()
    report=json.loads((output/'gamut_info.json').read_text('utf8'))
    revision=report.pop('render_revision')
    return {'seconds':seconds,'peak_mib':peak/2**20,'revision':revision,'report':report,
            'files':{name:pixels_and_profile(output/name) for name in
            ('RGB_reference.png','RGB_softproof.png','RGB_gamut_warning.png')}}


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--app',type=Path,required=True)
    parser.add_argument('--before',type=Path)
    parser.add_argument('--out',type=Path,required=True)
    parser.add_argument('--input',type=Path)
    parser.add_argument('--repeats',type=int,choices=(1,2,3,5),default=3)
    args=parser.parse_args()
    app=args.app.resolve()
    if args.input:
        print(json.dumps(worker(app,args.input,args.out)))
        return
    if not args.before:
        parser.error('--before is required for the paired comparison')
    before=args.before.resolve()
    env=dict(os.environ,OPENBLAS_NUM_THREADS='1',OMP_NUM_THREADS='1',PYTHONIOENCODING='utf-8')
    results={}
    with tempfile.TemporaryDirectory() as work:
        root=Path(work)
        make_fixtures(before,root)
        for source in sorted(root.iterdir()):
            records={'r2':[],'candidate':[]}
            for attempt in range(args.repeats):
                installations=[('r2',before),('candidate',app)]
                if attempt % 2:
                    installations.reverse()
                for name,installation in installations:
                    exe=installation/'runtime/python/python.exe'
                    output=root/f'{name}_{source.name}'
                    command=[str(exe),str(Path(__file__).resolve()),'--app',str(installation),
                             '--out',str(output),'--input',str(source)]
                    logs=subprocess.check_output(command,env=env,text=True,encoding='utf8',timeout=180)
                    records[name].append(json.loads(logs.splitlines()[-1]))
            old=records['r2'][0]
            for group in records.values():
                for actual in group:
                    assert old['report']==actual['report'],(source.name,old['report'],actual['report'])
                    assert old['files']==actual['files'],(source.name,old['files'],actual['files'])
            summary={'identical_pixels_profiles_reports':True,'gamut_alarm_percent':old['report']['gamut_alarm_percent'],
                     'files':old['files'],'paired_repetitions':args.repeats}
            for name,group in [('old',records['r2']),('new',records['candidate'])]:
                for field,places in [('seconds',4),('peak_mib',1)]:
                    values=[round(rec[field],places) for rec in group]
                    summary[name+'_'+field]=statistics.median(values)
                    summary[name+'_'+field+'_samples']=values
            results[source.name]=summary
    args.out.parent.mkdir(parents=True,exist_ok=True)
    args.out.write_text(json.dumps(results,ensure_ascii=False,indent=2)+'\n',encoding='utf8')
    print(json.dumps({k:{f:v for f,v in rec.items() if f!='files'} for k,rec in results.items()}))


if __name__=='__main__':
    main()
