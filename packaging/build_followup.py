"""Build and check the R4 full install and V11.2 overlay from a pinned original."""
import argparse
import hashlib
import json
import subprocess
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
BASE_COMMIT = '23074d119fbc48cfbf8b63579634d77642fad5fa'
BASE_SHA = 'b0f3fecb39a029c7b3da129a2f3bdec4b9b0cf26a2d98a3556b0e15a802b307b'
VERSION = '11.2-followup-20261130-r4'
PREFIX = 'HARDYS_PrintSimulator_v11_2_Followup_R4/'
STEM = 'HARDYS_PrintSimulator_v11_2_Followup_20261130_R4'
PROTECTED = {'state', 'uploads', 'exports', 'renders', 'runtime'}

def digest(data):
    return hashlib.sha256(data).hexdigest()

def read_zip(path, prefix):
    with zipfile.ZipFile(path) as archive:
        result = {}
        for entry in archive.infolist():
            if entry.is_dir():
                continue
            if not entry.filename.startswith(prefix):
                raise ValueError(f'Unexpected ZIP root in {entry.filename}')
            name = entry.filename[len(prefix):]
            if not name or name in result:
                raise ValueError(f'Duplicate or empty ZIP entry: {name}')
            result[name] = archive.read(entry)
        return result

def write_zip(path, files, prefix):
    with zipfile.ZipFile(path, 'w') as archive:
        for name, data in sorted(files.items()):
            entry = zipfile.ZipInfo(prefix + name, date_time=(2026, 11, 30, 0, 0, 0))
            archive.writestr(entry, data, compress_type=zipfile.ZIP_DEFLATED, compresslevel=6)

def source_changes():
    # An update is an overlay. Refuse deletions, renames and user/runtime files.
    output = subprocess.check_output(
        ['git', '-C', str(ROOT), 'diff', '--no-renames', '--name-status', '-z',
         BASE_COMMIT, 'HEAD', '--', 'source/']).decode('utf8').split('\0')
    changes = {}
    for status, path in zip(output[0:-1:2], output[1::2]):
        relative = Path(path).relative_to('source').as_posix()
        if status not in {'A', 'M'} or relative.split('/')[0] in PROTECTED:
            raise ValueError(f'Unsupported product overlay: {status} {relative}')
        changes[relative] = (ROOT / path).read_bytes()
    if not changes:
        raise ValueError('Empty candidate overlay')
    return changes

def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--base', type=Path, required=True)
    parser.add_argument('--out', type=Path, required=True)
    args = parser.parse_args()
    if digest(args.base.read_bytes()) != BASE_SHA:
        raise ValueError('Original V11.2 archive SHA256 mismatch')
    args.out.mkdir(exist_ok=True, parents=True)
    original = read_zip(args.base, 'HARDYS_PrintSimulator_v11_2/')
    product = {**original, **source_changes()}
    source_commit = subprocess.check_output(['git', '-C', str(ROOT), 'rev-parse', 'HEAD'], text=True).strip()
    manifest = json.loads(product['RELEASE_MANIFEST.json'])
    manifest.update(revision=VERSION, date='2026-11-30', origin_zip_sha256=BASE_SHA,
                    source_commit=source_commit, origin='V11.2 with R4 follow-up fixes')
    manifest['files'] = [{'path': name, 'bytes': len(data), 'sha256': digest(data)}
                         for name, data in sorted(product.items()) if name != 'RELEASE_MANIFEST.json']
    product['RELEASE_MANIFEST.json'] = (json.dumps(manifest, ensure_ascii=False, indent=2) + '\n').encode()
    updates = {name: data for name, data in product.items() if original.get(name) != data}
    full = args.out / (STEM + '_Full_Install.zip')
    patch = args.out / (STEM + '_Update.zip')
    write_zip(full, product, PREFIX)
    write_zip(patch, updates, 'UPDATE_FILES/')
    del product
    user = {'state/calibration.json': b'user calibration', 'uploads/user.pdf': b'user upload',
            'exports/user.png': b'user export', 'renders/user.png': b'user render'}
    patched = {**original, **user, **read_zip(patch, 'UPDATE_FILES/')}
    installed = read_zip(full, PREFIX)
    if patched != {**installed, **user} or any(patched[name] != data for name, data in user.items()):
        raise ValueError('Applied V11.2 update differs from the full install or changed user data')
    protected_color = [n for n in original if n.startswith('icc/') or n in
                       {'prediction.py', 'default_calibration.json'}]
    if not all(installed[n] == original[n] for n in protected_color):
        raise ValueError('Original prediction.py, ICC or calibration changed')
    receipts = [{'name': path.name, 'bytes': path.stat().st_size, 'sha256': digest(path.read_bytes())}
                for path in (full, patch)]
    result = {'source_commit': source_commit, 'base_sha256': BASE_SHA, 'all_product_hashes_match': True,
              'product_files': len(installed), 'patch_files': len(updates), 'patch_paths': sorted(updates),
              'user_calibration_upload_export_preserved': True, 'prediction_profiles_defaults_unchanged': True,
              'artifacts': receipts}
    (args.out / 'BUILD_VERIFICATION.json').write_text(json.dumps(result, indent=2) + '\n', encoding='utf8')
    (args.out / 'SHA256SUMS').write_text(''.join(row['sha256'] + '  ' + row['name'] + '\n' for row in receipts), encoding='utf8')
    print(json.dumps(result))

if __name__ == '__main__':
    main()
