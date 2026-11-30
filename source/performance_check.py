"""On-demand local performance measurements for the bundled Windows application."""
import datetime
import json
import os
from pathlib import Path
import secrets
import subprocess
import sys
import tempfile
import threading
import time

APP = Path(__file__).resolve().parent
REPORTS = APP / 'state' / 'performance'
_lock = threading.Lock()
_active_job = None


def latest_report():
    for path in sorted(REPORTS.glob('HARDYS_Performance_*.json'), reverse=True):
        try:
            return json.loads(path.read_text('utf8'))
        except (OSError, ValueError):
            continue
    return None


def start_check(submit):
    """Repeated clicks, reopened tabs and concurrent clients share an ongoing run."""
    global _active_job

    def run():
        global _active_job
        try:
            return {'report': measure_and_save()}
        finally:
            with _lock:
                _active_job = None

    with _lock:
        if _active_job is None:
            _active_job = submit(run)
        return _active_job


def measure_and_save():
    from startup_state import atomic_json
    REPORTS.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix='run_', dir=REPORTS) as name:
        work = Path(name).resolve()
        output = work / 'measurements.json'
        # Use the same bundled interpreter, environment and storage volume as the app.
        command = [sys.executable, '-I', '-B', '-X', 'utf8', str(APP/'performance_check.py'), str(work)]
        completed = subprocess.run(command, cwd=work, stdout=subprocess.DEVNULL,
                                   stderr=subprocess.PIPE, encoding='utf8', errors='replace',
                                   timeout=900, creationflags=getattr(subprocess, 'CREATE_NO_WINDOW', 0))
        if completed.returncode:
            detail = completed.stderr.strip().splitlines()
            raise RuntimeError('성능 점검 실패: ' + (detail[-1] if detail else str(completed.returncode)))
        report = json.loads(output.read_text('utf8'))
    stamp = datetime.datetime.now(datetime.timezone.utc).strftime('%Y%m%dT%H%M%S_%fZ')
    filename = f'HARDYS_Performance_{stamp}_{secrets.token_hex(3)}.json'
    report['report_file'] = 'state/performance/' + filename
    atomic_json(REPORTS / filename, report)
    return report


def peak_working_set_mib():
    import ctypes
    from ctypes import wintypes

    class Counters(ctypes.Structure):
        _fields_ = [('cb', wintypes.DWORD), ('faults', wintypes.DWORD)] + [
            (key, ctypes.c_size_t) for key in ('peak', 'working', 'peak_paged', 'paged',
                                               'peak_nonpaged', 'nonpaged', 'pagefile', 'peak_pagefile')]
    kernel = ctypes.WinDLL('kernel32', use_last_error=True)
    psapi = ctypes.WinDLL('psapi', use_last_error=True)
    kernel.GetCurrentProcess.restype = wintypes.HANDLE
    psapi.GetProcessMemoryInfo.argtypes = [wintypes.HANDLE, ctypes.POINTER(Counters), wintypes.DWORD]
    result = Counters()
    result.cb = ctypes.sizeof(result)
    if not psapi.GetProcessMemoryInfo(kernel.GetCurrentProcess(), ctypes.byref(result), result.cb):
        raise ctypes.WinError(ctypes.get_last_error())
    return round(result.peak / (1024 * 1024), 2)


