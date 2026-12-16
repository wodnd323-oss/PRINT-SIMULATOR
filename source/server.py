"""HARDYS local print/photo comparison app. Binds to loopback only."""
import math,copy,io,shutil,tempfile
from contextlib import closing
import argparse,concurrent.futures,datetime,hashlib,http.server,json,mimetypes,os,pathlib,secrets,socket,sys,threading,time,traceback,urllib.parse,webbrowser
from PIL import Image,ImageCms
from pypdf import PdfReader
from color_model import PhotoModel,read_srgb,save_srgb,SRGB
BASE=pathlib.Path(__file__).resolve().parent
from startup_state import BUILD,REVISION,ROOT_ID,atomic_json,publish,publish_active
STARTUP_ID=None
for name in ['state','state/history','uploads','renders','exports','assets/user_photos']:(BASE/name).mkdir(parents=True,exist_ok=True)
MODEL_PATH=BASE/'state/calibration.json'
PIPELINE='source_srgb_photo_v11'
MIGRATION_NOTICE=None
TOKEN=secrets.token_urlsafe(24)
JOBS={};LOCK=threading.RLock();POOL=concurrent.futures.ThreadPoolExecutor(max_workers=1)
MAX_UPLOAD=220*1024*1024

def load_json(path):return json.loads(path.read_text('utf8'))
def write_json(path,obj):
    atomic_json(path, obj)
def validate_model(doc):
    if not isinstance(doc,dict) or doc.get('pipeline')!=PIPELINE or doc.get('schema_version')!=11:
        raise ValueError('이전 보정은 입력 처리 방식이 다릅니다. v11 기준을 사용하거나 새 원본에서 다시 표본을 선택해 주세요.')
    anchors=doc.get('anchors')
    if not isinstance(anchors,list) or len(anchors)>128:raise ValueError('기준점은 최대 128개입니다.')
    for a in anchors:
        if not isinstance(a,dict):raise ValueError('기준점 형식을 확인해 주세요.')
        if 'enabled' in a and not isinstance(a['enabled'], bool):
            raise ValueError('기준점 사용 여부는 true 또는 false여야 합니다.')
        for key in ('source_rgb','target_rgb'):
            color=a.get(key)
            if not isinstance(color,list) or len(color)!=3 or any(type(v) not in (int,float) or not math.isfinite(v) or not 0<=v<=255 for v in color):raise ValueError('기준점 RGB는 유한한 0~255 숫자 3개여야 합니다.')
    for key,default,lo,hi in [('radius',26,1,100),('max_delta',32,0,100)]:
        value=doc.get(key,default)
        if type(value) not in (int,float) or not math.isfinite(value) or not lo<=value<=hi:raise ValueError('보정 파라미터 범위를 확인해 주세요: '+key)
    return doc

def initialize_model():
    global MIGRATION_NOTICE
    default=validate_model(load_json(BASE/'default_calibration.json'))
    if MODEL_PATH.exists():
        try:validate_model(load_json(MODEL_PATH));return
        except (ValueError,TypeError,KeyError):
            stamp=datetime.datetime.now().strftime('%Y%m%d_%H%M%S_%f')
            backup=BASE/'state/history'/('pre_v11_'+stamp+'.json')
            backup.write_bytes(MODEL_PATH.read_bytes())
            MIGRATION_NOTICE={'backup':backup.relative_to(BASE).as_posix(),'message':'이전 또는 손상된 보정을 '+backup.relative_to(BASE).as_posix()+' 에 보존하고 v11 기본 보정으로 시작했습니다.'}
            write_json(BASE/'state/migration_notice.json',MIGRATION_NOTICE)
    write_json(MODEL_PATH,default)

def model_doc():
    with LOCK:return validate_model(load_json(MODEL_PATH))

