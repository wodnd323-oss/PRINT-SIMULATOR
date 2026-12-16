"""ICC-aware PNG/JPEG import, print preview, and RGB gamut warning."""
import io,json,pathlib,shutil,sys,struct,tempfile,zlib
from contextlib import closing
import numpy as np
from PIL import Image,ImageCms,ImageOps,UnidentifiedImageError
from startup_state import REVISION

BASE=pathlib.Path(__file__).resolve().parent

def srgb_profile():
    return ImageCms.ImageCmsProfile(ImageCms.createProfile('sRGB'))

BPC=ImageCms.Flags.BLACKPOINTCOMPENSATION

SRGB_CHRM=(.3127,.3290,.6400,.3300,.3000,.6000,.1500,.0600)
BRADFORD=np.array([[.8951,.2664,-.1614],[-.7502,1.7135,.0367],[.0389,-.0685,1.0296]])

def _png_header(filename):
    """Read only framing needed to detect unsupported native-precision input."""
    with open(filename,'rb') as stream:
        if stream.read(8)!=b'\x89PNG\r\n\x1a\n':return {}
        result={}
        while True:
            header=stream.read(8)
            if len(header)!=8:break
            length,kind=struct.unpack('>I4s',header)
            if kind==b'IDAT':break
            if kind==b'IHDR':
                data=stream.read(length)
                if len(data)==13:result.update(bit_depth=data[8],color_type=data[9])
            elif (kind==b'tRNS' and length==2 and result.get('color_type')==0
                  and result.get('bit_depth') in (2,4)):
                sample=stream.read(2)
                if len(sample)==2:result['gray_transparent_sample']=int.from_bytes(sample,'big')
            elif kind==b'cICP':
                result['cicp']=stream.read(length) if length<=16 else b'invalid'
                if length>16:stream.seek(length,1)
            else:stream.seek(length,1)
            stream.seek(4,1)
            if kind==b'IEND':break
        return result