def measure(work):
    import functools
    import importlib.util
    import platform
    import shutil
    from contextlib import ExitStack
    from unittest.mock import patch

    # Import the application against an empty private state tree. In particular
    # server.initialize_model() must never read or migrate the user's calibration.
    sys.path.insert(0, str(APP))
    import numpy as np
    from PIL import Image
    import inverse_gradient
    import reference_support
    from startup_state import REVISION

    shutil.copyfile(APP/'server.py', work/'server.py')
    shutil.copyfile(APP/'default_calibration.json', work/'default_calibration.json')
    (work/'catalog.json').write_text(json.dumps({'cases': []}), encoding='utf8')
    spec = importlib.util.spec_from_file_location('hardys_measurement_server', work/'server.py')
    server = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(server)
    inverse_gradient.BASE = work
    # New modules use the same app-local color profiles and Windows runtime.
    # Only mutable project state, input copies and exports belong to work.
    measurements = {}
    components = {}

    def timed(name, operation):
        components.clear()
        cpu = time.process_time()
        begin = time.perf_counter()
        result = operation()
        measurements[name] = {'elapsed_seconds': round(time.perf_counter()-begin, 6),
                              'cpu_seconds': round(time.process_time()-cpu, 6),
                              'components_seconds': {k: round(v, 6) for k, v in components.items()}}
        return result

    def observe(stack, owner, method, label):
        original = getattr(owner, method)
        @functools.wraps(original)
        def observed(*args, **kwargs):
            begin = time.perf_counter()
            try:
                return original(*args, **kwargs)
            finally:
                components[label] = components.get(label, 0.0) + time.perf_counter()-begin
        stack.enter_context(patch.object(owner, method, observed))

    pdf = APP/'reference_archive'/'delivered_case7.pdf'
    record = timed('case7_pdf_import', lambda: server.import_pdf(pdf.read_bytes(), pdf.name))
    asset = record['pages'][0]['source']
    def preview(strength):
        return server.preview({'asset': asset, 'strength': strength})

    with ExitStack() as stack:
        observe(stack, server, 'read_srgb', 'decode_and_profile')
        observe(stack, server.PhotoModel, 'apply', 'photo_model')
        observe(stack, server.PhotoModel, 'support_overlay', 'support_overlay')
        observe(stack, reference_support, 'reference_support', 'support_statistics')
        observe(stack, server, 'publish_png', 'encode_and_write_png')
        observe(stack, server, 'reuse_range_png', 'reuse_range_png')
        observe(stack, server, 'file_digest', 'file_hash')
        cold = timed('cold_preview', lambda: preview(1.0))
        cached = timed('warm_preview', lambda: preview(1.0))
        if cold != cached:
            raise RuntimeError('첫 미리보기와 재열기 결과가 다릅니다.')
        changed = timed('strength_change', lambda: preview(.65))
    exported = work/'saved-preview.png'
    timed('png_copy', lambda: shutil.copyfile(work/changed['matched'], exported))

    ramp = np.rint(np.linspace([32, 80, 138], [186, 148, 64], 256)).astype('uint8')
    gradient_path = work / 'gradient.png'
    Image.fromarray(np.tile(ramp[None], (48, 1, 1))).save(gradient_path)
    document = server.model_doc()
    options = {'model_mode':'photo', 'strength':.75, 'tac':300}
    with ExitStack() as stack:
        observe(stack, inverse_gradient, 'save_srgb', 'encode_and_write_png')
        gradient = timed('gradient_inverse', lambda: inverse_gradient.inverse_gradient(gradient_path, options, document))
    peak = peak_working_set_mib()
    with Image.open(work/asset) as source:
        source_size = list(source.size)
    return {'schema_version': 1, 'revision': REVISION,
            'completed_at': datetime.datetime.now(datetime.timezone.utc).isoformat(),
            'machine': {'system':platform.system(), 'architecture':platform.machine(), 'logical_cpus':os.cpu_count()},
            'input': {'case':'case7', 'page':1, 'page_count':record['page_count'], 'pixels':source_size,
                      'calibration':'shipped default', 'anchors':len(document['anchors']),
                      'preview_strengths':[1,1,.65], 'gradient_size':[256,48], 'gradient_options':options,
                      'saved_preview_bytes':exported.stat().st_size},
            'measurements':measurements, 'peak_working_set_mib':peak,
            'scope': {'cold':'empty application result cache; Windows file caches are not flushed',
                      'memory_cpu':'measurement process including Python; excludes the resident server, browser and Ghostscript child',
                      'components':'observed operations within the corresponding wall time; PNG encoding includes writing; may overlap',
                      'isolation':'private temporary project on the reporting drive; application thread settings'},
            'validation': {'revisit_identical':True, 'gradient_max_ink_percent':gradient['two_stop']['saved_png_max_ink_percent']}}


if __name__ == '__main__':
    directory = Path(sys.argv[1]).resolve()
    (directory/'measurements.json').write_text(json.dumps(measure(directory), ensure_ascii=False, allow_nan=False), encoding='utf8')
