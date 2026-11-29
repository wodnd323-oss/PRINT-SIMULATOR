"""Measure a preview with the shipped source page and photo in fresh Windows processes.

python benchmark_model_review.py APP RECEIPT.json [--compare BASELINE.json]
"""
import argparse
import ctypes
import hashlib
import json
import os
from pathlib import Path
import subprocess
import sys
import time
from ctypes import wintypes


def peak_working_set():
    size_t = ctypes.c_size_t
    class Counters(ctypes.Structure):
        _fields_ = [('cb', wintypes.DWORD), ('page_faults', wintypes.DWORD),
                    ('peak_working_set', size_t), ('working_set', size_t),
                    ('quota_peak_paged', size_t), ('quota_paged', size_t),
                    ('quota_peak_nonpaged', size_t), ('quota_nonpaged', size_t),
                    ('pagefile', size_t), ('peak_pagefile', size_t)]
    kernel = ctypes.WinDLL('kernel32', use_last_error=True)
    psapi = ctypes.WinDLL('psapi', use_last_error=True)
    kernel.GetCurrentProcess.restype = wintypes.HANDLE
    psapi.GetProcessMemoryInfo.argtypes = [wintypes.HANDLE, ctypes.POINTER(Counters), wintypes.DWORD]
    stats = Counters()
    stats.cb = ctypes.sizeof(stats)
    if not psapi.GetProcessMemoryInfo(kernel.GetCurrentProcess(), ctypes.byref(stats), stats.cb):
        raise ctypes.WinError(ctypes.get_last_error())
    return stats.peak_working_set


def run_case(app, source_type, count):
    sys.path.insert(0, str(app))
    import numpy as np
    from PIL import Image
    from color_model import PhotoModel
    from reference_support import reference_support

    doc = json.loads((app / 'default_calibration.json').read_text('utf-8'))
    assert len(doc['anchors']) == 13
    if count > len(doc['anchors']):
        generator = np.random.default_rng(65711)
        for _ in range(count - len(doc['anchors'])):
            src = generator.integers(0, 256, 3)
            dst = (src + generator.integers(-20, 21, 3)).clip(0, 255)
            doc['anchors'].append({'source_rgb': src.tolist(), 'target_rgb': dst.tolist()})
    filename = ('assets/reference_v11/page_01_source.png' if source_type == 'packaging'
                else 'assets/printed_case_reference.png')
    with Image.open(app / filename) as original:
        im = original.convert('RGB')
    im.thumbnail((1440, 1080))
    started = time.perf_counter()
    model = PhotoModel(doc)
    matched = model.apply(im)
    overlay = model.support_overlay(im)
    thumb = im.copy()
    thumb.thumbnail((650, 650))
    support = reference_support(model, thumb)
    seconds = time.perf_counter() - started
    peak = peak_working_set()
    return {'source': source_type, 'dimensions': im.size, 'anchors': count,
            'seconds': round(seconds, 4), 'peak_working_set_bytes': peak,
            'matched_sha256': hashlib.sha256(matched.tobytes()).hexdigest(),
            'overlay_sha256': hashlib.sha256(overlay.tobytes()).hexdigest(), 'support': support}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('app', type=Path)
    parser.add_argument('receipt', type=Path)
    parser.add_argument('--compare', type=Path)
    parser.add_argument('--case', nargs=2)
    args = parser.parse_args()
    app = args.app.resolve()
    if os.name != 'nt':
        raise RuntimeError('Windows working-set measurement requires Windows.')
    if args.case:
        print(json.dumps(run_case(app, args.case[0], int(args.case[1]))))
        return
    # Model one CPU thread in both installations on the same CI runner.
    env = dict(os.environ, OPENBLAS_NUM_THREADS='1', OMP_NUM_THREADS='1', MKL_NUM_THREADS='1',
               PYTHONIOENCODING='utf-8', PYTHONDONTWRITEBYTECODE='1')
    cases = {}
    for kind in ('packaging', 'photo'):
        for count in (13, 128):
            cmd = [str(app / 'runtime/python/python.exe'), str(Path(__file__).resolve()),
                   str(app), str(args.receipt), '--case', kind, str(count)]
            output = subprocess.run(cmd, env=env, capture_output=True, text=True,
                                    encoding='utf-8', errors='replace', timeout=600)
            if output.returncode:
                raise RuntimeError(output.stderr[-3000:] + output.stdout[-3000:])
            cases[f'{kind}_{count}'] = json.loads(output.stdout)
    report = {'scope': 'One CPU thread; fresh processes; model + apply + overlay + support. '
                       'Includes interpreter/import/input image in process peak. CI Windows, not user hardware.',
              'cases': cases}
    if args.compare:
        baseline = json.loads(args.compare.read_text('utf-8'))['cases']
        comparisons = {}
        for name, after in cases.items():
            before = baseline[name]
            assert all(before[key] == after[key] for key in (
                'source','dimensions','anchors','matched_sha256','overlay_sha256','support')), name
            comparisons[name] = {'pixel_and_support_equal': True, 'before_seconds':before['seconds'],
                                 'after_seconds':after['seconds'],
                                 'before_peak_mib':round(before['peak_working_set_bytes'] / 2**20, 1),
                                 'after_peak_mib':round(after['peak_working_set_bytes'] / 2**20, 1)}
        report['comparisons'] = comparisons
        print(json.dumps(comparisons), flush=True)
    args.receipt.parent.mkdir(parents=True, exist_ok=True)
    args.receipt.write_text(json.dumps(report, ensure_ascii=False, indent=2) + '\n', encoding='utf-8')


if __name__ == '__main__':
    main()