def render_records(current_revision=True, *, catalog=False):
    records = []
    renders = BASE / 'renders'
    paths = sorted(renders.glob('*/record.json'))
    if not current_revision:
        paths.extend(renders.glob('*/partial_record.json'))
    for path in paths:
        try:
            record = load_json(path)
            pages = record.get('pages') if isinstance(record, dict) else None
            if (record.get('pipeline') != PIPELINE or not isinstance(pages, list) or not pages
                    or not all(isinstance(page, dict) for page in pages)):
                continue
            if current_revision and record.get('render_revision') != REVISION:
                continue
            ready = [bool(page.get('source')) for page in pages]
            if all(ready) or (path.name == 'partial_record.json' and any(ready)):
                records.append(record)
        except (OSError, ValueError, TypeError, KeyError, AttributeError):
            continue
    active = PDF_PAGES.records() if PDF_PAGES is not None else []
    if catalog:
        # A legacy import and a progressive import can reference different
        # ready files for one PDF. Show one choice and keep both source paths
        # available to preview and saved-anchor verification.
        by_id = {}
        for record in records:
            identifier = record.get('id')
            if isinstance(identifier, str) and (identifier not in by_id or 'progressive' in record):
                by_id[identifier] = record
        for record in active:
            by_id[record['id']] = record
        return list(by_id.values())
    return records + active

PDF_PAGES = None
initialize_model()
def public_file(name, allowed):
    if not isinstance(name, str) or not name:
        raise ValueError('파일 경로를 확인해 주세요.')
    path = (BASE / name).resolve()
    relative = path.relative_to(BASE)
    if not relative.parts or relative.parts[0] not in allowed or not path.is_file():
        raise ValueError('파일을 찾을 수 없습니다.')
    return path


def safe_asset(name):
    return public_file(name, {'assets', 'renders', 'exports'})


def sample_rgb(image, xy):
    import numpy as np
    if not isinstance(xy, list) or len(xy) != 2 or any(type(v) is not int for v in xy):
        raise ValueError('기준점 좌표를 확인해 주세요.')
    x, y = xy
    if not (0 <= x < image.width and 0 <= y < image.height):
        raise ValueError('이미지 안쪽을 선택해 주세요.')
    region = (max(0, x-3), max(0, y-3), min(image.width, x+4), min(image.height, y+4))
    pixels = np.asarray(image.crop(region)).reshape(-1, 3)
    return np.rint(np.median(pixels, axis=0)).astype(int).tolist()


def sample_asset(asset, xy):
    image, _ = read_srgb(safe_asset(asset))
    with image:
        return {'rgb': sample_rgb(image, xy), 'xy': xy, 'asset': asset}


def validate_sample_provenance(doc):
    samples = [a for a in doc['anchors'] if a.get('sample_method') == 'median7x7_srgb_v1']
    if not samples:
        return
    catalog = load_json(BASE / 'catalog.json')
    # Historical source records remain valid references for saved calibrations.
    records = catalog['cases'] + render_records(current_revision=False)
    sources = {page['source'] for record in records for page in record['pages'] if 'source' in page}
    positions = {}
    for anchor in samples:
        source = anchor.get('reference_asset')
        photo = anchor.get('photo_asset')
        if not isinstance(source, str) or source not in sources:
            raise ValueError('기준점의 원본 파일을 확인해 주세요.')
        photo_path = safe_asset(photo)
        if photo != catalog['photo'] and photo_path.parent != BASE / 'assets' / 'user_photos':
            raise ValueError('기준점의 실물 기준 사진을 확인해 주세요.')
        for asset, side in ((source, 'source'), (photo, 'target')):
            positions.setdefault(asset, []).append((anchor.get(side+'_xy'), anchor[side+'_rgb']))
    # Decode each full image once, without keeping all referenced images in memory.
    for asset, values in positions.items():
        image, _ = read_srgb(safe_asset(asset))
        with image:
            for xy, rgb in values:
                if sample_rgb(image, xy) != rgb:
                    raise ValueError('기준점의 색·좌표·원본 파일이 일치하지 않습니다. 해당 위치를 다시 선택해 주세요.')


def source_spaces(reader):
    counts={'DeviceRGB':0,'DeviceCMYK':0,'Separation':0,'ICCBased':0};seen=set()
    def walk(value,depth=0):
        if depth>10:return
        try:
            if hasattr(value,'get_object'):value=value.get_object()
            ident=id(value)
            if isinstance(value,(dict,list)):
                if ident in seen:return
                seen.add(ident)
            if isinstance(value,dict):
                for k,v in value.items():
                    if str(k) not in ['/Parent','/Metadata','/Length']:walk(v,depth+1)
            elif isinstance(value,list):
                for v in value:walk(v,depth+1)
            else:
                name=str(value).lstrip('/')
                if name in counts:counts[name]+=1
        except Exception:pass
    for page in reader.pages:walk(page.get('/Resources',{}))
    return counts

