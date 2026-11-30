"""Recompute the original Case 7 comparison using the candidate's Windows renderer.

Uses the reviewed panel geometry and the two gold landmarks in the pinned calibration.
Sampling, sRGB -> D65 Lab, aggregation and holdout partitioning are independent of
the production code. The candidate's photo predictor is the system under test.
"""
import argparse
import hashlib
import io
import json
from pathlib import Path
import sys
import tempfile

import numpy as np
from PIL import Image, ImageCms

PDF_HASH = 'e8cf05c8b3241d037ea40214213a95551a3ad24e49e001894b30c65b6bdcb23a'
PHOTO_HASH = '0704f99348a971c07f7fef83505bb89ed30996ac7350d6602a159f18f9061749'
CALIBRATION_HASH = '5653523ea74fb72bdfc4c60d31bca8c0e6f4b7b2ae03bbd6e576fbbd8aa75236'
GRACOL_HASH = '4ebbfad6bc9cfc033fdafdd8ac5df8159208932cb16d9a6596d349ae7ab50443'


def lab(rgb):
    """Independent IEC sRGB to D65 CIELAB conversion in 0..255 coordinates."""
    encoded = np.asarray(rgb, dtype=float) / 255
    linear = np.where(encoded <= 0.04045, encoded / 12.92, ((encoded + .055) / 1.055) ** 2.4)
    xyz = linear @ np.array([[.4124564, .2126729, .0193339],
                             [.3575761, .7151522, .1191920],
                             [.1804375, .0721750, .9503041]])
    normalized = xyz / [.95047, 1., 1.08883]
    threshold = 6 / 29
    f = np.where(normalized > threshold ** 3, np.cbrt(normalized),
                 normalized / (3 * threshold ** 2) + 4 / 29)
    x, y, z = f.T
    return np.column_stack((116 * y - 16, 500 * (x - y), 200 * (y - z)))


def differences(rgb, target):
    return np.linalg.norm(lab(rgb) - lab(target), axis=1)


def panel_transform(panel):
    """Compute a unit-panel to photograph projective map from its four corners."""
    rows = []
    values = []
    for (u, v), (x, y) in zip(((0, 0), (1, 0), (1, 1), (0, 1)), panel['photo_quad']):
        rows.extend(([u, v, 1, 0, 0, 0, -x*u, -x*v],
                     [0, 0, 0, u, v, 1, -y*u, -y*v]))
        values.extend((x, y))
    return np.append(np.linalg.solve(rows, values), 1).reshape(3, 3)


def project(matrix, uv):
    homogeneous = np.column_stack((uv, np.ones(len(uv)))) @ matrix.T
    return homogeneous[:, :2] / homogeneous[:, 2:]


def sample_pair(anchor, panel, source, photo):
    ident = anchor['id']
    x, y = anchor['source_xy']
    assert anchor['source_patch_radius'] == 6, ident
    offset = np.arange(-6, 7)
    xx, yy = np.meshgrid(x + offset, y + offset)
    x0, y0, x1, y1 = panel['source_rect']
    uv = np.column_stack(((xx.ravel() - x0) / (x1 - x0), (yy.ravel() - y0) / (y1 - y0)))
    matrix = panel_transform(panel)
    coords = project(matrix, uv)
    gold = ident in ('v11_14', 'v11_15')
    if gold:
        center = project(matrix, np.array([anchor['normalized_panel_uv']]))[0]
        coords += np.array(anchor['target_xy']) - center

    px, py = np.rint(coords).astype(int).T
    assert xx.min() >= 0 and xx.max() < source.shape[1], ident
    assert yy.min() >= 0 and yy.max() < source.shape[0], ident
    assert px.min() >= 0 and px.max() < photo.shape[1], ident
    assert py.min() >= 0 and py.max() < photo.shape[0], ident
    src = source[yy.ravel(), xx.ravel()].astype(float)
    dst = photo[py, px].astype(float)
    source_lab, photo_lab = lab(src), lab(dst)
    keep = np.linalg.norm(source_lab - np.median(source_lab, axis=0), axis=1) < 3
    keep &= np.linalg.norm(photo_lab - np.median(photo_lab, axis=0), axis=1) < 5
    if gold:
        keep &= (src[:, 0] - src[:, 2] > 30) & (dst[:, 0] - dst[:, 2] > 20)
    else:
        keep &= (src[:, 2] - src[:, 0] > 20) & (dst[:, 2] - dst[:, 0] > 20)

    assert keep.sum() == anchor['sample_count'] == 169, ident
    unique = set(zip(px[keep].tolist(), py[keep].tolist()))
    assert len(unique) == anchor['unique_photo_pixels'], ident
    pair = [np.rint(np.median(values[keep], axis=0)).astype(int).tolist() for values in (src, dst)]
    assert pair == [anchor['source_rgb'], anchor['target_rgb']], (ident, pair)
    return pair, unique


