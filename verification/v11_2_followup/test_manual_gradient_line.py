"""Check thin strokes, endpoints, short segment interpolation and saved previews."""
import argparse
import json
from pathlib import Path
import sys
import tempfile

import numpy as np
from PIL import Image


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('--app', required=True, type=Path)
    app = parser.parse_args().app.resolve()
    sys.path.insert(0, str(app))
    import inverse_gradient as gradient

    with tempfile.TemporaryDirectory() as folder:
        root = Path(folder)
        gradient.BASE = root
        (root / 'exports').mkdir()
        # A one-pixel rule drawn on paper must not turn into a white gradient.
        first, last = [5, 92, 124], [205, 30, 40]
        ramp = np.rint(np.linspace(first, last, 129)).astype('uint8')
        expected = ramp[::4]
        white = np.full((129, 129, 3), 255, dtype='uint8')
        for i, (points, width) in enumerate((
            ([[0, 5], [128, 5]], 1), ([[0, 5], [128, 5]], 2),
            ([[5, 0], [5, 128]], 1), ([[0, 0], [128, 128]], 1),
        )):
            data = white.copy()
            if i < 2:
                data[5:5 + width] = ramp
            elif i == 2:
                data[:, 5] = ramp
            else:
                data[np.arange(129), np.arange(129)] = ramp
            file = root / f'rule-{i}.png'
            Image.fromarray(data).save(file)
            for line, oracle in ((points, expected), (points[::-1], expected[::-1])):
                colors, _, _, info = gradient._analyze(file, {'line': line})
                assert np.array_equal(colors, oracle), (i, colors[0], colors[-1])
                assert info['line_sample_count'] == info['line_source_samples'] == 33

        # A short line should not lose both ends to a clipped neighborhood.
        short = root / 'short.png'
        nine = np.linspace([16, 24, 32], [208, 120, 160], 9).astype('uint8')
        Image.fromarray(np.tile(nine[None, :, :], (9, 1, 1))).save(short)
        colors, _, _, info = gradient._analyze(short, {'line': [[0, 4], [8, 4]]})
        assert np.array_equal(colors, np.linspace(nine[0], nine[-1], 33))
        assert info['line_source_samples'] == 9
        picks = [[.25, 3.75], [7.25, 6.25]]
        a = gradient._analyze(short, {'line': picks})[0]
        b = gradient._analyze(short, {'line': picks[::-1]})[0]
        assert np.array_equal(a, b[::-1])

        doc = json.loads((app / 'default_calibration.json').read_text(encoding='utf8'))
        reports = {}
        for mode in ('photo', 'icc'):
            result = gradient.inverse_gradient(
                root / 'rule-0.png', {'line': [[0, 5], [128, 5]], 'model_mode': mode,
                                      'strength': 0, 'tac': 400}, doc)
            assert result['target_stops'] == [first, last]
            assert result['analysis']['line_source_samples'] == 33
            with Image.open(root / result['target_preview']) as image:
                pixels = np.asarray(image)
                expected_stripe = np.rint(np.stack([
                    np.interp(np.linspace(0, 1, image.width), np.linspace(0, 1, len(expected)), channel)
                    for channel in expected.T
                ], axis=-1)).astype('uint8')
                assert np.array_equal(pixels, np.repeat(expected_stripe[None], image.height, axis=0)), mode
            candidate = result['two_stop']
            assert candidate['saved_png_max_ink_percent'] <= 400
            assert np.isfinite(candidate['saved_png_mean_delta_e76'])
            if mode == 'photo':
                assert candidate['mean_delta_e76'] == 0
                assert candidate['saved_png_mean_delta_e76'] < 1
            reports[mode] = {'ends': result['target_stops'],
                             'stored_mean_delta_e76': candidate['saved_png_mean_delta_e76']}
        print(json.dumps({'thin_line_orientations': 4, 'forward_and_reverse': True,
                          'short_and_fractional': True, 'reports': reports}))


if __name__ == '__main__':
    main()