MAX_COMPLETED_JOBS = 128


class InverseCancelled(Exception):
    """Normal completion of a superseded request, not a processing error."""


class InverseTicket:
    def __init__(self):
        self.key = secrets.token_hex(24)
        self.requested = threading.Event()
        self.committing = False
        self.future = None

    def check(self):
        if self.requested.is_set():
            raise InverseCancelled()

    def begin_publish(self):
        # Cancellation and publication have a single ordering. Once a complete
        # result enters publication, later cancellation cannot undo its files.
        with LOCK:
            self.check()
            self.committing = True


_inverse_tickets = {}


def finish_job(job_id, result):
    with LOCK:
        _inverse_tickets.pop(job_id, None)
        JOBS[job_id] = result
        completed = [key for key, value in JOBS.items()
                     if value['status'] in ('done', 'error', 'cancelled') and key != job_id]
        for key in completed[:max(0, len(completed) + 1 - MAX_COMPLETED_JOBS)]:
            del JOBS[key]


def job_run(job_id, callback, ticket=None):
    with LOCK:
        if ticket is not None and ticket.requested.is_set():
            return  # A cancel while queued already installed the terminal record.
        JOBS[job_id] = {'status':'running'}
    try:
        result = callback()
        with LOCK:
            if ticket is not None:
                ticket.check()
            finish_job(job_id, {'status':'done', 'result':result})
    except InverseCancelled:
        finish_job(job_id, {'status':'cancelled'})
    except Exception as error:
        finish_job(job_id, {'status':'error','error':str(error)})
        try:
            (BASE/'state/last_error.txt').write_text(traceback.format_exc(),encoding='utf8')
        except OSError:
            pass


def job(callback, ticket=None):
    identifier = secrets.token_hex(8)
    response = {'job':identifier}
    with LOCK:
        JOBS[identifier] = {'status':'queued'}
        try:
            future = POOL.submit(job_run, identifier, callback, ticket)
        except RuntimeError:
            del JOBS[identifier]
            raise
        if ticket is not None:
            ticket.future = future
            _inverse_tickets[identifier] = ticket
            response['cancel_key'] = ticket.key
    return response


def cancel_inverse(payload):
    identifier = payload.get('job')
    key = payload.get('cancel_key')
    if not isinstance(identifier, str) or not isinstance(key, str) or not key.isascii():
        return {'accepted':False}
    with LOCK:
        ticket = _inverse_tickets.get(identifier)
        if ticket is None or ticket.committing or not secrets.compare_digest(ticket.key, key):
            return {'accepted':False}
        ticket.requested.set()
        if JOBS[identifier]['status'] == 'queued':
            ticket.future.cancel()
            finish_job(identifier, {'status':'cancelled'})
        return {'accepted':True}


def inverse_job(fn, payload, model, *, filename=None):
    """Strip transport metadata so cancellation cannot influence numerical results or cache keys."""
    args = (payload, model) if filename is None else (filename, payload, model)
    if payload.pop('_cancellable', False) is not True:
        return job(lambda: fn(*args))
    ticket = InverseTicket()
    options = {'checkpoint':ticket.check}
    if filename is not None:
        options['begin_publish'] = ticket.begin_publish
    return job(lambda: fn(*args, **options), ticket)


def store_upload(stream, length, suffix, require_pdf=False):
    """Keep queued uploads on disk and publish only complete files."""
    uploads = BASE / 'uploads'
    hasher = hashlib.sha256()
    fd, name = tempfile.mkstemp(prefix='pending_', suffix='.tmp', dir=uploads)
    temporary = pathlib.Path(name)
    try:
        with os.fdopen(fd, 'wb') as output:
            remaining = length
            while remaining:
                block = stream.read(min(1024 * 1024, remaining))
                if not block:
                    raise ValueError('파일 전송이 완료되지 않았습니다. 다시 열어 주세요.')
                output.write(block)
                hasher.update(block)
                remaining -= len(block)
        if require_pdf:
            with temporary.open('rb') as source:
                if source.read(5) != b'%PDF-':
                    raise ValueError('PDF 파일을 선택해 주세요.')
        digest = hasher.hexdigest()
        path = uploads / (digest + suffix)
        if not path.exists():
            os.replace(temporary, path)
        return path, digest
    finally:
        temporary.unlink(missing_ok=True)


