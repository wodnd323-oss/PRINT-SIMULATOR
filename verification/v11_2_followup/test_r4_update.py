"""Verify the same update can be applied over the previously verified R2 or R3 candidate."""
import argparse
import hashlib
import json
import zipfile
from pathlib import Path

BASE_HASHES = {
    'R2': '1bbf15f47354c48e45f15df490b2335c525e5c6970b6036468c7f0d3d570056b',
    'R3': '16fa339434d7d22e6ccb859e28b56b79d5be2e95ca07ef06aaa2773069992146',
}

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
    parser.add_argument('--revision', choices=sorted(BASE_HASHES), required=True)
    for arg in ('base', 'patch', 'full', 'out'):
        parser.add_argument('--' + arg, type=Path, required=True)
    args = parser.parse_args()
    with args.base.open('rb') as stream:
        assert hashlib.file_digest(stream, 'sha256').hexdigest() == BASE_HASHES[args.revision], 'Incorrect baseline'
    previous = files(args.base, f'HARDYS_PrintSimulator_v11_2_Followup_{args.revision}/')
    patch = files(args.patch, 'UPDATE_FILES/')
    full = files(args.full, 'HARDYS_PrintSimulator_v11_2_Followup_R4/')
    protected = {'uploads', 'exports', 'renders', 'state', 'runtime'}
    assert all(name.split('/')[0] not in protected for name in patch)
    assert {**previous, **patch} == full, 'Updated product does not match the complete R4 product'
    report = {'baseline': args.revision, 'baseline_sha256': BASE_HASHES[args.revision], 'updated_files_match_full_r4': True, 'product_files': len(full)}
    args.out.parent.mkdir(parents=True, exist_ok=True)
    args.out.write_text(json.dumps(report, indent=2), encoding='utf8')
    print(json.dumps(report))

if __name__ == '__main__':
    main()
