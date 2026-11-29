"""Run with APP's Windows Python; compare committed preview files from strength changes."""
import argparse
import copy
import hashlib
import json
import os
from pathlib import Path
import shutil
import sys
import tempfile
import time
from unittest.mock import patch

parser = argparse.ArgumentParser(description=__doc__)
parser.add_argument('--app', type=Path, required=True)
parser.add_argument('--out', type=Path, required=True)
parser.add_argument('--compare', type=Path)
args = parser.parse_args()
app = args.app.resolve()
sys.path.insert(0, str(app))
os.environ.update(OPENBLAS_NUM_THREADS='1', MKL_NUM_THREADS='1', OMP_NUM_THREADS='1')
import server
from PIL import Image
from color_model import PhotoModel
import reference_support


def snapshot(root, result):
    saved = {'statistics': result['statistics'], 'export_name': result['export_name']}
    for role in ('matched', 'range'):
        with Image.open(root / result[role]) as im:
            profile = bytearray(im.info['icc_profile'])
            # LCMS creation date is the time at which the process constructed its sRGB profile.
            profile[24:36] = bytes(12)
            digest = hashlib.sha256()
            for y in range(0, im.height, 64):
                digest.update(im.crop((0, y, im.width, min(y + 64, im.height))).tobytes())
            saved[role] = [im.mode, list(im.size), digest.hexdigest(), hashlib.sha256(profile).hexdigest()]
    return saved


def prepare(root, asset, document):
    for directory in ('assets', 'exports', 'state'):
        (root / directory).mkdir()
    (root / 'catalog.json').write_text(json.dumps({'cases':[{'pages':[{'source':asset}]}]}))
    server.write_json(root / 'state/calibration.json', document)


def exercise_case(count):
    document = json.loads((app / 'default_calibration.json').read_text('utf8'))
    if count == 128:
        import numpy as np
        generator = np.random.default_rng(65711)
        for _ in range(128 - len(document['anchors'])):
            src = generator.integers(0, 256, 3)
            dst = (src + generator.integers(-20, 21, 3)).clip(0, 255)
            document['anchors'].append({'source_rgb':src.tolist(), 'target_rgb':dst.tolist()})
    with tempfile.TemporaryDirectory() as name:
        root = Path(name).resolve()
        asset = 'assets/source.png'
        prepare(root, asset, document)
        shutil.copyfile(app / 'assets/reference_v11/page_01_source.png', root / asset)
        # Use the shipped case7 raster, with no bench-only resize.
        with Image.open(root / asset) as im:
            size = list(im.size)
        strengths = [1, .75, .5, .25, 0, .75]
        snapshots = []
        durations = []
        with (patch.object(server, 'BASE', root),
              patch.object(server, 'MODEL_PATH', root / 'state/calibration.json'),
              patch.object(PhotoModel, 'support_overlay', autospec=True, side_effect=PhotoModel.support_overlay) as overlays,
              patch.object(reference_support, 'reference_support', wraps=reference_support.reference_support) as counts):
            for strength in strengths:
                start = time.perf_counter()
                result = server.preview({'asset':asset, 'strength':strength})
                durations.append(round(time.perf_counter() - start, 6))
                snapshots.append(snapshot(root, result))
            overlay_calls, count_calls = overlays.call_count, counts.call_count
        assert overlay_calls == count_calls
        assert snapshots[1] == snapshots[-1]
        assert len({s['range'][2] for s in snapshots}) == 1
        assert len({s['matched'][2] for s in snapshots[:-1]}) == len(strengths) - 1
        return {'anchors':count, 'source_dimensions':size, 'strengths':strengths, 'results':snapshots,
                'seconds':durations, 'changed_strength_seconds':round(sum(durations[1:5]), 6),
                'range_renders':overlay_calls, 'coverage_counts':count_calls}


def check_invalidation():
    document = json.loads((app / 'default_calibration.json').read_text('utf8'))
    with tempfile.TemporaryDirectory() as name:
        root = Path(name).resolve()
        asset = 'assets/replace.png'
        prepare(root, asset, document)
        source = root / asset
        Image.new('RGB', (20, 20), (154, 93, 45)).save(source, compress_level=0)
        with patch.object(server, 'BASE', root), patch.object(server, 'MODEL_PATH', root / 'state/calibration.json'):
            def run(strength):
                return server.preview({'asset':asset, 'strength':strength})
            original = snapshot(root, run(.25))
            previous = source.stat()
            Image.new('RGB', (20, 20), (44, 133, 176)).save(source, compress_level=0)
            os.utime(source, ns=(previous.st_atime_ns, previous.st_mtime_ns))
            assert source.stat().st_size == previous.st_size and source.stat().st_mtime_ns == previous.st_mtime_ns
            result = run(.25)
            replacement = snapshot(root, result)
            source_invalidated = replacement['matched'][2] != original['matched'][2]
            if not args.compare:
                return {'same_size_and_timestamp_source_invalidated':source_invalidated}
            assert source_invalidated
            expected = replacement['range']
            # The stale range is an otherwise valid RGB PNG of the wrong color.
            (root / result['range']).write_bytes((root / result['matched']).read_bytes())
            other = run(.5)
            assert snapshot(root, other)['range'] == expected
            # Detect a valid-looking edit to the saved report and a truncated prediction.
            report = (root / other['matched']).parent / 'comparison_info.json'
            altered = json.loads(report.read_text('utf8'))
            altered['anchors'] = -1
            server.write_json(report, altered)
            assert run(.5)['statistics']['anchors'] == len(document['anchors'])
            (root / other['matched']).write_bytes(b'incomplete PNG')
            assert snapshot(root, run(.5))['range'] == expected
            fresh = copy.deepcopy(document)
            for row in fresh['anchors']:
                row['enabled'] = False
            server.write_json(server.MODEL_PATH, fresh)
            empty = run(.5)
            assert empty['statistics']['anchors'] == 0
            assert empty['statistics']['reference_support']['extrapolated_percent'] == 100
            with Image.open(root / empty['matched']) as output, Image.open(source) as input_im:
                assert output.tobytes() == input_im.tobytes()
            return {'same_size_and_timestamp_source_invalidated':True, 'tampered_range_recalculated':True,
                    'damaged_prediction_and_report_recalculated':True, 'calibration_invalidated':True}


cases = {str(n):exercise_case(n) for n in (13, 128)}
receipt = {'cases':cases, 'invalidation':check_invalidation(), 'threads':1}
if args.compare:
    other = json.loads(args.compare.read_text('utf8'))['cases']
    comparisons = {}
    for key, case in cases.items():
        prior = other[key]
        assert prior['results'] == case['results'], f'Changed pixels, embedded ICC or statistics for {key}'
        assert prior['range_renders'] == 5 and case['range_renders'] == 1
        comparisons[key] = {'pixel_icc_and_statistics_equal':True, 'before_range_renders':5, 'after_range_renders':1,
                            'before_changed_seconds':prior['changed_strength_seconds'],
                            'after_changed_seconds':case['changed_strength_seconds'],
                            'before_cold_seconds':prior['seconds'][0], 'after_cold_seconds':case['seconds'][0],
                            'before_revisit_seconds':prior['seconds'][-1], 'after_revisit_seconds':case['seconds'][-1]}
    receipt['comparisons'] = comparisons
    print(json.dumps({'preview_strength_comparisons':comparisons, 'invalidation':receipt['invalidation']}))
args.out.parent.mkdir(parents=True, exist_ok=True)
args.out.write_text(json.dumps(receipt, indent=2) + '\n', encoding='utf8')