def import_pdf(data, name):
    pdf, digest = store_upload(io.BytesIO(data), len(data), '.pdf', require_pdf=True)
    return render_pdf_upload(pdf, digest, name)


def render_pdf_upload(pdf, digest, name):
    directory = BASE / 'renders' / digest[:20]
    directory.mkdir(exist_ok=True)
    with pdf.open('rb') as source:
        reader = PdfReader(source)
        if reader.is_encrypted and not reader.decrypt(''):
            raise ValueError('암호가 있는 PDF는 먼저 암호를 해제해 주세요.')
        count = len(reader.pages)
        if not 1 <= count <= 50:
            raise ValueError('한 번에 1~50페이지의 PDF를 선택해 주세요.')
        spaces = source_spaces(reader)
    prefix = directory.relative_to(BASE).as_posix()
    modes = ('relative', 'paper', 'TAC300', 'source')
    pages = [{mode:f'{prefix}/page_{n:02d}_{mode}.png' for mode in modes} for n in range(1, count+1)]
    manifest = directory / 'preview_info.json'
    required = ('profile', 'source_profile_assumed', 'source_profile_description', 'source_profile_note', 'input_unchanged')
    def complete(info):
        return (isinstance(info, dict) and info.get('pipeline') == PIPELINE and info.get('render_revision') == REVISION
                and info.get('pages') == count and all(k in info for k in required)
                and all((BASE / path).is_file() and (BASE / path).stat().st_size for page in pages for path in page.values()))
    try:
        info = load_json(manifest)
    except (OSError, ValueError):
        info = None
    if not complete(info):
        from proof_pdf import render
        render(pdf, directory, dpi=120)
        info = load_json(manifest)
        if not complete(info):
            raise ValueError('PDF 미리보기 파일을 모두 생성하지 못했습니다. 다시 열어 주세요.')
    record={'id':'pdf_'+digest[:16],'name':name,'source':name,'source_sha256':digest,'kind':'pdf','page_count':info['pages'],'pages':pages,'profile':info['profile'],'embedded_profile':not info['source_profile_assumed'],'source_profile_description':info['source_profile_description'],'pipeline':PIPELINE,'render_revision':REVISION,'source_profile_note':info['source_profile_note'],'warnings':info.get('warnings',[]),'color_spaces':spaces,'input_unchanged':info['input_unchanged']}
    for field in ('source_discovered_object_icc_profiles', 'source_object_icc_profiles', 'source_object_icc_usage_scope', 'source_object_icc_usage_complete'):
        if field in info:
            record[field] = info[field]
    write_json(directory/'record.json',record)
    return record

def pdf_pages():
    global PDF_PAGES
    with LOCK:
        if PDF_PAGES is None:
            from pdf_pages import ProgressivePDF
            PDF_PAGES = ProgressivePDF(lambda: BASE, lambda callback: POOL.submit(callback), source_spaces, write_json)
        return PDF_PAGES


def import_rgb(data,name):
    path, digest = store_upload(io.BytesIO(data), len(data), pathlib.Path(name).suffix.lower())
    return render_rgb_upload(path, digest, name)


def render_rgb_upload(p, digest, name):
    out=BASE/'renders'/('rgb_'+digest[:16])
    from proof_rgb_image import proof_image
    proof_image(p,out)
    prefix=out.relative_to(BASE).as_posix();info=load_json(out/'gamut_info.json')
    record={'id':'rgb_'+digest[:16],'name':name,'source':name,'kind':'rgb','pipeline':PIPELINE,'render_revision':REVISION,'source_sha256':digest,'page_count':1,'pages':[{'relative':f'{prefix}/RGB_softproof.png','paper':f'{prefix}/RGB_softproof.png','TAC300':f'{prefix}/RGB_gamut_warning.png','rgb':f'{prefix}/RGB_reference.png','source':f'{prefix}/RGB_reference.png'}],'profile':'CoatedFOGRA39.icc','gamut_info':info}
    write_json(out/'record.json',record);return record

