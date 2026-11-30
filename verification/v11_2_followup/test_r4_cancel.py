"""Measure a real superseded inverse on original R3 and candidate bundles.

Each worker uses its own embedded interpreter and temporary data directory.
Timing is a receipt, not an acceptance threshold.
"""
import argparse
from contextlib import contextmanager
import hashlib
import http.client
import json
import os
import shutil
from pathlib import Path
import subprocess
import sys
import tempfile
import threading
import time
from unittest.mock import patch


def digest(value):
    return hashlib.sha256(json.dumps(value, sort_keys=True, separators=(',', ':')).encode()).hexdigest()


def worker(app, candidate, root):
    sys.path.insert(0, str(app))
    import numpy as np
    from PIL import Image
    import inverse_color
    import inverse_gradient
    import server

    if os.name == 'nt':
        import ctypes
        from ctypes import wintypes
        kernel = ctypes.WinDLL('kernel32', use_last_error=True)
        process = kernel.GetCurrentProcess()
        mask, system_mask = ctypes.c_size_t(), ctypes.c_size_t()
        if not kernel.GetProcessAffinityMask(wintypes.HANDLE(process), ctypes.byref(mask), ctypes.byref(system_mask)):
            raise ctypes.WinError(ctypes.get_last_error())
        one_cpu = mask.value & -mask.value
        if not kernel.SetProcessAffinityMask(wintypes.HANDLE(process), ctypes.c_size_t(one_cpu)):
            raise ctypes.WinError(ctypes.get_last_error())

    for directory in ('assets', 'exports', 'state', 'renders'):
        (root / directory).mkdir(parents=True, exist_ok=True)
    server.BASE = inverse_gradient.BASE = root
    server.MODEL_PATH = app / 'default_calibration.json'
    doc = server.model_doc()
    pos = np.arange(129) / 128
    stops = np.asarray([[40, 80, 120], [240, 174, 18], [90, 42, 113]])
    row = np.stack([np.interp(pos, [0, .5, 1], channel) for channel in stops.T], axis=-1)
    filename = root / 'assets' / 'probe.png'
    Image.fromarray(np.tile(np.rint(row).astype('uint8')[None, :, :], (8, 1, 1))).save(filename)
    os.utime(filename, ns=(1700000000000000000, 1700000000000000000))
    gradient = {'asset':'assets/probe.png', 'strength':1, 'tac':212.55, 'model_mode':'photo'}
    last = {'rgb':[210, 220, 230], 'strength':1, 'tac':212.55, 'model_mode':'photo'}
    server_instance = server.http.server.ThreadingHTTPServer(('127.0.0.1', 0), server.Handler)
    http_thread = threading.Thread(target=server_instance.serve_forever, daemon=True)
    http_thread.start()

    def request(route, payload=None):
        connection = http.client.HTTPConnection('127.0.0.1', server_instance.server_port, timeout=30)
        try:
            method = 'GET' if payload is None else 'POST'
            headers = {'X-Hardys-Token':server.TOKEN, 'Content-Type':'application/json'}
            connection.request(method, route, None if payload is None else json.dumps(payload), headers)
            response = connection.getresponse()
            content = json.loads(response.read())
            assert response.status == 200, (method, route, response.status, content)
            return content
        finally:
            connection.close()

    def submit(route, payload):
        return request(route, dict(payload, _cancellable=True) if candidate else payload)

    def status(ticket):
        state = request('/api/job?id=' + ticket['job'])
        assert 'cancel_key' not in state
        return state

    def wait(ticket, expected):
        deadline = time.monotonic() + 240
        while time.monotonic() < deadline:
            record = status(ticket)
            if record['status'] in ('done', 'cancelled', 'error'):
                assert record['status'] == expected, (record, expected)
                return record
            time.sleep(.01)
        raise TimeoutError((ticket['job'], expected))

    @contextmanager
    def gate_after_first_batch():
        entered, release = threading.Event(), threading.Event()
        original = inverse_color._search
        counts = []
        def tracked(points, forward, *args, **kwargs):
            if counts:
                return original(points, forward, *args, **kwargs)
            counts.append(0)
            def wrapped(*args, **kwargs):
                output = forward(*args, **kwargs)
                counts[0] += 1
                if counts[0] == 1:
                    entered.set()
                    assert release.wait(60), 'supersession handshake timed out'
                return output
            return original(points, wrapped, *args, **kwargs)
        with patch.object(inverse_color, '_search', tracked):
            try:
                yield entered, release, counts
            finally:
                release.set()

    def export_files():
        return {path.relative_to(root).as_posix():hashlib.sha256(path.read_bytes()).hexdigest()
                for path in sorted((root / 'exports').rglob('*')) if path.is_file()}

    try:
        # Warm the same ICC and numerical paths in both independent Windows processes.
        standalone = inverse_color.inverse_color(last, doc)
        with gate_after_first_batch() as (entered, release, counts):
            old = submit('/api/inverse-gradient', gradient)
            assert entered.wait(60) and status(old)['status'] == 'running'
            if candidate:
                assert not request('/api/cancel-inverse', dict(old, cancel_key='other-client'))['accepted']
                # The old job keeps the single worker occupied for deterministic queue coverage.
                queued = submit('/api/inverse', {'rgb':[1, 2, 3]})
                assert status(queued)['status'] == 'queued'
                assert request('/api/cancel-inverse', queued)['accepted']
                assert wait(queued, 'cancelled') == {'status':'cancelled'}
            # Start timing after the artificial rendezvous and queued-job checks. No
            # delay is injected between the newest user request and worker release.
            start = time.perf_counter()
            newest = submit('/api/inverse', last)
            if candidate:
                assert request('/api/cancel-inverse', old)['accepted']
            release.set()
            latest = wait(newest, 'done')['result']
            elapsed = time.perf_counter() - start
            stale = wait(old, 'cancelled' if candidate else 'done')
            first_search_batches = counts[0]
            assert latest == standalone
        if candidate:
            assert first_search_batches == 1 and stale == {'status':'cancelled'}
            assert not export_files() and not list(root.glob('.gradient_*'))
            assert not request('/api/cancel-inverse', newest)['accepted']
            assert not request('/api/cancel-inverse', old)['accepted']
        else:
            assert first_search_batches > 1 and export_files()
        # Complete a previously superseded gradient and check every returned file.
        grad_ticket = submit('/api/inverse-gradient', gradient)
        completed = wait(grad_ticket, 'done')['result']
        files = export_files()
        names = {completed['target_preview']}
        for variant in ('two_stop', 'three_stop'):
            record = completed[variant]
            if record:
                assert record['saved_png_max_ink_percent'] <= gradient['tac']
                names.update([record['input_preview'], record['predicted_preview']])
        assert set(files) == names, (set(files), names)
        # Some LittleCMS-created ICC profile headers contain the UTC creation time.
        # PNG bytes are protected locally and decoded RGB values are compared across runs.
        decoded = {}
        for name in sorted(names):
            with Image.open(root / name) as im:
                rgb = im.convert('RGB')
                decoded[name] = {'size':list(rgb.size), 'rgb_sha256':hashlib.sha256(rgb.tobytes()).hexdigest()}
        if candidate:
            original_save = inverse_gradient.save_srgb
            reached, release = threading.Event(), threading.Event()
            def gated_save(image, dest):
                original_save(image, dest)
                if not reached.is_set():
                    reached.set()
                    assert release.wait(60)
            with patch.object(inverse_gradient, 'save_srgb', gated_save):
                try:
                    late = submit('/api/inverse-gradient', gradient)
                    assert reached.wait(180) and status(late)['status'] == 'running'
                    assert request('/api/cancel-inverse', late)['accepted']
                    assert files == export_files()
                finally:
                    release.set()
                wait(late, 'cancelled')
            assert export_files() == files and not list(root.glob('.gradient_*'))
            # Simulate a prior LittleCMS session with a different ICC header timestamp.
            # Its unchanged RGB/profile must reuse the old directory; a changed profile
            # must instead receive a new path without replacing the previous files.
            published = (root / completed['target_preview']).parent
            old_copy = root / 'old-session'
            stage = root / 'next-session'
            shutil.copytree(published, old_copy)
            shutil.copytree(published, stage)
            target = old_copy / 'target.png'
            with Image.open(target) as im:
                pixels = im.copy()
                profile = bytearray(im.info['icc_profile'])
            profile[24:26] = (2001).to_bytes(2, 'big')
            pixels.save(target, icc_profile=bytes(profile))
            previous_bytes = target.read_bytes()
            assert inverse_gradient.publish_gradient(stage, old_copy, None) == old_copy
            assert target.read_bytes() == previous_bytes
            profile[48:52] = b'TEST'
            pixels.save(target, icc_profile=bytes(profile))
            previous_bytes = target.read_bytes()
            alternate = inverse_gradient.publish_gradient(stage, old_copy, None)
            assert alternate != old_copy and target.read_bytes() == previous_bytes
            shutil.copytree(published, stage)
            assert inverse_gradient.publish_gradient(stage, old_copy, None) == alternate
        else:
            assert stale['result'] == completed
    finally:
        server_instance.shutdown()
        http_thread.join(timeout=10)
        server_instance.server_close()
        server.POOL.shutdown(wait=True)
    return {'latest_ready_seconds':elapsed, 'stale_status':stale['status'],
            'first_stale_search_forward_batches':first_search_batches,
            'latest_equal_standalone':latest == standalone, 'latest_result_sha256':digest(latest),
            'gradient_result_sha256':digest(completed), 'gradient_decoded_pngs':decoded,
            'windows_processor_affinity':one_cpu if os.name == 'nt' else None,
            'queued_and_late_cancellation_checked':candidate,
            'cross_session_reuse_and_distinct_profile_preservation_checked':candidate}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--app', type=Path, required=True)
    parser.add_argument('--baseline', type=Path)
    parser.add_argument('--out', type=Path, required=True)
    parser.add_argument('--worker', choices=['r3','r4'])
    args = parser.parse_args()
    args.out.parent.mkdir(parents=True, exist_ok=True)
    if args.worker:
        with tempfile.TemporaryDirectory(prefix='hardys-cancel-check-') as temporary:
            result = worker(args.app.resolve(), args.worker == 'r4', Path(temporary).resolve())
    else:
        if not args.baseline:
            parser.error('--baseline is required for the paired benchmark')
        records = {}
        env = dict(os.environ, OPENBLAS_NUM_THREADS='1', MKL_NUM_THREADS='1', OMP_NUM_THREADS='1',
                   NUMEXPR_NUM_THREADS='1', PYTHONDONTWRITEBYTECODE='1')
        with tempfile.TemporaryDirectory(prefix='hardys-cancel-receipts-') as temp:
            for version, bundle in [('r3', args.baseline.resolve()), ('r4', args.app.resolve())]:
                receipt = Path(temp) / (version + '.json')
                python = bundle / 'runtime/python/python.exe'
                subprocess.run([str(python), str(Path(__file__).resolve()), '--worker', version,
                                '--app', str(bundle), '--out', str(receipt)], env=env, check=True)
                records[version] = json.loads(receipt.read_text('utf8'))
        for field in ('latest_result_sha256','gradient_result_sha256','gradient_decoded_pngs'):
            assert records['r3'][field] == records['r4'][field], (field, records)
        result = {'paired_windows_run':records, 'outputs_match':True,
                  'observed_latest_ready_seconds_saved':records['r3']['latest_ready_seconds'] -
                                                        records['r4']['latest_ready_seconds']}
    args.out.write_text(json.dumps(result, ensure_ascii=False, indent=2), encoding='utf8')
    print(json.dumps(result, ensure_ascii=True), flush=True)


if __name__ == '__main__':
    main()
