"""Discrete inverse search through the existing FOGRA39 and photo model."""
import hashlib,itertools,json,math
from bisect import bisect_right
from functools import lru_cache
import numpy as np
from PIL import Image,ImageCms
from color_model import rgb_to_lab
from reference_support import single_reference_fields

# Index is the sum of four quantized ink codes. Compare in percent, exactly
# as the rendered-pixel audit does, including requests one float below a boundary.
INK_PERCENT_BY_CODE = tuple(code * 100 / 255 for code in range(4 * 255 + 1))

class _InkMetadata(ImageCms.ImageCmsProfile):
    """Cache the immutable embedded profile bytes for one inverse search."""
    def __init__(self, profile):
        super().__init__(profile.profile)
        self.filename = profile.filename
        self._serialized = None

    def tobytes(self):
        if self._serialized is None:
            self._serialized = super().tobytes()
        return self._serialized


def _inverse_predictor(document, strength, mode):
    from prediction import Predictor
    predictor = Predictor(document, strength, mode)
    # Pillow serializes the multi-MB output profile on every RGB batch,
    # even a single pixel. Only replace that new transform's metadata source;
    # leave its compiled LittleCMS transform, settings and input untouched.
    # Other Pillow implementations fall back to their normal path.
    transform = predictor.to_ink
    if getattr(transform, 'output_profile', None) is predictor.profile:
        transform.output_profile = _InkMetadata(predictor.profile)
    return predictor


def ink_code_limit(tac):
    return bisect_right(INK_PERCENT_BY_CODE, tac) - 1

def _image(points,mode):
    values=np.asarray(points,dtype=np.uint8).reshape(1,-1,len(mode))
    return Image.frombytes(mode,(values.shape[1],1),values.tobytes())

@lru_cache(maxsize=2)
def _initial_grid(dimensions):
    levels = np.rint(np.linspace(0, 255, 9)).astype(np.int16)
    return np.array(list(itertools.product(levels, repeat=dimensions)), dtype=np.int16)


@lru_cache(maxsize=2)
def _directions(dimensions):
    directions = [np.zeros(dimensions, dtype=int)]
    for count in (1, 2):
        for axes in itertools.combinations(range(dimensions), count):
            for signs in itertools.product((-1,1), repeat=count):
                delta = np.zeros(dimensions, dtype=int)
                delta[list(axes)] = signs
                directions.append(delta)
    return np.asarray(directions)


def _packed_points(points):
    # High-order channel first gives exactly the lexicographic ordering used by
    # np.unique(axis=0), including its deterministic tie break on equal scores.
    keys = points[:, 0].astype(np.uint32)
    for channel in range(1, points.shape[1]):
        keys <<= 8
        keys |= points[:, channel].astype(np.uint32)
    keys, first = np.unique(keys, return_index=True)
    return keys, points[first]


def _search(points,forward,target_lab,extra=(),project=None,coarse_tables=None,checkpoint=None):
    points=np.vstack([points,*extra]) if len(extra) else points
    dimensions=points.shape[1]

    def forward_lab(p):
        predicted,_,_,valid=forward(p)
        return rgb_to_lab(predicted),valid

    def evaluate(p, first_pass=False):
        if checkpoint is not None:
            checkpoint()
        p=np.clip(np.rint(p),0,255).astype(np.int16)
        if project is not None:p=project(p)
        keys,p=_packed_points(p)
        previous = coarse_tables.get(dimensions) if first_pass and coarse_tables is not None else None
        # Keep the original forward batch shape and order, including extra
        # seed rows. BLAS may dispatch a singleton differently than a matrix.
        if previous is not None and np.array_equal(previous[0], keys):
            _, lab, valid = previous
        else:
            lab,valid=forward_lab(p)
            if first_pass and coarse_tables is not None:
                coarse_tables[dimensions]=keys,lab,valid
        score=np.linalg.norm(lab-target_lab,axis=1)
        return p,np.where(valid,score,np.inf)
    p,score=evaluate(points,first_pass=True);best=p[np.argsort(score,kind='stable')[:16]]
    directions=_directions(dimensions)
    for step in (32,16,8,4,2,1):
        for _ in range(5):
            candidate=(best[:,None,:]+directions[None,:,:]*step).reshape(-1,dimensions)
            p,score=evaluate(candidate);order=np.argsort(score,kind='stable')[:16]
            updated=p[order]
            if np.array_equal(updated,best):break
            best=updated
    p,score=evaluate(best);index=int(np.argmin(score))
    if not math.isfinite(float(score[index])):raise ValueError('현재 잉크량 제한 안에서 후보를 찾지 못했습니다.')
    return p[index],float(score[index])