def publish_png(image, path):
    handle, name = tempfile.mkstemp(prefix='pending_', suffix='.png', dir=path.parent)
    os.close(handle)
    try:
        save_srgb(image, pathlib.Path(name))
        os.replace(name, path)
    finally:
        pathlib.Path(name).unlink(missing_ok=True)


# Only the most recent source/calibration pair is held in memory. Its full-size
# images stay on disk, and each strength keeps its own ordinary export files.
_last_preview_support = None


def file_digest(path):
    with path.open('rb') as stream:
        return hashlib.file_digest(stream, 'sha256').hexdigest()


def reuse_range_png(source, destination, expected_digest):
    """Publish a byte-identical copy, or recalculate if an earlier export changed."""
    if source == destination:
        try:
            return file_digest(source) == expected_digest
        except OSError:
            return False
    try:
        previous = source.open('rb')
    except OSError:
        return False
    with previous:
        handle, name = tempfile.mkstemp(prefix='pending_', suffix='.png', dir=destination.parent)
        try:
            hasher = hashlib.sha256()
            with os.fdopen(handle, 'wb') as output:
                while block := previous.read(256 * 1024):
                    hasher.update(block)
                    output.write(block)
            if hasher.hexdigest() != expected_digest:
                return False
            os.replace(name, destination)
            return True
        finally:
            pathlib.Path(name).unlink(missing_ok=True)


def preview(payload):
    global _last_preview_support
    asset=str(payload['asset'])
    # Never apply the new empirical model to legacy proofs or already predicted exports.
    records=load_json(BASE/'catalog.json')['cases']+render_records()
    allowed={page['source'] for item in records for page in item['pages'] if 'source' in page}
    if asset not in allowed:raise ValueError('원본 프로파일 입력이 없는 이전 미리보기입니다. 원본 PDF/이미지를 다시 열어 주세요.')
    p=safe_asset(asset);strength=float(payload.get('strength',1))
    if not math.isfinite(strength) or not 0<=strength<=1:raise ValueError('반영 강도는 0~1 사이의 유한한 숫자여야 합니다.')
    doc = model_doc()
    identity = json.dumps([PIPELINE, REVISION, asset, file_digest(p), doc], sort_keys=True).encode()
    common = hashlib.sha256(identity).hexdigest()
    key = hashlib.sha256(f'{common}|{strength}'.encode()).hexdigest()[:20]
    out=BASE/'exports'/key;out.mkdir(exist_ok=True)
    matched=out/'matched.png';overlay=out/'reference_range.png'
    report_path = out/'comparison_info.json'
    integrity = out/'preview_checksums.json'
    def response(statistics):
        return {'matched':matched.relative_to(BASE).as_posix(),'range':overlay.relative_to(BASE).as_posix(),
                'statistics':statistics,'export_name':f'HARDYS_global_estimate_{round(strength*100)}.png'}
    if integrity.is_file():
        try:
            hashes = load_json(integrity)
            if (hashes['identity'] == common and hashes['strength'] == strength
                    and all(file_digest(path) == hashes[path.name] for path in (report_path, matched, overlay))):
                saved = load_json(report_path)
                if saved['input_asset'] == asset and saved['strength'] == strength and 'reference_support' in saved:
                    return response(saved)
        except (OSError, ValueError, KeyError, TypeError):
            pass
    integrity.unlink(missing_ok=True)
    report_path.unlink(missing_ok=True)
    cached = _last_preview_support
    if cached is not None and (cached['identity'] != common or cached['root'] != BASE):
        cached = None
    model = cached['model'] if cached is not None else PhotoModel(doc)
    image, _ = read_srgb(p)
    with closing(image):
        if strength == 0 or not model.anchors:
            # PhotoModel.apply returns an exact copy in these two identity cases.
            publish_png(image, matched)
        else:
            with closing(model.apply(image, strength)) as adjusted:
                publish_png(adjusted, matched)
        if cached is not None and reuse_range_png(cached['path'], overlay, cached['digest']):
            digest = cached['digest']
            support = cached['support']
        else:
            from reference_support import reference_support
            with closing(model.support_overlay(image)) as coverage:
                publish_png(coverage, overlay)
            digest = file_digest(overlay)
            image.thumbnail((650, 650))
            support = reference_support(model, image)
    report={'near_reference_percent':support['near_percent'],'transition_percent':support['transition_percent'],'unsupported_percent':support['extrapolated_percent'],'reference_support':dict(support),'meaning':support['meaning']}
    report.update({'model_name':doc.get('name'),'strength':strength,'input_asset':asset,'anchors':len(model.anchors),'photo_match_only':True,'global_extrapolation':True,'fit':model.fit_information()})
    write_json(report_path, report)
    write_json(integrity, {'identity':common, 'strength':strength, matched.name:file_digest(matched),
                           overlay.name:digest, report_path.name:file_digest(report_path)})
    _last_preview_support = {'root':BASE, 'identity':common, 'model':model, 'path':overlay,
                             'digest':digest, 'support':support}
    return response(report)

