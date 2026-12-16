"""Check bundled page rendering against the exact previous product on one input."""
import argparse
from collections import deque
from contextlib import ExitStack
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import time
from unittest.mock import patch


def write_json(path, value):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(value, ensure_ascii=False, indent=2), encoding='utf8')


def fixture(path):
    from pypdf import PdfWriter
    from pypdf.generic import DecodedStreamObject, NameObject
    writer = PdfWriter()
    for n in range(1, 7):
        page = writer.add_blank_page(width=330+n, height=210+n)
        content = DecodedStreamObject()
        content.set_data((f'0.{n} 0.2 0.8 rg 0 0 400 300 re f '
                          f'1 1 0.{n} 1 k 20 15 130 90 re f '
                          f'0.{n} g 100 75 160 100 re f').encode('ascii'))
        page[NameObject('/Contents')] = writer._add_object(content)
    with path.open('wb') as stream:
        writer.write(stream)


def equal_pages(before, after, count):
    from PIL import Image
    for n in range(1, count+1):
        for mode in ('source', 'relative', 'paper', 'TAC300'):
            name = f'page_{n:02d}_{mode}.png'
            with Image.open(before/name) as a, Image.open(after/name) as b:
                assert (a.mode, a.size, a.tobytes()) == (b.mode, b.size, b.tobytes()), name
                # LittleCMS puts the profile creation date in the generated sRGB header.
                left, right = a.info['icc_profile'], b.info['icc_profile']
                assert left[:24]+left[36:] == right[:24]+right[36:], name
        name = f'page_{n:02d}_ink.json'
        assert json.loads((before/name).read_text()) == json.loads((after/name).read_text())
    left, right = (json.loads((directory/'preview_info.json').read_text(encoding='utf8'))
                   for directory in (before, after))
    for item in (left, right):
        del item['render_revision']
    assert left == right, {key for key in left if left.get(key) != right.get(key)}


