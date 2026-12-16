"""Compare product results from two separately extracted Windows bundles.

Run this script once with each bundle's runtime/python/python.exe. Use --app
APP --out RECEIPT.json, and add --compare OLD.json on the candidate run.
All test imports, edits, and exports use a temporary project directory.
"""
import argparse
import copy
import hashlib
import io
import json
import os
import shutil
from pathlib import Path
import sys
import tempfile


def digest(data):
    return hashlib.sha256(data).hexdigest()


def load(path):
    return json.loads(path.read_text(encoding='utf8'))


def image_record(path):
    from PIL import Image
    with Image.open(path) as im:
        profile = im.info.get('icc_profile')
        if not profile:
            raise AssertionError(f'Missing output profile: {path}')
        # Bundled LCMS stamps the creation time on each newly generated sRGB
        # profile. Preserve every color tag, rendering intent and profile ID.
        profile_without_date = profile[:24] + bytes(12) + profile[36:]
        return {'mode': im.mode, 'dimensions': list(im.size),
                'pixels_sha256': digest(im.tobytes()),
                'profile_without_creation_time_sha256': digest(profile_without_date)}


def image_input(app):
    import numpy as np
    from PIL import Image
    width, height = 193, 37
    y, x = np.indices((height, width))
    rgba = np.stack(((3*x + y) % 256, (x + 7*y) % 256, (11*x + 13*y) % 256,
                     np.choose((x//24) % 4, [0, 37, 215, 255])), axis=-1).astype('uint8')
    profile = (app / 'runtime/ghostscript/iccprofiles/a98.icc').read_bytes()
    with io.BytesIO() as stream:
        Image.fromarray(rgba).save(stream, format='PNG', icc_profile=profile)
        return stream.getvalue()


def record_import(work, record, revision):
    """Capture all exposed fields, proof metadata, rasters, and per-page inks."""
    fields = copy.deepcopy(record)
    assert fields.pop('render_revision') == revision
    pages = fields['pages']
    metadata_name = 'preview_info.json' if record['kind'] == 'pdf' else 'gamut_info.json'
    metadata = load((work / pages[0]['source']).parent / metadata_name)
    assert metadata.pop('render_revision') == revision
    if 'gamut_info' in fields:
        assert fields['gamut_info'].pop('render_revision') == revision
    pixels = {path: image_record(work / path) for page in pages for path in set(page.values())}
    inks = []
    if record['kind'] == 'pdf':
        for index, page in enumerate(pages, 1):
            inks.append(load((work / page['source']).parent / f'page_{index:02d}_ink.json'))
    return {'response': fields, 'metadata': metadata, 'pngs': pixels, 'inks': inks}


def record_preview(work, response):
    result = dict(response)
    for name in ('matched', 'range'):
        result[name] = image_record(work / response[name])
    return result


def gradient_input(path):
    import numpy as np
    from PIL import Image
    edges = [[32, 65, 123], [235, 202, 63], [105, 39, 84]]
    x = np.linspace(0, 1, 257)
    ramp = np.rint(np.stack([np.interp(x, [0, .5, 1], channel) for channel in zip(*edges)], axis=-1))
    # Each of the 33 selected coordinates sits on a five-pixel plateau.
    # Both the old neighborhood median and selected-center sampler therefore
    # see *exactly* the same target, including the clipped image endpoints.
    for x in range(0, 257, 8):
        ramp[max(0, x-2): min(257, x+3)] = ramp[x]
    Image.fromarray(np.tile(ramp[None].astype('uint8'), (13, 1, 1))).save(path)


def record_gradient(work, filename, document, mode, document_sampler):
    import numpy as np
    from PIL import Image
    from inverse_gradient import inverse_gradient
    from prediction import Predictor
    options = {'model_mode': mode, 'strength': .65, 'tac': 212.55,
               'line': [[0, 6], [256, 6]]}
    report = inverse_gradient(filename, options, document)
    predictor = Predictor(document, report['strength'], mode)
    analysis = report['analysis']
    # Check the real output before normalizing exactly two documented metadata
    # fields. No color, prediction, geometry, ICC or export field is ignored.
    sampling, samples = analysis.pop('line_sampling'), analysis.pop('line_source_samples', None)
    legacy = 'rounded pixel center; median of clipped 5x5 neighborhood'
    selected = 'selected pixel centers only; short segments interpolated in encoded sRGB'
    if document_sampler == 'selected':
        assert (sampling, samples) == (selected, 33), (sampling, samples)
    else:
        assert (sampling, samples) == (legacy, None), (sampling, samples)
    with Image.open(filename) as im:
        oracle = np.asarray(im)[6, ::8]
    with Image.open(work / report['target_preview']) as im:
        sample_at = np.linspace(0, 1, im.width)
        sample_from = np.linspace(0, 1, len(oracle))
        expected_preview = np.rint(np.stack([
            np.interp(sample_at, sample_from, c) for c in oracle.T
        ], axis=-1)).astype('uint8')
        assert np.array_equal(np.asarray(im), np.repeat(expected_preview[None], im.height, axis=0))
    report['target_preview'] = image_record(work / report['target_preview'])
    for variant in ('two_stop', 'three_stop'):
        item = report[variant]
        if item is None:
            continue
        input_path = work / item['input_preview']
        predicted_path = work / item['predicted_preview']
        with Image.open(input_path) as im:
            shape = (im.height, im.width, 3)
            inputs = np.asarray(im).reshape(-1,3)
            colors, indices = np.unique(inputs, axis=0, return_inverse=True)
        expected, _, ink = predictor.forward(colors)
        with Image.open(predicted_path) as actual:
            assert np.array_equal(np.asarray(actual), expected[indices.reshape(-1)].reshape(shape))
        actual_max = int(ink.sum(axis=1).max()) * 100 / 255
        assert actual_max == item['saved_png_max_ink_percent'] and actual_max <= options['tac']
        item['saved_unique_rgb_count'] = int(len(colors))
        item['input_preview'] = image_record(input_path)
        item['predicted_preview'] = image_record(predicted_path)
    return report


def collect(app, work, document_sampler):
    sys.path.insert(0, str(app))
    # server initializes state from its own module directory at import time.
    # Load that exact module from the temporary project from the start so no
    # repair/migration ever touches even a corrupt calibration in the bundle.
    shutil.copyfile(app / 'server.py', work / 'server.py')
    shutil.copyfile(app / 'default_calibration.json', work / 'default_calibration.json')
    sys.path.insert(0, str(work))
    import inverse_gradient
    import server
    from inverse_color import inverse_color
    from startup_state import REVISION
    assert server.BASE == work and server.MODEL_PATH == work / 'state/calibration.json'
    inverse_gradient.BASE = work
    document = server.model_doc()
    server.write_json(work / 'catalog.json', {'cases': []})

    photo = image_input(app)
    delivered = (app / 'reference_archive/delivered_case7.pdf').read_bytes()
    imported = {}
    preview = {}
    sources = {}
    for key, data, importer, name in (
            ('tagged_rgba', photo, server.import_rgb, 'tagged.png'),
            ('case7', delivered, server.import_pdf, 'delivered_case7.pdf')):
        row = importer(data, name)
        assert row['source_sha256'] == digest(data)
        imported[key] = record_import(work, row, REVISION)
        sources[key] = row['pages'][0]['source']
        for strength in ([1, .375, 0, .375] if key == 'tagged_rgba' else [1, .65]):
            value = record_preview(work, server.preview({'asset': sources[key], 'strength': strength}))
            label = f'{key}/{strength}'
            if label in preview:
                assert value == preview[label], 'Repeated preview differs'
            preview[label] = value
    assert preview['tagged_rgba/0']['matched']['pixels_sha256'] == image_record(work / sources['tagged_rgba'])['pixels_sha256']

    inverses = {}
    for index, (mode, rgb, strength, tac) in enumerate((
            ('photo', [42, 101, 147], 1, 300), ('photo', [182, 31, 199], .375, 212.55),
            ('photo', [235, 234, 230], 0, 400), ('icc', [20, 50, 88], 1, 225))):
        inverses[str(index)] = inverse_color({'model_mode':mode, 'rgb':rgb, 'strength':strength, 'tac':tac}, document)
    changed = copy.deepcopy(document)
    changed['anchors'][0]['enabled'] = False
    changed['radius'] = 15
    server.write_json(server.MODEL_PATH, changed)
    target = {'asset': sources['tagged_rgba'], 'strength': .375}
    edited = record_preview(work, server.preview(target))
    assert edited['statistics']['anchors'] == preview['tagged_rgba/0.375']['statistics']['anchors'] - 1
    preview['after_calibration_change'] = edited
    server.write_json(server.MODEL_PATH, document)
    assert record_preview(work, server.preview(target)) == preview['tagged_rgba/0.375']

    ramp = work / 'three_stop.png'
    gradient_input(ramp)
    gradients = {mode: record_gradient(work, ramp, changed, mode, document_sampler) for mode in ('photo', 'icc')}
    assert all(value['three_stop'] is not None for value in gradients.values()), 'Fixture must exercise three-stop paths'
    return {'imports': imported, 'previews': preview, 'single_color_inverse': inverses, 'gradients': gradients}


def first_difference(old, new, path='result'):
    if type(old) is not type(new):
        return path + ' (type)'
    if isinstance(old, dict):
        if old.keys() != new.keys():
            return path + ' (keys: ' + str(sorted(old.keys() ^ new.keys())) + ')'
        for key in old:
            mismatch = first_difference(old[key], new[key], path + '/' + key)
            if mismatch:
                return mismatch
    elif isinstance(old, list):
        if len(old) != len(new):
            return path + ' (length)'
        for idx, (before, after) in enumerate(zip(old, new)):
            mismatch = first_difference(before, after, f'{path}/{idx}')
            if mismatch:
                return mismatch
    elif old != new:
        return f'{path}: {old!r} != {new!r}'
    return None


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--app', required=True, type=Path)
    parser.add_argument('--out', required=True, type=Path)
    parser.add_argument('--compare', type=Path)
    parser.add_argument('--expected-sampler', choices=('legacy', 'selected'), required=True)
    args = parser.parse_args()
    app = args.app.resolve()
    assert os.name == 'nt' and Path(sys.executable).resolve() == (app/'runtime/python/python.exe').resolve()
    with tempfile.TemporaryDirectory(prefix='hardys_equivalence_') as temp:
        report = collect(app, Path(temp).resolve(), args.expected_sampler)
    args.out.parent.mkdir(parents=True, exist_ok=True)
    args.out.write_text(json.dumps(report, ensure_ascii=False, indent=2, allow_nan=False) + '\n', encoding='utf8')
    if args.compare:
        mismatch = first_difference(load(args.compare), report)
        if mismatch:
            raise AssertionError('R2/R3 output mismatch: ' + mismatch)
    print(json.dumps({'imports': list(report['imports']), 'previews': len(report['previews']),
                      'single_color_inverse': len(report['single_color_inverse']),
                      'gradient_modes': list(report['gradients']),
                      'exact_same_target_equivalence': bool(args.compare)}))


if __name__ == '__main__':
    main()