def color_sample(payload):
    import math,numpy as np
    from prediction import Predictor,gamut_flags
    from reference_support import single_reference_fields
    mode=payload.get('model_mode','photo');strength=float(payload.get('strength',1))
    if not math.isfinite(strength) or not 0<=strength<=1:raise ValueError('Invalid strength')
    if mode=='icc':strength=0.
    kind='cmyk' if 'cmyk' in payload else 'rgb';point=payload[kind];cap=100 if kind=='cmyk' else 255
    if not isinstance(point,list) or len(point)!=(4 if kind=='cmyk' else 3) or any(type(v) not in (int,float) or not math.isfinite(v) or not 0<=v<=cap for v in point):raise ValueError('색상 값 범위를 확인해 주세요.')
    document=model_doc();calibration_sha256=hashlib.sha256(json.dumps(document,sort_keys=True).encode()).hexdigest()
    expected=payload.get('calibration_sha256')
    if expected is not None and expected!=calibration_sha256:raise ValueError('보정 기준이 변경됐습니다. 목표색을 다시 역산한 뒤 확인해 주세요.')
    predictor=Predictor(document,strength,mode)
    points=np.rint(np.array([point])*255/100) if kind=='cmyk' else np.rint([point])
    matched,basic,ink=predictor.forward(points,kind.upper())
    rgb=basic[0].tolist() if kind=='cmyk' else points[0].astype(int).tolist()
    support = single_reference_fields(predictor.model, basic, mode)
    return {'input_rgb':rgb,'baseline_rgb':basic[0].tolist(),'matched_rgb':matched[0].tolist(),'cmyk':np.round(ink[0]*100/255,2).tolist(),'outside_cmyk_gamut':bool(gamut_flags([rgb])[0]) if kind=='rgb' else None,'strength':strength,'model_mode':mode,'input_cmyk_profile':predictor.input_profile,'global_extrapolation':mode=='photo',**support,'calibration_sha256':calibration_sha256}

