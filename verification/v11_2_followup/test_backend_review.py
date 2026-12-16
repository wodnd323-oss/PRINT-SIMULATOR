"""Run with the extracted candidate's bundled Python and app directory."""
import concurrent.futures
from http.client import HTTPConnection
import copy
import json
import hashlib
import io
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from urllib.parse import urlsplit
from unittest.mock import patch

APP = Path(sys.argv.pop(1)).resolve()
sys.path.insert(0, str(APP))
import launch
import server
from PIL import Image


class BackendReview(unittest.TestCase):
    def test_browser_disconnect_does_not_attempt_a_second_response(self):
        for route, operation in (('/health','do_GET'),('/no-such-route','do_POST')):
            with self.subTest(route=route):
                handler=object.__new__(server.Handler)
                handler.path=route
                handler.headers={'X-Hardys-Token':server.TOKEN,'Content-Length':'0'}
                handler.rfile=io.BytesIO()
                with patch.object(handler,'valid_host',return_value=True), patch.object(
                    handler,'send_json',side_effect=ConnectionAbortedError(10053,'browser disconnected')
                ) as response:
                    getattr(handler,operation)()
                    response.assert_called_once()

    def test_manual_anchors_validate_both_roles_and_decode_each_image_once(self):
        with tempfile.TemporaryDirectory() as temp, patch.object(server, 'BASE', Path(temp).resolve()):
            base = Path(temp).resolve()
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

    def test_streamed_upload_has_exact_digest_and_cleans_partial_transfers(self):
        data = b'%PDF-' + bytes(2 * 1024 * 1024)
        class Reader(io.BytesIO):
            def read(self, size=-1):
                if not 0 < size <= 1024 * 1024:
                    raise AssertionError('unbounded upload read')
                return super().read(size)
        with tempfile.TemporaryDirectory() as temp, patch.object(server, 'BASE', Path(temp).resolve()):
            uploads = Path(temp).resolve() / 'uploads'
            uploads.mkdir()
            path, digest = server.store_upload(Reader(data), len(data), '.pdf', require_pdf=True)
            self.assertEqual(digest, hashlib.sha256(data).hexdigest())
            self.assertEqual(path.read_bytes(), data)
            with self.assertRaises(ValueError):
                server.store_upload(Reader(data), len(data) + 1, '.pdf')
            self.assertEqual(list(uploads.iterdir()), [path])

    def test_completed_preview_reuses_outputs_and_recovers_incomplete_export(self):
        with tempfile.TemporaryDirectory() as temp, patch.object(server, 'BASE', Path(temp).resolve()):
            base = Path(temp).resolve()
            for folder in ('assets', 'exports'):
                (base / folder).mkdir()
            asset = 'assets/source.png'
            Image.new('RGB', (8, 8), (15, 32, 60)).save(base / asset)
            (base / 'catalog.json').write_text(json.dumps({'cases':[{'pages':[{'source':asset}]}]}))
            with patch.object(server, 'read_srgb', wraps=server.read_srgb) as read:
                result = server.preview({'asset':asset})
                self.assertEqual(read.call_count, 1)
                self.assertEqual(server.preview({'asset':asset}), result)
                self.assertEqual(read.call_count, 1)
                (base / result['matched']).unlink()
                self.assertEqual(server.preview({'asset':asset}), result)
                self.assertEqual(read.call_count, 2)
                self.assertTrue((base / result['matched']).is_file())

    def test_completed_jobs_respect_retention_without_evicting_queued_work(self):
        with patch.object(server, 'JOBS', {'slow':{'status':'queued'}}), patch.object(server, 'MAX_COMPLETED_JOBS', 2):
            for key in ('a', 'b', 'c'):
                server.finish_job(key, {'status':'done','result':key})
            self.assertEqual(set(server.JOBS), {'slow', 'b', 'c'})

    def test_pdf_reimport_repairs_partial_files_and_damaged_manifest(self):
        from pypdf import PdfWriter
        with tempfile.TemporaryDirectory() as temp, patch.object(server, 'BASE', Path(temp).resolve()):
            root = Path(temp).resolve()
            for sub in ('uploads', 'renders'):
                (root / sub).mkdir()
            buffer = io.BytesIO()
            writer = PdfWriter()
            writer.add_blank_page(width=120, height=120)
            writer.write(buffer)
            data = buffer.getvalue()
            def render(pdf, directory, dpi):
                info = {'profile':'FOGRA39', 'source_profile_assumed':True, 'source_profile_description':'sRGB',
                        'source_profile_note':'', 'input_unchanged':True, 'pipeline':server.PIPELINE,
                        'render_revision':server.REVISION, 'pages':1}
                for mode in ('relative','paper','TAC300','source'):
                    Image.new('RGB', (2, 2)).save(directory / ('page_01_' + mode + '.png'))
                (directory / 'preview_info.json').write_text(json.dumps(info))
            with patch('proof_pdf.render', side_effect=render) as renderer:
                record = server.import_pdf(data, 'original.pdf')
                self.assertEqual(server.import_pdf(data, 'original.pdf'), record)
                self.assertEqual(renderer.call_count, 1)
                source = root / record['pages'][0]['source']
                source.unlink()
                self.assertEqual(server.import_pdf(data, 'original.pdf'), record)
                self.assertEqual(renderer.call_count, 2)
                (source.parent / 'preview_info.json').write_text('{')
                self.assertEqual(server.import_pdf(data, 'original.pdf'), record)
                self.assertEqual(renderer.call_count, 3)

    def test_model_rejects_ambiguous_enabled_value(self):
        doc = copy.deepcopy(server.model_doc())
        doc['anchors'][0]['enabled'] = 'false'
        with self.assertRaises(ValueError):
            server.validate_model(doc)

    def test_failed_job_finishes_even_when_diagnostic_log_cannot_be_written(self):
        def fail():
            raise ValueError('expected job error')
        with tempfile.TemporaryDirectory() as temp, patch.object(server, 'BASE', Path(temp).resolve()):
            server.job_run('review-test-job', fail)
            self.assertEqual(server.JOBS.pop('review-test-job'), {'status':'error', 'error':'expected job error'})

    def test_invalid_active_record_and_url_do_not_block_launch(self):
        with tempfile.TemporaryDirectory() as temp, patch.object(launch, 'STATE', Path(temp).resolve()):
            path = Path(temp).resolve()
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
                address = urlsplit(url)
                connection = HTTPConnection(address.hostname, address.port, timeout=5)
                try:
                    connection.request('GET', '/api/session')
                    token = json.loads(connection.getresponse().read())['token']
                    connection.request('POST', '/api/shutdown', body=b'{}', headers={'X-Hardys-Token':token})
                    response = connection.getresponse()
                    response.read()
                    self.assertEqual(response.status, 200)
                finally:
                    connection.close()


if __name__ == '__main__':
    unittest.main(verbosity=2)
