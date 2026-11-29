"""Assert the follow-up fixes against an extracted candidate, never a release download."""
import argparse,os,sys,subprocess,json,pathlib
def main():
 p=argparse.ArgumentParser();p.add_argument('--audit',type=pathlib.Path,required=True);p.add_argument('--out',type=pathlib.Path,required=True);a=p.parse_args()
 root=a.audit.resolve();app=root/'released_app';a.out.mkdir(parents=True,exist_ok=True)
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
 (a.out/'CANDIDATE_VERIFICATION.json').write_text(json.dumps({'all_pass':True,'app':str(app),'checks':checks},ensure_ascii=False,indent=2)+'\n',encoding='utf8')
 print('Candidate regression checks passed')
if __name__=='__main__':main()