class Handler(http.server.BaseHTTPRequestHandler):
    server_version='HARDYSLocal/2.0'
    def log_message(self,format,*args):pass
    def send_headers(self,size,mime,code=200,extra=None):
        self.send_response(code);self.send_header('Content-Type',mime);self.send_header('Content-Length',str(size));self.send_header('Cache-Control','no-store');self.send_header('X-Content-Type-Options','nosniff');self.send_header('Referrer-Policy','no-referrer')
        for k,v in (extra or {}).items():self.send_header(k,v)
        self.end_headers()
    def send_bytes(self,data,mime='application/json; charset=utf-8',code=200,extra=None):
        self.send_headers(len(data),mime,code,extra)
        self.wfile.write(data)
    def send_json(self,obj,code=200):self.send_bytes(json.dumps(obj,ensure_ascii=False).encode(),code=code)
    def discard_upload(self):
        # Consume a bounded stale-session body before replying, avoiding TCP reset
        # while a browser is still transmitting a file.
        try:
            remaining=int(self.headers.get('Content-Length','0'))
            if not 0<remaining<=MAX_UPLOAD:return
            previous=self.connection.gettimeout();self.connection.settimeout(2)
            try:
                while remaining:
                    block=self.rfile.read(min(65536,remaining))
                    if not block:break
                    remaining-=len(block)
            finally:self.connection.settimeout(previous)
        except Exception:pass
    def valid_host(self):
        host=self.headers.get('Host','')
        allowed={f'127.0.0.1:{self.server.server_port}',f'localhost:{self.server.server_port}'}
        return host.lower() in allowed
    def do_GET(self):
        if not self.valid_host():return self.send_json({'error':'로컬 주소로 접속해 주세요.'},403)
        try:
            url=urllib.parse.urlsplit(self.path);route=url.path
            if route=='/health':return self.send_json({'app':'HARDYS_PrintSimulator_Global','version':BUILD,'revision':REVISION,'root_id':ROOT_ID,'pid':os.getpid(),'startup_id':STARTUP_ID})
            if route=='/api/session':return self.send_json({'token':TOKEN,'root_id':ROOT_ID,'version':BUILD})
            if route=='/api/state':
                catalog=load_json(BASE/'catalog.json');catalog['cases'] += render_records(catalog=True)
                return self.send_json({'catalog':catalog,'calibration':model_doc(),'migration_notice':MIGRATION_NOTICE})
            if route=='/api/job':
                key=urllib.parse.parse_qs(url.query).get('id',[''])[0]
                with LOCK:result=JOBS.get(key,{'status':'error','error':'작업을 찾을 수 없습니다.'})
                return self.send_json(result)
            if route=='/api/pdf-status':
                identifier=urllib.parse.parse_qs(url.query).get('id',[''])[0]
                return self.send_json(pdf_pages().status(identifier))
            if route=='/api/performance/latest':
                from performance_check import latest_report
                return self.send_json({'report':latest_report()})
            if route=='/api/model':return self.send_json(model_doc())
            if route in ['/','/index.html']:
                data=(BASE/'web/index.html').read_text('utf8').replace('__TOKEN__',TOKEN).replace('__ROOT_ID__',ROOT_ID)
                return self.send_bytes(data.encode(),'text/html; charset=utf-8')
            relative = urllib.parse.unquote(route).lstrip('/')
            try:
                p = public_file(relative, {'web', 'assets', 'renders', 'exports'})
            except (OSError, ValueError):
                return self.send_json({'error':'파일을 찾을 수 없습니다.'},404)
            with p.open('rb') as stream:
                self.send_headers(os.fstat(stream.fileno()).st_size, mimetypes.guess_type(str(p))[0] or 'application/octet-stream')
                shutil.copyfileobj(stream, self.wfile, 256 * 1024)
        except (BrokenPipeError,ConnectionResetError,ConnectionAbortedError):pass
        except Exception as e:self.send_json({'error':str(e)},400)
    def do_POST(self):
        if not self.valid_host():return self.send_json({'error':'로컬 주소로 접속해 주세요.'},403)
        try:
            if self.headers.get('X-Hardys-Token')!=TOKEN:
                self.discard_upload()
                return self.send_json({'error':'연결 정보가 갱신되었습니다. 다시 연결해 주세요.','code':'SESSION_EXPIRED'},403)
            origin=self.headers.get('Origin')
            if origin and origin!=f'http://{self.headers.get("Host")}':return self.send_json({'error':'요청 출처가 올바르지 않습니다.'},403)
            length=int(self.headers.get('Content-Length','0'))
            if length<0:return self.send_json({'error':'잘못된 요청 크기입니다.'},400)
            if length>MAX_UPLOAD:return self.send_json({'error':'220MB 이하 파일을 선택해 주세요.'},413)
            url=urllib.parse.urlsplit(self.path);route=url.path;query=urllib.parse.parse_qs(url.query)
            name=pathlib.Path(query.get('name',['선택한 파일'])[0]).name
            if route in ('/api/pdf', '/api/rgb', '/api/photo'):
                suffix = { '/api/pdf': '.pdf', '/api/photo': '.photo' }.get(route, pathlib.Path(name).suffix.lower())
                path, digest = store_upload(self.rfile, length, suffix, require_pdf=route=='/api/pdf')
                if route == '/api/pdf':
                    if query.get('progressive') == ['1']:
                        return self.send_json(job(lambda:pdf_pages().open(path, digest, name)))
                    return self.send_json(job(lambda:render_pdf_upload(path, digest, name)))
                if route == '/api/rgb':
                    return self.send_json(job(lambda:render_rgb_upload(path, digest, name)))
                from proof_rgb_image import read_image_srgb
                im,info=read_image_srgb(path)
                im.thumbnail((3000,3000));dest=BASE/'assets/user_photos'/(digest[:20]+'.png');publish_png(im,dest)
                return self.send_json({'photo':dest.relative_to(BASE).as_posix(),'info':info,'name':name})
            data = self.rfile.read(length)
            payload=json.loads(data or b'{}')
            if route=='/api/shutdown':
                self.send_json({'stopping':True})
                threading.Thread(target=self.server.shutdown,daemon=True).start()
                return
            if route=='/api/cancel-inverse':
                return self.send_json(cancel_inverse(payload))
            if route=='/api/pdf-priority':
                return self.send_json(pdf_pages().prioritize(payload['id'], payload['page']))
            if route=='/api/performance':
                from performance_check import start_check
                return self.send_json(start_check(job))
            if route=='/api/color':return self.send_json(color_sample(payload))
            if route=='/api/inverse':
                from inverse_color import inverse_color
                document=model_doc()
                return self.send_json(inverse_job(inverse_color, payload, document))
            if route=='/api/inverse-gradient':
                from inverse_gradient import inverse_gradient
                filename=safe_asset(str(payload['asset']));document=model_doc()
                return self.send_json(inverse_job(inverse_gradient, payload, document, filename=filename))
            if route=='/api/preview':return self.send_json(job(lambda:preview(payload)))
            if route=='/api/pick':
                return self.send_json(sample_asset(payload['asset'],[payload['x'],payload['y']]))
            if route in ['/api/calibration','/api/reset']:
                doc=load_json(BASE/'default_calibration.json') if route.endswith('reset') else payload
                doc=copy.deepcopy(validate_model(doc));validate_sample_provenance(doc);PhotoModel(doc)
                with LOCK:
                    stamp=datetime.datetime.now().strftime('%Y%m%d_%H%M%S_%f');write_json(BASE/'state/history'/(stamp+'.json'),model_doc());write_json(MODEL_PATH,doc)
                return self.send_json({'saved':True,'calibration':doc})
            self.send_json({'error':'알 수 없는 요청입니다.'},404)
        except (BrokenPipeError,ConnectionResetError,ConnectionAbortedError):pass
        except Exception as e:self.send_json({'error':str(e)},400)