def exercise(root, before, cleanup):
    import pdf_pages
    import proof_pdf
    from startup_state import atomic_json
    (root/'state').mkdir()
    (root/'renders').mkdir()
    pdf = root/'six_pages.pdf'
    fixture(pdf)
    sha = proof_pdf.digest(pdf)

    # The previous product's own bundled interpreter must load the previous renderer.
    old = root/'r3'
    previous_python = before/'runtime/python/python.exe'
    code = ("import sys,time,pathlib;sys.path.insert(0,sys.argv[1]);import proof_pdf;"
            "start=time.perf_counter();proof_pdf.render(sys.argv[2],sys.argv[3]);"
            "print(time.perf_counter()-start)")
    run = subprocess.run([str(previous_python), '-c', code, str(before), str(pdf), str(old)],
                         check=True, capture_output=True, text=True)
    baseline = float(run.stdout.strip().splitlines()[-1])
    jobs = deque()
    def manager():
        managed = pdf_pages.ProgressivePDF(lambda:root, jobs.append, lambda reader:{'pages':len(reader.pages)}, atomic_json)
        def close_live_jobs():
            for doc in managed.docs.values():
                if doc.plan is not None:
                    doc.close()
        cleanup.callback(close_live_jobs)
        return managed
    def tick():
        assert jobs
        jobs.popleft()()
    def finish():
        while jobs:
            tick()
    orphan = root/'state/hardys_pdf_stage_orphan'
    orphan.mkdir()
    (orphan/'.worker-lock').write_bytes(b'1')
    (orphan/'page_01_CMYK.tif').write_bytes(b'abandoned private raster')
    mgr = manager()
    started = time.perf_counter()
    record = mgr.open(pdf, sha, pdf.name)
    identifier = record['id']
    assert not orphan.exists()
    assert len(record['pages']) == 6 and all(not p for p in record['pages'])
    assert not record['progressive']['complete'] and len(mgr.records()) == 1
    def observe_commit(path, snapshot):
        if path.name == 'partial_record.json' and 'source' in snapshot['pages'][0]:
            assert 'source' not in mgr.status(identifier)['pages'][0]
        atomic_json(path, snapshot)
    with patch.object(mgr.docs[mgr.key(identifier)], 'save', observe_commit):
        tick()
    first_source = time.perf_counter()-started
    assert set(mgr.status(identifier)['pages'][0]) == {'source'}
    # With the last page requested, the next worker boundary must jump to it.
    mgr.prioritize(identifier, 6)
    alias = mgr.open(pdf, sha, 'same_document.pdf')
    assert alias['id'] == identifier and len(jobs) == 1
    tick()
    last_source = time.perf_counter()-started
    assert set(mgr.status(identifier)['pages'][5]) == {'source'}
    assert not any(mgr.status(identifier)['pages'][1:5])
    tick()
    last_proof = time.perf_counter()-started
    snap = mgr.status(identifier)
    assert snap['progressive']['ready_pages'] == 1 and set(snap['pages'][5]) == {'source','relative','paper','TAC300'}
    assert len(snap['pages'][0]) == 1 and not any(snap['pages'][1:5])
    finish()
    total = time.perf_counter()-started
    rec = mgr.status(identifier)
    assert rec['progressive'] == {'active_page':None,'error':None,'complete':True,'ready_pages':6}, rec
    out = (root/rec['pages'][0]['source']).parent
    equal_pages(old, out, 6)
    assert proof_pdf.digest(pdf) == sha and not list((root/'state').iterdir())
    assert not (out/'partial_record.json').exists() and (out/'record.json').is_file()
    assert manager().status(identifier) == rec
    assert manager().prioritize(identifier, 2) == rec

    with patch('proof_pdf.subprocess.run', side_effect=AssertionError('warm cache launched Ghostscript')):
        warm = manager().open(pdf, sha, 'cached.pdf')
        assert warm['progressive']['complete'] and not jobs

    # Bad part of a cached proof invalidates the whole proof group. The valid source remains usable.
    (out/'page_06_TAC300.png').write_bytes(b'truncated')
    resumed = manager()
    damaged = resumed.open(pdf, sha, pdf.name)
    assert set(damaged['pages'][5]) == {'source'} and not (out/'record.json').exists()
    assert (out/'page_06_paper.png').is_file() and damaged['progressive']['ready_pages'] == 5
    finish()
    assert resumed.status(identifier)['progressive']['complete']
    equal_pages(old, out, 6)

    # Simulate interrupted rendering. Old-revision receipts and unnamed on-disk leftovers
    # cannot make even a single page eligible; a subsequent run resumes committed stages.
    receipt_path = out/'page_checksums.json'
    receipt = json.loads(receipt_path.read_text(encoding='utf8'))
    receipt['identity']['render_revision'] = 'another-renderer'
    atomic_json(receipt_path, receipt)
    interrupted = manager()
    assert all(not p for p in interrupted.open(pdf, sha, pdf.name)['pages'])
    tick()
    saved = json.loads((out/'partial_record.json').read_text(encoding='utf8'))
    assert set(saved['pages'][0]) == {'source'} and not saved['progressive']['complete']
    jobs.clear()
    restarted = manager()
    again = restarted.open(pdf, sha, pdf.name)
    assert set(again['pages'][0]) == {'source'} and not any(again['pages'][1:])
    # A failed background separation reports an error and never authorizes stale proof files.
    with patch.object(proof_pdf.subprocess, 'run', side_effect=RuntimeError('render interrupted')):
        tick()
    failed = restarted.status(identifier)
    assert failed['progressive']['error'] == 'render interrupted' and set(failed['pages'][0]) == {'source'}
    assert not jobs and not (out/'record.json').exists()
    retry = restarted.open(pdf, sha, pdf.name)
    assert retry['progressive']['error'] is None
    finish()
    assert restarted.status(identifier)['progressive']['complete']
    equal_pages(old, out, 6)
    # Both supported import routes may render the same document. Keep one
    # catalogue choice while keeping every historical reference usable.
    import server
    with patch.object(server, 'BASE', root), patch.object(server, 'PDF_PAGES', restarted):
        legacy = server.render_pdf_upload(pdf, sha, 'legacy.pdf')
        progressive = restarted.status(identifier)
        assert legacy['id'] == progressive['id']
        assert legacy['pages'][0]['source'] != progressive['pages'][0]['source']
        catalogue = server.render_records(catalog=True)
        assert len(catalogue) == 1 and catalogue[0]['pages'] == progressive['pages']
        allowed = {p['source'] for case in server.render_records() for p in case['pages']}
        historical = {p['source'] for case in server.render_records(False) for p in case['pages'] if 'source' in p}
        original_sources = {legacy['pages'][0]['source'], progressive['pages'][0]['source']}
        assert original_sources <= allowed and original_sources <= historical
        photo = progressive['pages'][0]['source']
        atomic_json(root/'catalog.json', {'cases':[], 'photo':photo})
        rgb = server.sample_asset(photo, [12, 12])['rgb']
        samples = [dict(sample_method='median7x7_srgb_v1', reference_asset=src, photo_asset=photo,
                        source_xy=[12,12], target_xy=[12,12], source_rgb=rgb, target_rgb=rgb)
                   for src in original_sources]
        server.validate_sample_provenance({'anchors': samples})
    return dict(pages=6, requested_page=6, equal_decoded_pngs=24, equal_ink_reports=6,
                icc_equal_except_creation_date=True, exact_preview_metadata_except_revision=True,
                legacy_and_progressive_catalogue_and_anchor_sources_verified=True,
                orphaned_scratch_reclaimed=True, completed_status_recovered_from_disk=True, shared_upload_job=True, verified_warm_cache=True, damaged_group_recovered=True,
                interrupted_and_failed_work_recovered=True, stale_revision_ignored=True,
                sample='six 331–336 by 211–216 pt mixed-RGB/CMYK/gray pages at 120 dpi',
                r3_full_seconds=baseline, r4_first_source_seconds=first_source,
                r4_selected_source_seconds=last_source, r4_selected_proof_tac_seconds=last_proof,
                r4_full_seconds=total)


if __name__ == '__main__':
    parser = argparse.ArgumentParser()
    parser.add_argument('--app', required=True, type=Path)
    parser.add_argument('--before', required=True, type=Path)
    parser.add_argument('--out', required=True, type=Path)
    args = parser.parse_args()
    sys.path.insert(0, str(args.app.resolve()))
    with tempfile.TemporaryDirectory(prefix='hardys-pdf-check-') as directory, ExitStack() as cleanup:
        evidence = exercise(Path(directory).resolve(), args.before.resolve(), cleanup)
    write_json(args.out, evidence)
    print(json.dumps(evidence, ensure_ascii=True))
