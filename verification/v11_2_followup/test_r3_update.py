"""Verify the same update can be applied over the previously shipped R2 candidate."""
import argparse
import hashlib
import json
import zipfile
from pathlib import Path

R2_HASH = '1bbf15f47354c48e45f15df490b2335c525e5c6970b6036468c7f0d3d570056b'

def files(path, prefix):
    with zipfile.ZipFile(path) as package:
        result = {}
        for entry in package.infolist():
            if entry.is_dir():
                continue
            assert entry.filename.startswith(prefix), entry.filename
            relative = entry.filename[len(prefix):]
            assert relative and relative not in result, entry.filename
            with package.open(entry) as stream:
                result[relative] = hashlib.file_digest(stream, 'sha256').hexdigest()
        return result

def main():
    parser = argparse.ArgumentParser(description=__doc__)
    for arg in ('r2', 'patch', 'full', 'out'):
        parser.add_argument('--' + arg, type=Path, required=True)
    args = parser.parse_args()
    with args.r2.open('rb') as stream:
        assert hashlib.file_digest(stream, 'sha256').hexdigest() == R2_HASH, 'Incorrect R2 baseline'
    r2 = files(args.r2, 'HARDYS_PrintSimulator_v11_2_Followup_R2/')
    patch = files(args.patch, 'UPDATE_FILES/')
    full = files(args.full, 'HARDYS_PrintSimulator_v11_2_Followup_R3/')
    protected = {'uploads', 'exports', 'renders', 'state', 'runtime'}
    assert all(name.split('/')[0] not in protected for name in patch)
    assert {**r2, **patch} == full, 'R2 + update does not match the complete R3 product'
    report = {'r2_sha256': R2_HASH, 'r2_plus_patch_equals_full_r3': True, 'product_files': len(full)}
    args.out.parent.mkdir(parents=True, exist_ok=True)
    args.out.write_text(json.dumps(report, indent=2), encoding='utf8')
    print(json.dumps(report))

if __name__ == '__main__':
    main()