def main():
    global STARTUP_ID
    ap=argparse.ArgumentParser();ap.add_argument('--port',type=int,default=8766);ap.add_argument('--no-open',action='store_true');ap.add_argument('--startup-id');args=ap.parse_args()
    STARTUP_ID=args.startup_id
    try:server=http.server.ThreadingHTTPServer(('127.0.0.1',args.port),Handler)
    except OSError:
        from http.client import HTTPConnection
        url=f'http://127.0.0.1:{args.port}'
        try:
            connection=HTTPConnection('127.0.0.1',args.port,timeout=2)
            try:
                connection.request('GET','/health');response=connection.getresponse();health=json.loads(response.read())
            finally:connection.close()
            if health.get('app')=='HARDYS_PrintSimulator_Global' and health.get('root_id')==ROOT_ID and health.get('version',0)>=BUILD and health.get('revision')==REVISION:
                if not args.no_open:webbrowser.open(url)
                print('ALREADY_RUNNING '+url,flush=True);return
        except Exception:pass
        server=http.server.ThreadingHTTPServer(('127.0.0.1',0),Handler)
    server.daemon_threads=True;url=f'http://127.0.0.1:{server.server_address[1]}'
    (BASE/'state/current_url.txt').write_text(url,encoding='utf8');print('LOCAL_URL '+url,flush=True)
    ready=publish(STARTUP_ID,'ready',url=url,message='비교 준비가 완료되었습니다.')
    publish_active(ready)
    if not args.no_open:webbrowser.open(url)
    try:server.serve_forever()
    except KeyboardInterrupt:pass
    finally:server.server_close();POOL.shutdown(wait=True)

if __name__=='__main__':main()