def _gray_alpha16(filename):
    """Decode native PNG gray/alpha pairs through Pillow's four-byte pixels.

    GA16 and RGBA8 have the same scanline lengths, Adam7 geometry and PNG
    filter stride. Reframe only the IHDR, keeping orientation and compressed
    samples unchanged, so the decoder returns all four original sample bytes.
    """
    with open(filename, 'rb') as src, tempfile.SpooledTemporaryFile(max_size=2**20) as framed:
        framed.write(src.read(8))
        while True:
            header = src.read(8)
            if len(header) != 8:
                raise ValueError('16비트 회색 PNG의 청크가 불완전합니다.')
            size, kind = struct.unpack('>I4s', header)
            if kind == b'IHDR':
                if size != 13:
                    raise ValueError('올바르지 않은 PNG 헤더입니다.')
                data = src.read(size)
                if len(data) != size or data[8:10] != bytes((16, 4)):
                    raise ValueError('16비트 회색·알파 PNG 헤더를 확인하세요.')
                data = data[:8] + bytes((8, 6)) + data[10:]
                framed.write(header + data + struct.pack('>I', zlib.crc32(kind + data)))
                src.seek(4, 1)
            elif kind in (b'IDAT', b'eXIf', b'IEND'):
                framed.write(header)
                remaining = size + 4
                while remaining:
                    part = src.read(min(remaining, 2**20))
                    if not part:
                        raise ValueError('16비트 회색 PNG가 잘렸습니다.')
                    framed.write(part)
                    remaining -= len(part)
            else:
                src.seek(size + 4, 1)
            if kind == b'IEND':
                break
        framed.seek(0)
        with Image.open(framed) as rgba:
            ImageOps.exif_transpose(rgba, in_place=True)
            width, height = rgba.size
            gray = np.empty((height, width), dtype=np.uint16)
            alpha = None
            rows = max(1, 262144 // width)
            for y in range(0, height, rows):
                end = min(y + rows, height)
                strip = np.asarray(rgba.crop((0, y, width, end)))
                # Wire order is gray MSB, gray LSB, alpha MSB, alpha LSB.
                pairs = strip.view('>u2').reshape(end - y, width, 2)
                gray[y:end] = pairs[:, :, 0]
                opacity = pairs[:, :, 1]
                if alpha is None and np.any(opacity != 65535):
                    alpha = np.empty_like(gray)
                    alpha[:y] = 65535
                if alpha is not None:
                    alpha[y:end] = opacity
        return Image.fromarray(gray), alpha


def _composite_white16(rgb, alpha):
    """Composite into the converted RGB image, limiting scratch space to a strip."""
    rows = max(1, 262144 // rgb.width)
    for y in range(0, rgb.height, rows):
        bounds = (0, y, rgb.width, min(y + rows, rgb.height))
        tile = np.array(rgb.crop(bounds))
        opacity = alpha[y:bounds[3], :, None].astype(np.uint32)
        tile[:] = 255 - ((255 - tile) * opacity + 32767) // 65535
        rgb.paste(Image.fromarray(tile), (0, y))
    return rgb


def _rgb_matrix(chrm):
    values=np.asarray(chrm,dtype=float)
    if values.shape!=(8,) or not np.isfinite(values).all():raise ValueError('invalid cHRM')
    xy=values.reshape(4,2)
    if np.any(xy[:,0]<0) or np.any(xy[:,1]<=0) or np.any(xy.sum(axis=1)>1.00001):raise ValueError('invalid cHRM coordinates')
    xyz=np.column_stack((xy[:,0]/xy[:,1],np.ones(4),(1-xy.sum(axis=1))/xy[:,1]))
    primaries=xyz[1:].T
    if np.linalg.cond(primaries)>1e8:raise ValueError('degenerate cHRM')
    scales=np.linalg.solve(primaries,xyz[0])
    if np.any(scales<=0):raise ValueError('white outside primary triangle')
    return primaries*scales,xyz[0]

def _srgb_encode(linear):
    linear=np.clip(linear,0,1)
    return np.where(linear<=.0031308,12.92*linear,1.055*np.power(linear,1/2.4)-.055)

def _png_matrix_profile(gamma,matrix,white):
    """Build an ICC RGB matrix/TRC input profile, retaining wide-gamut data.

    The PCS colorants and chad tag use Bradford adaptation to ICC D50.
    Parametric curves retain normal gamma precisely; a tabulated curve covers
    extreme valid PNG gamma values that do not fit the ICC parameter range.
    """
    original=srgb_profile().tobytes();tags={}
    for index in range(int.from_bytes(original[128:132],'big')):
        entry=132+12*index;name=original[entry:entry+4]
        offset=int.from_bytes(original[entry+4:entry+8],'big');size=int.from_bytes(original[entry+8:entry+12],'big')
        if name!=b'chrm':tags[name]=original[offset:offset+size]
    d50=np.array([.9642,1.,.8249]);adaptation=np.linalg.solve(BRADFORD,np.diag((BRADFORD@d50)/(BRADFORD@white))@BRADFORD)
    pcs=adaptation@matrix
    fixed=lambda values:struct.pack('>'+str(len(values))+'i',*[round(float(v)*65536) for v in values])
    for channel,column in zip((b'rXYZ',b'gXYZ',b'bXYZ'),pcs.T):tags[channel]=b'XYZ '+bytes(4)+fixed(column)
    tags[b'chad']=b'sf32'+bytes(4)+fixed(adaptation.reshape(-1))
    if gamma is not None:
        exponent=1/gamma
        if 1/65536<=exponent<32768:payload=b'para'+bytes(4)+struct.pack('>HHI',0,0,round(exponent*65536))
        else:
            curve=np.rint((np.linspace(0,1,4096))**exponent*65535).astype('>u2')
            payload=b'curv'+bytes(4)+struct.pack('>I',len(curve))+curve.tobytes()
        for name in (b'rTRC',b'gTRC',b'bTRC'):tags[name]=payload
    description='PNG gamma/chromaticity input'.encode('utf-16-be')
    tags[b'desc']=b'mluc'+bytes(4)+struct.pack('>II',1,12)+b'enUS'+struct.pack('>II',len(description),28)+description
    offset=132+12*len(tags);entries=[];payloads=bytearray();shared={}
    for name,data in tags.items():
        if data not in shared:
            shared[data]=offset+len(payloads);payloads.extend(data);payloads.extend(bytes((-len(data))%4))
        entries.append(name+struct.pack('>II',shared[data],len(data)))
    header=bytearray(original[:128]);header[64:68]=struct.pack('>I',1);header[84:100]=bytes(16)
    result=header+struct.pack('>I',len(tags))+b''.join(entries)+payloads;result[:4]=struct.pack('>I',len(result))
    return ImageCms.ImageCmsProfile(io.BytesIO(result))

def _png_color_input(im,metadata,warnings):
    """Interpret PNG gAMA/cHRM without clipping RGB to the sRGB gamut.

    PNG3 sections4.3,11.3.2,13.13: gAMA is the encoding exponent.
    iCCP and sRGB take precedence; the caller invokes this only without them.
    RGB receives a matrix/TRC ICC profile; neutral gray is normalized directly
    with native precision. RGB matrix profiles have a zero black point.
    """
    if 'gamma' not in metadata and 'chromaticity' not in metadata:return None
    assumed=False;gamma=metadata.get('gamma');chrm=metadata.get('chromaticity')
    if gamma is not None and (not isinstance(gamma,(float,int)) or not np.isfinite(gamma) or gamma<=0):
        warnings.append('잘못된 PNG gAMA를 무시하고 sRGB 톤 응답을 가정했습니다.');gamma=None;assumed=True
    gray=im.mode in ('1','L','LA','I','I;16','I;16B','I;16L')
    if gamma is None:
        assumed=True
        if 'gamma' not in metadata:warnings.append('PNG gAMA 없음: sRGB 톤 응답을 가정했습니다.')
    srgb_matrix,srgb_white=_rgb_matrix(SRGB_CHRM)
    if chrm is not None:
        try:matrix,white=_rgb_matrix(chrm)
        except (ValueError,TypeError,np.linalg.LinAlgError):
            warnings.append('잘못된 PNG cHRM을 무시하고 sRGB 원색·백색점을 가정했습니다.');matrix,white=srgb_matrix,srgb_white;assumed=True
    else:
        matrix,white=srgb_matrix,srgb_white
        if not gray:warnings.append('PNG cHRM 없음: sRGB 원색·백색점을 가정했습니다.');assumed=True
    label='PNG '+('gAMA='+format(gamma,'.6g') if gamma is not None else 'sRGB 톤 가정')+(' · cHRM' if chrm is not None else ' · 중성 회색' if gray else ' · sRGB 원색 가정')
    if not gray:return None,_png_matrix_profile(gamma,matrix,white),label,assumed
    if im.mode.startswith('I;16') or im.mode=='I':raw=np.asarray(im);maximum=65535
    else:raw=np.asarray(im.convert('L'));maximum=255
    raw=raw.reshape(-1,1)
    output=np.empty((len(raw),3),dtype=np.uint8)
    # Bound float working buffers even for an image near the input pixel limit.
    for start in range(0,len(raw),262144):
        samples=np.clip(raw[start:start+262144].astype(np.float64)/maximum,0,1)
        linear=np.power(samples,1/gamma) if gamma is not None else np.where(samples<=.04045,samples/12.92,((samples+.055)/1.055)**2.4)
        linear=np.repeat(linear,3,axis=1)
        output[start:start+len(samples)]=np.rint(_srgb_encode(linear)*255).astype(np.uint8)
    result=Image.fromarray(output.reshape(im.height,im.width,3))
    return result,srgb_profile(),label,assumed

def load_source(filename):
    """Preserve opaque source channels/ICC; flatten alpha only by stated convention."""
    try:
        with Image.open(filename) as original:
            if original.format not in ('JPEG','PNG'):raise ValueError('PNG 또는 JPG 이미지 파일을 선택해 주세요.')
            if original.width*original.height>80000000:raise ValueError('이미지가 너무 큽니다. 8천만 픽셀 이하로 줄여 주세요.')
            original_mode=original.mode;icc=original.info.get('icc_profile');format_name=original.format
            metadata=dict(original.info);header=_png_header(filename) if format_name=='PNG' else {}
            alpha16 = None
            if (header.get('bit_depth'), header.get('color_type')) == (16, 4):
                im, alpha16 = _gray_alpha16(filename)
            else:
                im=ImageOps.exif_transpose(original);im.load()
    except UnidentifiedImageError as exc:raise ValueError('PNG 또는 JPG 이미지를 읽을 수 없습니다.') from exc
    warnings=[];source=None;metadata_used='ICC'
    if 'cicp' in header:
        if header['cicp']!=bytes([1,13,0,1]):raise ValueError('이 PNG의 cICP/HDR 색공간은 지원하지 않습니다. 색상 관리 프로그램에서 sRGB PNG로 변환해 주세요.')
        # Recognized full-range sRGB CICP is the highest-priority color tag.
        source=srgb_profile();metadata_used='PNG cICP sRGB'
    if header.get('bit_depth')==16 and header.get('color_type')==2 and 'transparency' in metadata:
        raise ValueError('16비트 RGB PNG의 tRNS 투명색을 정확히 읽을 수 없습니다. 색상 관리 프로그램에서 RGBA PNG로 변환해 주세요.')
    if header.get('bit_depth')==16 and header.get('color_type') in (2,6):
        warnings.append('16비트 다중 채널 PNG는 이미지 디코더에서 8비트로 줄여 처리합니다. 정밀 색상 비교는 색상 관리 프로그램에서 8비트 sRGB 사본으로 변환한 뒤 확인하세요.')
    if icc and source is None:
        try:source=ImageCms.getOpenProfile(io.BytesIO(icc))
        except (ImageCms.PyCMSError,OSError,TypeError,ValueError):warnings.append('내장 ICC를 읽을 수 없어 다른 색상 정보 또는 기본값을 사용했습니다.')
    space=source.profile.xcolor_space.strip() if source else None
    gray=im.mode in ('1','L','LA','I','I;16','I;16B','I;16L')
    expected='CMYK' if im.mode=='CMYK' else 'GRAY' if gray else 'RGB'
    valid=space==expected or (gray and space=='RGB')
    assumed=not valid
    converted=None
    if not valid:
        if source:warnings.append('내장 ICC와 이미지 채널이 일치하지 않아 다른 색상 정보 또는 기본값을 사용했습니다.')
        source=None
        if format_name=='PNG' and metadata.get('srgb') in (0,1,2,3):
            source=srgb_profile();assumed=False;metadata_used='PNG sRGB'
        elif format_name=='PNG' and im.mode!='CMYK':
            result=_png_color_input(im,metadata,warnings)
            if result is not None:converted,source,description,assumed=result;metadata_used='PNG gAMA/cHRM'
        if source is None:
            source=ImageCms.getOpenProfile(str(BASE/'icc/CoatedFOGRA39.icc')) if im.mode=='CMYK' else srgb_profile()
            warnings.append('프로파일 가정: '+('Coated FOGRA39' if im.mode=='CMYK' else 'sRGB'));metadata_used='assumed'
        space=source.profile.xcolor_space.strip()
    if metadata_used!='PNG gAMA/cHRM':description=ImageCms.getProfileDescription(source).strip()
    if format_name=='PNG' and 'srgb' in metadata and metadata.get('srgb') not in (0,1,2,3):warnings.append('잘못된 PNG sRGB 표식을 무시했습니다.')
    alpha=None;flattened=False
    if im.mode!='CMYK':
        if (im.mode.startswith('I;16') or im.mode=='I') and 'transparency' in metadata:
            # PNG3 11.3.1: test the full native sample before reducing depth.
            alpha=Image.fromarray(np.where(np.asarray(im)==metadata['transparency'],0,255).astype(np.uint8))
        elif im.mode=='L' and 'gray_transparent_sample' in header:
            # Pillow expands 2/4-bit gray samples to L, but its transparency
            # metadata can remain in the original sample units. Compare the
            # wire key at the same scale *before* any ICC/gamma conversion.
            max_sample=(1 << header['bit_depth'])-1
            key=header['gray_transparent_sample']
            if key<=max_sample:
                lut=[255]*256
                lut[key*255//max_sample]=0
                alpha=im.point(lut)
            else:
                warnings.append('PNG 회색 투명값이 비트 깊이 범위를 벗어나 무시했습니다.')
        elif im.mode in ('RGBA','LA'):
            alpha=im.getchannel('A')
        elif im.mode=='PA' or 'transparency' in im.info:
            alpha=im.convert('RGBA').getchannel('A')
        native_gray16=(im.mode.startswith('I;16') or im.mode=='I') and space=='GRAY' and converted is None
        if native_gray16:
            # LCMS receives original 16-bit samples; quantize only its output.
            if im.mode != 'I;16':
                im=Image.fromarray(np.asarray(im,dtype=np.uint16))
            warnings.append('16비트 회색 원본을 내장 ICC로 직접 변환합니다. 화면·예측 출력은 8비트 RGB이므로 최종 양자화 손실은 남습니다.')
        else:
            if converted is None and (im.mode.startswith('I;16') or im.mode=='I'):
                warnings.append('회색 16비트 입력에 RGB 프로파일/가정을 적용하는 경로는 8비트 정규화를 사용합니다. 원본 정밀도를 모두 보존하지 않습니다.')
                im=Image.fromarray(np.rint(np.clip(np.asarray(im,dtype=float),0,65535)/257).astype(np.uint8))
            if converted is not None:
                im=converted
            elif space=='GRAY':
                if im.mode!='L':
                    im=im.convert('L')
            elif im.mode=='RGBA':
                im=im.convert('RGB')
            elif im.mode!='RGB':
                im=im.convert('RGBA').convert('RGB')
        if alpha16 is not None or (alpha is not None and alpha.getextrema()!=(255,255)):
            # Explicit display-referred, encoded-sRGB white composite (not linear-light).
            im=ImageCms.profileToProfile(im,source,srgb_profile(),outputMode='RGB',renderingIntent=1,flags=BPC)
            im=_composite_white16(im,alpha16) if alpha16 is not None else Image.composite(im,Image.new('RGB',im.size,'white'),alpha)
            source=srgb_profile();flattened=True
            warnings.append('투명 이미지는 색 변환 후 encoded sRGB에서 흰색에 합성한 미리보기로 검사합니다. 원본 색공간에서의 인쇄 합성이나 넓은 색역 보존을 재현하지 않습니다.')
    info={'input_mode':original_mode,'working_mode':im.mode,'source_profile':description,'embedded_icc':bool(icc),'color_metadata_used':metadata_used,'profile_assumed':assumed,'untagged_sRGB_assumption':metadata_used=='assumed' and im.mode!='CMYK','input_warnings':warnings,'rendering_intent':'relative colorimetric + black point compensation','standard_input':'encoded sRGB white-composited preview' if flattened else 'original profile and channels (gray metadata may be normalized to neutral sRGB)','alpha_composite':'encoded sRGB on white after color conversion' if flattened else None}
    return im,source,info

def read_image_srgb(filename):
    im,source,info=load_source(filename)
    rgb=ImageCms.profileToProfile(im,source,srgb_profile(),outputMode='RGB',renderingIntent=1,flags=BPC)
    rgb.info['icc_profile']=srgb_profile().tobytes()
    return rgb,info

def same_cmyk_characterization(source,target):
    # LCMS can optimize/rewrite an inverse B2A table while retaining the same
    # printed CMYK characterization. Compare device-to-PCS data before use.
    def signature(profile):
        data=profile.tobytes();tags={}
        for index in range(int.from_bytes(data[128:132],'big')):
            entry=132+12*index;name=data[entry:entry+4]
            if name not in (b'A2B0',b'A2B1',b'A2B2',b'D2B0',b'D2B1',b'D2B2',b'D2B3',b'wtpt',b'bkpt',b'chad'):continue
            offset=int.from_bytes(data[entry+4:entry+8],'big');length=int.from_bytes(data[entry+8:entry+12],'big')
            tags[name]=data[offset:offset+length]
        return data[16:24],tags
    a=signature(source);b=signature(target)
    return a==b and any(name.startswith((b'A2B',b'D2B')) for name in a[1])

def proof_image(filename,out=None):
    f=pathlib.Path(filename).resolve()
    d=pathlib.Path(out or BASE/'new_previews'/f.stem);d.mkdir(parents=True,exist_ok=True)
    im,source,report=load_source(f)
    target=ImageCms.getOpenProfile(str(BASE/'icc/CoatedFOGRA39.icc'));srgb=srgb_profile()
    same_cmyk=im.mode=='CMYK' and same_cmyk_characterization(source,target)
    flags=ImageCms.Flags.SOFTPROOFING|ImageCms.Flags.BLACKPOINTCOMPENSATION
    output_icc=srgb.tobytes()
    with closing(ImageCms.profileToProfile(im,source,srgb,outputMode='RGB',renderingIntent=1,flags=BPC)) as reference:
        reference.save(d/'RGB_reference.png',icc_profile=output_icc)
    gamut_applicable=im.mode!='CMYK'
    if same_cmyk:
        # Existing proof inks use the final display transform directly, with BPC off.
        transform=ImageCms.buildTransformFromOpenProfiles(source,srgb,'CMYK','RGB',renderingIntent=1,flags=0)
    else:
        transform=ImageCms.buildProofTransformFromOpenProfiles(source,srgb,target,im.mode,'RGB',renderingIntent=1,proofRenderingIntent=1,flags=flags)

    proof_path=d/'RGB_softproof.png'
    warning_path=d/'RGB_gamut_warning.png'
    alarm_count=0
    with closing(ImageCms.applyTransform(im,transform)) as normal:
        normal.save(proof_path,icc_profile=output_icc)
        if gamut_applicable:
            alarm_transform=ImageCms.buildProofTransformFromOpenProfiles(
                source,srgb,target,im.mode,'RGB',renderingIntent=1,proofRenderingIntent=1,
                flags=flags|ImageCms.Flags.GAMUTCHECK)
            # The same LCMS alarm transform still evaluates every source pixel.
            # The saved proof is complete, so reuse its RAM for the warning image.
            rows=max(1,262144//im.width)
            for top in range(0,im.height,rows):
                box=(0,top,im.width,min(im.height,top+rows))
                with closing(im.crop(box)) as strip, closing(ImageCms.applyTransform(strip,alarm_transform)) as alarm, closing(normal.crop(box)) as reference_strip:
                    mask=np.any(np.asarray(reference_strip)!=np.asarray(alarm),axis=2)
                count=int(np.count_nonzero(mask))
                if count:
                    normal.paste((255,0,255),box,Image.fromarray(mask))
                    alarm_count+=count
        if alarm_count:
            normal.save(warning_path,icc_profile=output_icc)
        else:
            shutil.copyfile(proof_path,warning_path)
    report.update({'source':f.name,'render_revision':REVISION,'proof_profile':'Coated FOGRA39 (ISO 12647-2:2004)',
                   'proof_rendering':'source -> FOGRA relative + BPC; FOGRA -> sRGB relative, BPC off to retain simulated ink black',
                   'gamut_check_applicable':gamut_applicable,
                   'gamut_alarm_percent':round(alarm_count/(im.width*im.height)*100,3) if gamut_applicable else None,
                   'warning':'자주색은 RGB 원본의 인쇄 색역 초과 추정입니다. CMYK 입력에서는 변환 전 RGB 색역을 판정하지 않습니다. 원본 파일은 변경하지 않습니다.'})
    (d/'gamut_info.json').write_text(json.dumps(report,ensure_ascii=False,indent=2),encoding='utf8')
    print(json.dumps(report,ensure_ascii=False));return d

if __name__=='__main__':
    f=sys.argv[1] if len(sys.argv)>1 else None
    if not f:
        from native_dialogs import choose_file,notify
        interactive=True;f=choose_file('HARDYS - PNG/JPG 이미지를 선택하세요','rgb')
    if f:
        try:
            d=proof_image(f)
            if 'interactive' in locals():notify('HARDYS',str(d))
        except Exception as exc:
            if 'interactive' in locals():notify('HARDYS',str(exc),error=True)
            else:raise