def inverse_color(payload,document,*,predictor=None,_gradient_work=None,checkpoint=None):
    rgb=payload.get('rgb')
    if not isinstance(rgb,list) or len(rgb)!=3 or any(type(v) not in (int,float) or not math.isfinite(v) or not 0<=v<=255 for v in rgb):
        raise ValueError('목표 RGB는 각각 0~255 사이로 입력해 주세요.')
    strength=float(payload.get('strength',1));tac=float(payload.get('tac',300))
    if not math.isfinite(strength) or not 0<=strength<=1:raise ValueError('반영 강도는 0~1 사이여야 합니다.')
    if not math.isfinite(tac) or not 100<=tac<=400:raise ValueError('총 잉크량 상한은 100~400%여야 합니다.')
    rgb=np.rint(rgb).astype(int);target_lab=rgb_to_lab(rgb)
    limit=ink_code_limit(tac)
    from prediction import gamut_flags
    mode=payload.get('model_mode','photo')
    if mode=='icc':strength=0.
    if checkpoint is not None:
        checkpoint()
    if predictor is None:
        predictor=_inverse_predictor(document,strength,mode)
    elif predictor.mode!=mode or predictor.strength!=strength or predictor.model.document is not document:
        raise ValueError('역산과 정방향 계산의 모드·강도·보정 기준이 일치해야 합니다.')
    to_ink=predictor.to_ink
    def forward(points,input_mode='CMYK'):
        predicted,baseline,cmyk=predictor.forward(points,input_mode)
        return predicted,baseline,cmyk,cmyk.sum(axis=1)<=limit
    def project(points):
        factor=np.minimum(1,limit/np.maximum(points.sum(axis=1),1))
        return np.floor(points*factor[:,None]+1e-8).astype(int)
    # A gradient owns this scratch dictionary for one request; no calibration,
    # profile or fitted values are cached across requests.
    tables = _gradient_work['coarse_tables'] if _gradient_work is not None else None
    cgrid=_initial_grid(4)
    seed=np.asarray(ImageCms.applyTransform(_image([rgb],'RGB'),to_ink)).reshape(-1,4)
    cpoint,cdelta=_search(cgrid,forward,target_lab,extra=(seed,),project=project,coarse_tables=tables,checkpoint=checkpoint)
    cp,base,cink,_=forward([cpoint])
    rgrid=_initial_grid(3)
    rpoint,rdelta=_search(rgrid,lambda p:forward(p,'RGB'),target_lab,extra=(np.vstack([base,rgb]),),coarse_tables=tables,checkpoint=checkpoint)
    rp,rbase,rink,_=forward([rpoint],'RGB')
    def record(point,predicted,baseline,ink,delta,kind):
        # Round displayed channels down so their decimal sum also respects TAC.
        # Report the physical separation total from its original 8-bit codes.
        percentages=(np.floor(ink[0]*10000/255)/100).tolist()
        return {'input_rgb':point.tolist() if kind=='rgb' else baseline[0].tolist(),
                'cmyk':percentages,'predicted_rgb':predicted[0].tolist(),
                'baseline_rgb':baseline[0].tolist(),'delta_e76':round(delta,2),
                'total_ink_percent':round(INK_PERCENT_BY_CODE[int(ink[0].sum())],2),
                **single_reference_fields(predictor.model,baseline,mode)}
    cresult=record(cpoint,cp,base,cink,cdelta,'cmyk')
    rresult=record(rpoint,rp,rbase,rink,rdelta,'rgb')
    if checkpoint is not None:
        checkpoint()
    gamut_warning=bool(gamut_flags([rgb])[0]) if _gradient_work is None else _gradient_work['target_alarms'][tuple(rgb)]
    assessment='difficult' if cdelta>5 else 'gamut_warning' if gamut_warning else 'close' if cdelta<=2 else 'approximate'
    return {'target_rgb':rgb.tolist(),'cmyk_result':cresult,'rgb_result':rresult,
            'assessment':assessment,'icc_gamut_warning':gamut_warning,'strength':strength,'tac_limit':tac,'model_mode':mode,'input_cmyk_profile':predictor.input_profile,
            'model_name':document.get('name'),'calibration_sha256':hashlib.sha256(json.dumps(document,sort_keys=True).encode()).hexdigest(),
            'metric':'Delta E 76, sRGB-derived D65 Lab','thresholds':{'close':2,'approximate':5},
            'scope':'Source sRGB photo estimate OR separate FOGRA39 proof; numerical candidates, not measured print validation. CMYK output must be tagged with input_cmyk_profile.'}
