"""Assert the follow-up fixes against an extracted candidate, never a release download."""
import argparse,os,sys,subprocess,json,pathlib
def main():
 p=argparse.ArgumentParser();p.add_argument('--audit',type=pathlib.Path,required=True);p.add_argument('--out',type=pathlib.Path,required=True);a=p.parse_args()
 root=a.audit.resolve();app=root/'released_app';
 assert os.name=='nt' and pathlib.Path(sys.executable).resolve()==(app/'runtime/python/python.exe').resolve(),'Use candidate bundled Windows Python'
 a.out.mkdir(parents=True,exist_ok=True)
 env=dict(os.environ,HARDYS_APP=str(app),PYTHONDONTWRITEBYTECODE='1',PYTHONIOENCODING='utf-8')
 checks={}
 def run(name,args):
  r=subprocess.run(args,env=env,capture_output=True,text=True,encoding='utf8',errors='replace',timeout=900)
  (a.out/(name+'.stdout.txt')).write_text(r.stdout,encoding='utf8');(a.out/(name+'.stderr.txt')).write_text(r.stderr,encoding='utf8')
  assert r.returncode==0,(name,r.stderr[-3000:],r.stdout[-3000:])
 def read(path):return json.loads(path.read_text(encoding='utf8'))
 run('ui',['node',str(pathlib.Path(__file__).with_name('test_ui.cjs'))])
 ui=read(pathlib.Path(__file__).with_name('ui_state_results.json'));assert ui['completed'];checks['UI']=ui
 run('geometry',[sys.executable,str(root/'inverse_geometry/run_inverse_geometry_audit.py')])
 geo=read(root/'inverse_geometry/inverse_geometry_results.json')
 for name in ('thin_default','thin_identity','coarse_short_axis','normal_aspect_control'):
  row=geo['tests'][name];assert row['analysis']['style']=='세로 그라데이션',row
  assert len(row['target_unique_rgb'])>1,row
  assert abs(row['measured_axis'][1])>.99,row
 for name in ('displayed_single_color_roundtrip','stale_calibration_contract','line_reversal_and_physical_angle','target_icc_and_alpha','gradient_stops_predictions_and_tac'):assert geo['tests'][name]['pass'],name
 thin=geo['tests']['thin_identity']
 assert thin['actual_stored_png_mean_delta_e76']==thin['actual_stored_png_max_delta_e76']==0,thin
 assert thin['recommended_stops']==[[5,92,124],[205,30,40]],thin
 checks['IG-01']=geo
 run('tac',[sys.executable,str(root/'inverse_geometry/run_tac_boundary_repro.py')])
 tac=read(root/'inverse_geometry/tac_boundary_results.json')
 assert not tac['finding_reproduced']
 for row in tac['variants'].values():assert row['pixels_exceeding_requested_limit']==0,row
 checks['IG-02']=tac
 run('precision',[sys.executable,str(root/'proof_inputs/portable_gray_icc_provenance.py'),'--app',str(app),'--fixtures',str(root/'proof_inputs/inputs'),'--out',str(a.out/'precision')])
 precision=read(a.out/'precision/portable_gray_icc_provenance_results.json')
 assert precision['all_checks_completed'],precision
 assert precision['checks']['gray16']['max_rgb_difference']==0
 usage=precision['checks']['unused_icc_provenance']
 assert usage['both_pixels_match_fogra_assumption'] and not usage['assumption_flag_changes_with_only_unused_resource']
 checks['PI']=precision
 sys.path.insert(0,str(app))
 import numpy as np
 from PIL import Image,ImageCms
 import io
 from proof_rgb_image import read_image_srgb
 with Image.open(root/'proof_inputs/inputs/gray16_icc_linear.png') as im:icc=im.info['icc_profile']
 native=Image.fromarray(np.arange(65536,dtype=np.uint16).reshape(256,256))
 ramp=a.out/'gray16_all_codes.png';native.save(ramp,icc_profile=icc)
 actual,meta=read_image_srgb(ramp)
 expected=ImageCms.profileToProfile(native,ImageCms.ImageCmsProfile(io.BytesIO(icc)),ImageCms.createProfile('sRGB'),outputMode='RGB',renderingIntent=1,flags=ImageCms.Flags.BLACKPOINTCOMPENSATION)
 assert np.array_equal(np.asarray(actual),np.asarray(expected))
 assert any('8비트' in text for text in meta['input_warnings'])
 checks['gray16_all_65536_codes']={'max_rgb_difference':0,'metadata':meta}
 from pypdf import PdfReader,PdfWriter
 from pypdf.generic import DecodedStreamObject,NameObject
 import proof_pdf
 fixture=root/'proof_inputs/inputs/unprofiled_cmyk_unused_gracol_resource.pdf'
 reader=PdfReader(fixture);discovered,_=proof_pdf.object_icc_profiles(reader);used,_=proof_pdf.object_icc_profiles(reader,used_only=True)
 assert len(discovered)==1 and not used
 writer=PdfWriter();writer.add_page(reader.pages[0])
 content=DecodedStreamObject();content.set_data(reader.pages[0].get_contents().get_data().replace(b'/DeviceCMYK cs',b'/Unused cs'))
 writer.pages[0][NameObject('/Contents')]=writer._add_object(content)
 used_path=a.out/'used_icc.pdf'
 with used_path.open('wb') as f:writer.write(f)
 used,_=proof_pdf.object_icc_profiles(PdfReader(used_path),used_only=True);assert len(used)==1
 checks['used_vs_registered_icc']={'registered':1,'unused_confirmed':0,'used_confirmed':1}
 (a.out/'CANDIDATE_VERIFICATION.json').write_text(json.dumps({'all_pass':True,'app':str(app),'checks':checks},ensure_ascii=False,indent=2)+'\n',encoding='utf8')
 print(json.dumps({'all_pass':True,'ui_checks':len(ui['checks']),'gray16_max_rgb_difference':precision['checks']['gray16']['max_rgb_difference'],
 'unused_icc_pixels_unchanged':usage['both_pixels_match_fogra_assumption'],
 'thin_identity':geo['tests']['thin_identity'],
 'tac_saved_png':{k:{'max_percent':r['actual_saved_png_max_ink_percent'],'exceeding_pixels':r['pixels_exceeding_requested_limit']} for k,r in tac['variants'].items()}},ensure_ascii=False))
if __name__=='__main__':main()
