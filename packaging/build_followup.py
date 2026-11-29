"""Build an isolated follow-up candidate from the pinned V11.2 ZIP."""
import argparse,hashlib,json,zipfile
from pathlib import Path
BASE_SHA='b0f3fecb39a029c7b3da129a2f3bdec4b9b0cf26a2d98a3556b0e15a802b307b'
def sha(data):return hashlib.sha256(data).hexdigest()
def main():
 p=argparse.ArgumentParser();p.add_argument('--base',type=Path,required=True);p.add_argument('--out',type=Path,required=True);a=p.parse_args()
 assert sha(a.base.read_bytes())==BASE_SHA
 root=Path(__file__).resolve().parents[1];a.out.mkdir(parents=True,exist_ok=True)
 paths=['web/app.js','web/gradient.js','inverse_gradient.py','proof_rgb_image.py','proof_pdf.py','server.py','startup_state.py','web/index.html','web/followup_20261130.html']
 overlays={n:(root/'source'/n).read_bytes() for n in paths}
 with zipfile.ZipFile(a.base) as z:
  entries={n.split('/',1)[1]:z.read(n) for n in z.namelist() if not n.endswith('/')}
 previous=dict(entries);entries.update(overlays)
 manifest=json.loads(entries['RELEASE_MANIFEST.json'])
 manifest.update(revision='11.2-followup-candidate',date='2026-11-30',origin_zip_sha256=BASE_SHA,
   origin='V11.2 with eight review fixes; candidate verification receipts are external')
 manifest['files']=[{'path':n,'bytes':len(d),'sha256':sha(d)} for n,d in sorted(entries.items()) if n!='RELEASE_MANIFEST.json']
 entries['RELEASE_MANIFEST.json']=(json.dumps(manifest,ensure_ascii=False,indent=2)+'\n').encode()
 changed={n:d for n,d in entries.items() if previous.get(n)!=d}
 assert not any(n.split('/')[0] in ('state','uploads','exports','renders','runtime') for n in changed)
 full=a.out/'HARDYS_PrintSimulator_v11_2_Followup_20261130_Full_Install.zip'
 patch=a.out/'HARDYS_PrintSimulator_v11_2_Followup_20261130_Update.zip'
 def write(path,records,prefix):
  with zipfile.ZipFile(path,'w',zipfile.ZIP_DEFLATED,compresslevel=6) as z:
   for n,d in sorted(records.items()):
    info=zipfile.ZipInfo(prefix+n,date_time=(2026,11,30,0,0,0));info.compress_type=zipfile.ZIP_DEFLATED;z.writestr(info,d)
 write(full,entries,'HARDYS_PrintSimulator_v11_2_Followup/')
 write(patch,changed,'UPDATE_FILES/')
 # Apply the patch to V11.2 and compare every product file, preserving user data.
 user={'state/calibration.json':b'user calibration sentinel','uploads/user.pdf':b'user upload sentinel','exports/user.png':b'user export sentinel'}
 patched=dict(previous);patched.update(user)
 with zipfile.ZipFile(patch) as z:
  for n in z.namelist():patched[n[len('UPDATE_FILES/'):]]=z.read(n)
 with zipfile.ZipFile(full) as z:
  assert z.testzip() is None
  for n,d in entries.items():assert patched[n]==d==z.read('HARDYS_PrintSimulator_v11_2_Followup/'+n),n
 assert all(patched[n]==d for n,d in user.items())
 receipt={'base_sha256':BASE_SHA,'all_product_hashes_match':True,'product_files':len(entries),'patch_files':len(changed),
  'user_calibration_upload_export_preserved':True,'photo_model_profiles_defaults_unchanged':all(entries[n]==previous[n] for n in entries if n.startswith('icc/') or n in ('color_model.py','prediction.py','default_calibration.json')),
  'artifacts':[{'name':x.name,'bytes':x.stat().st_size,'sha256':sha(x.read_bytes())} for x in (full,patch)]}
 (a.out/'BUILD_VERIFICATION.json').write_text(json.dumps(receipt,indent=2)+'\n',encoding='utf8')
 (a.out/'SHA256SUMS').write_text(''.join(row['sha256']+'  '+row['name']+'\n' for row in receipt['artifacts']),encoding='utf8')
 print(json.dumps(receipt))
if __name__=='__main__':main()