def srgb_pixels(path):
    with Image.open(path) as im:
        profile = ImageCms.ImageCmsProfile(io.BytesIO(im.info['icc_profile']))
        converted = ImageCms.profileToProfile(im, profile, ImageCms.createProfile('sRGB'),
                    renderingIntent=1, outputMode='RGB', flags=ImageCms.Flags.BLACKPOINTCOMPENSATION)
        return np.asarray(converted)


def checked_digest(path, expected):
    actual = hashlib.sha256(path.read_bytes()).hexdigest()
    assert actual == expected, (path.name, actual)
    return actual


def verify(app):
    sys.path.insert(0, str(app))
    import proof_pdf
    from prediction import Predictor

    pdf = app / 'reference_archive' / 'delivered_case7.pdf'
    photo_path = app / 'assets' / 'printed_case_reference.png'
    calibration = app / 'default_calibration.json'
    checked_digest(pdf, PDF_HASH)
    checked_digest(photo_path, PHOTO_HASH)
    checked_digest(calibration, CALIBRATION_HASH)
    checked_digest(app / 'icc' / 'GRACoL2013_CRPC6.icc', GRACOL_HASH)
    document = json.loads(calibration.read_text(encoding='utf-8'))
    anchors = document['anchors']
    assert len(anchors) == 13
    panels = {panel['label']: panel for panel in document['panels']}
    photo = srgb_pixels(photo_path)

    with tempfile.TemporaryDirectory() as work:
        rendered = proof_pdf.render(pdf, Path(work) / 'delivered', dpi=180)
        metadata = json.loads((rendered / 'preview_info.json').read_text(encoding='utf-8'))
        assert metadata['source_sha256'] == PDF_HASH and metadata['source_icc_sha256'] == GRACOL_HASH
        assert metadata['cmyk_preservation']['device_cmyk_default_normalized'] is False
        source = srgb_pixels(rendered / 'page_01_source.png')
    assert source.shape == (2361, 1446, 3) and photo.shape == (855, 565, 3)
    pairs = []
    unique_photo_pixels = set()
    for anchor in anchors:
        pair, unique = sample_pair(anchor, panels[anchor['panel']], source, photo)
        pairs.append(pair)
        unique_photo_pixels.update(unique)
    assert len(unique_photo_pixels) == 335
    inputs, observed = np.asarray(pairs).transpose(1, 0, 2)
    predicted, interpreted, _ = Predictor(document, 1, 'photo').forward(inputs)
    np.testing.assert_array_equal(interpreted, inputs)
    fit = differences(predicted, observed)
    initial = differences(inputs, observed)
    errors = np.full(len(anchors), np.nan)
    group_means = []
    for color in np.unique(inputs, axis=0):
        held = np.all(inputs == color, axis=1)
        train = [a for a, excluded in zip(anchors, held) if not excluded]
        predictor = Predictor(dict(document, anchors=train), 1, 'photo')
        estimates = predictor.forward(inputs[held])[0]
        errors[held] = differences(estimates, observed[held])
        group_means.append(float(errors[held].mean()))
    assert len(group_means) == 10 and np.isfinite(errors).all()
    measurements = [initial.mean(), fit.mean(), fit.max(), errors.mean(), np.mean(group_means), errors.max()]
    # Original released values from verification/2026-11-23.json.
    np.testing.assert_allclose(measurements,
        [16.16425752305465, 1.5808566543957088, 3.528143158376876,
         5.807965030158369, 5.014837434105198, 19.906350955915716], rtol=0, atol=1e-8)
    rows = [{'id': a['id'], 'source_rgb': s.tolist(), 'photo_rgb': t.tolist(),
             'predicted_rgb': p.tolist(), 'training_de76': float(f), 'held_group_de76': float(h)}
            for a, s, t, p, f, h in zip(anchors, inputs, observed, predicted, fit, errors)]
    return {'regions': rows, 'unique_inputs': 10, 'unique_photo_pixels': len(unique_photo_pixels),
            'training_mean_de76': float(fit.mean()), 'training_max_de76': float(fit.max()),
            'held_out_region_mean_de76': float(errors.mean()), 'held_out_group_mean_de76': float(np.mean(group_means)),
            'held_out_region_max_de76': float(errors.max()), 'reference_pdf_sha256': PDF_HASH,
            'reference_photo_sha256': PHOTO_HASH, 'source_icc_sha256': GRACOL_HASH,
            'scope': '13 recorded background correspondences in one existing photo; no new print measured.'}


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--app', type=Path, required=True)
    parser.add_argument('--out', type=Path, required=True, help='Output JSON file')
    args = parser.parse_args()
    result = verify(args.app.resolve())
    args.out.parent.mkdir(parents=True, exist_ok=True)
    args.out.write_text(json.dumps(result, indent=2) + '\n', encoding='utf-8')
    print(json.dumps({k: v for k, v in result.items() if k != 'regions'}))
