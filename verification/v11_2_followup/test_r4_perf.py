"""Exercise the production local benchmark, isolated output, and single-flight job."""
import argparse
from concurrent.futures import ThreadPoolExecutor
import hashlib
import json
from pathlib import Path
import sys
import tempfile
import threading
from unittest.mock import patch


def checksum(path):
    if not path.is_file():
        return None
    with path.open('rb') as stream:
        return hashlib.file_digest(stream, 'sha256').hexdigest()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--app', type=Path, required=True)
    parser.add_argument('--out', type=Path, required=True)
    args = parser.parse_args()
    app = args.app.resolve()
    assert Path(sys.executable).resolve() == (app/'runtime/python/python.exe').resolve()
    sys.path.insert(0, str(app))
    import performance_check
    from startup_state import REVISION

    # A nondefault, even malformed, calibration must not be opened by the worker.
    # Do not modify anything in the app under test just to prepare this assertion.
    model = app/'state/calibration.json'
    original = checksum(model)
    watched = ['renders', 'uploads', 'exports', 'state/history']
    def snapshot():
        return {n:sorted(p.relative_to(app).as_posix() for p in (app/n).rglob('*')) for n in watched}
    before = snapshot()
    with tempfile.TemporaryDirectory() as name, ThreadPoolExecutor(max_workers=1) as pool:
        root = Path(name).resolve()
        reports = root/'state/performance'
        submitted = []
        release = threading.Event()
        def submit(callback):
            def queued():
                if not release.wait(15):
                    raise AssertionError('queue did not release')
                return callback()
            submitted.append(pool.submit(queued))
            return {'job':'test-perf'}

        with patch.object(performance_check, 'REPORTS', reports):
            assert performance_check.latest_report() is None and not reports.exists()
            try:
                assert performance_check.start_check(submit) == performance_check.start_check(submit)
                assert len(submitted) == 1
            finally:
                release.set()
            report = submitted[0].result(timeout=930)['report']
            assert performance_check.latest_report() == report
            persisted = list(reports.iterdir())
            assert persisted == [root / report['report_file']], persisted
            assert json.loads(persisted[0].read_text('utf8')) == report
            assert report['peak_working_set_mib'] > 0 and report['revision'] == REVISION
            assert report['input']['case']=='case7' and report['input']['anchors']==13
            fields = {'case7_pdf_import', 'cold_preview', 'warm_preview', 'strength_change', 'png_copy', 'gradient_inverse'}
            assert set(report['measurements']) == fields
            assert all(row['elapsed_seconds'] > 0 and row['cpu_seconds'] >= 0 for row in report['measurements'].values())
            cold = report['measurements']['cold_preview']['components_seconds']
            assert cold['photo_model'] > 0 and cold['encode_and_write_png'] > 0
            warm = report['measurements']['warm_preview']['components_seconds']
            assert 'photo_model' not in warm and 'encode_and_write_png' not in warm
            assert report['validation']['revisit_identical'] and report['validation']['gradient_max_ink_percent'] <= 300
            encoded = json.dumps(report)
            assert str(app).replace('\\', '/') not in encoded.replace('\\\\', '/')
    assert original == checksum(model) and before == snapshot()
    args.out.parent.mkdir(parents=True, exist_ok=True)
    args.out.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding='utf8')
    print(json.dumps({'benchmark_completed':True,'isolated':True,'single_flight':True,'reopen_identical':True,
                      'peak_working_set_mib':report['peak_working_set_mib'],
                      'elapsed':{k:v['elapsed_seconds'] for k,v in report['measurements'].items()}}))


if __name__ == '__main__':
    main()
