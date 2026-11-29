"""Run with the extracted candidate's bundled Python and app directory."""
import concurrent.futures
import contextlib
import copy
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
import urllib.request
from unittest.mock import patch

APP = Path(sys.argv.pop(1)).resolve()
sys.path.insert(0, str(APP))
import launch
import server
from PIL import Image


class BackendReview(unittest.TestCase):
    def test_manual_anchors_validate_both_roles_and_decode_each_image_once(self):
        with tempfile.TemporaryDirectory() as temp, patch.object(server, 'BASE', Path(temp)):
            base = Path(temp)
            assets = base / 'assets'
            assets.mkdir()
            source, photo = 'assets/source.png', 'assets/photo.png'
            for asset, rgb in [(source, (3, 12, 41)), (photo, (8, 2, 33))]:
                image = Image.new('RGB', (8, 8), rgb)
                image.save(base / asset)
            (base / 'catalog.json').write_text(json.dumps({'cases':[{'pages':[{'source':source}]}], 'photo':photo}))
            point = {'reference_asset':source, 'photo_asset':photo, 'sample_method':'median7x7_srgb_v1',
                     'source_rgb':[3, 12, 41], 'target_rgb':[8, 2, 33], 'source_xy':[0, 0], 'target_xy':[7, 7]}
            doc = {'anchors':[copy.deepcopy(point) for _ in range(128)]}
            with patch.object(server, 'read_srgb', wraps=server.read_srgb) as read:
                server.validate_sample_provenance(doc)
                self.assertEqual(read.call_count, 2)
            for update in ({'reference_asset':photo, 'source_rgb':point['target_rgb']},
                           {'photo_asset':source, 'target_rgb':point['source_rgb']},
                           {'source_xy':[8, 7]}, {'target_rgb':[0, 0, 0]}):
                with self.subTest(update=update), self.assertRaises(ValueError):
                    server.validate_sample_provenance({'anchors':[{**point, **update}]})

    def test_model_rejects_ambiguous_enabled_value(self):
        doc = copy.deepcopy(server.model_doc())
        doc['anchors'][0]['enabled'] = 'false'
        with self.assertRaises(ValueError):
            server.validate_model(doc)

    def test_failed_job_finishes_even_when_diagnostic_log_cannot_be_written(self):
        def fail():
            raise ValueError('expected job error')
        with tempfile.TemporaryDirectory() as temp, patch.object(server, 'BASE', Path(temp)):
            server.job_run('review-test-job', fail)
            self.assertEqual(server.JOBS.pop('review-test-job'), {'status':'error', 'error':'expected job error'})

    def test_invalid_active_record_and_url_do_not_block_launch(self):
        with tempfile.TemporaryDirectory() as temp, patch.object(launch, 'STATE', Path(temp)):
            path = Path(temp)
            (path / 'active_instance.json').write_text('[]', encoding='utf8')
            (path / 'current_url.txt').write_bytes(bytes([255]))
            self.assertEqual(list(launch.urls()), ['http://127.0.0.1:8766'])

    @unittest.skipUnless(os.name == 'nt', 'Windows portable launcher')
    def test_simultaneous_launches_share_one_healthy_worker(self):
        def start():
            process = subprocess.run([sys.executable, '-I', '-X', 'utf8', str(APP / 'launch.py'), '--no-open'],
                                     cwd=APP, capture_output=True, timeout=120)
            output = (process.stdout + process.stderr).decode('utf8', errors='replace')
            self.assertEqual(process.returncode, 0, output)
            return next(line.split()[1] for line in output.splitlines() if line.startswith('HARDYS_READY '))
        urls = set()
        try:
            # This test runs against the CI-owned extracted candidate only.
            self.assertIsNone(launch.active(), 'expected isolated extraction without a running instance')
            with concurrent.futures.ThreadPoolExecutor(max_workers=2) as pool:
                results = [pool.submit(start) for _ in range(2)]
                for result in concurrent.futures.as_completed(results):
                    urls.add(result.result())
            self.assertEqual(len(urls), 1)
            self.assertIsNotNone(launch.probe(next(iter(urls))))
        finally:
            for url in urls:
                with contextlib.closing(urllib.request.urlopen(url + '/api/session', timeout=5)) as response:
                    token = json.load(response)['token']
                request = urllib.request.Request(url + '/api/shutdown', data=b'{}', headers={'X-Hardys-Token':token})
                with contextlib.closing(urllib.request.urlopen(request, timeout=5)) as response:
                    self.assertEqual(response.status, 200)


if __name__ == '__main__':
    unittest.main(verbosity=2)
