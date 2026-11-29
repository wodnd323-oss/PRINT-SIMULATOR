"""Exercise stored gradient geometry, rounding, and prediction on the extracted product."""
import argparse
import json
from pathlib import Path
import sys
import tempfile
from unittest.mock import patch

import numpy as np
from PIL import Image


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--app", type=Path, required=True)
    parser.add_argument("--expect-before", action="store_true")
    args = parser.parse_args()
    sys.path.insert(0, str(args.app.resolve()))
    import inverse_gradient as gradient
    from color_model import save_srgb
    from prediction import Predictor

    with tempfile.TemporaryDirectory() as folder:
        root = Path(folder)
        (root / "exports").mkdir()
        gradient.BASE = root
        side = 700
        y, x = np.indices((side, side))
        t = (x + y) / (2 * (side - 1))
        pixels = np.rint([72, 112, 148] + t[..., None] * np.array([106, 80, 60]))
        source = root / "square.png"
        save_srgb(Image.fromarray(pixels.astype(np.uint8)), source)

        line_colors, _, line_preview, _ = gradient._analyze(source, {"line": [[0, 0], [699, 699]]})
        axis = np.linspace(0, 1, line_preview.width)
        stops = np.linspace(0, 1, len(line_colors))
        expected = np.stack([np.interp(axis, stops, channel) for channel in line_colors.T], axis=-1)
        line_matches = np.array_equal(np.asarray(line_preview)[0], np.rint(expected).astype(np.uint8))

        bounds_rejected = False
        try:
            gradient._analyze(source, {"line": [[0, 0], [699.75, 699.75]]})
        except ValueError:
            bounds_rejected = True

        doc = {"anchors": []}
        batch_sizes = []
        original_forward = Predictor.forward

        def observed_forward(self, points, input_mode="RGB"):
            batch_sizes.append(len(np.asarray(points).reshape(-1, len(input_mode))))
            return original_forward(self, points, input_mode)

        with patch.object(Predictor, "forward", observed_forward):
            result = gradient.inverse_gradient(source, {"strength": 0, "tac": 400}, doc)
        record = result["two_stop"]
        with Image.open(root / result["target_preview"]) as im:
            width, height = im.size
        with Image.open(root / record["input_preview"]) as im:
            actual_input = np.asarray(im).copy()
        with Image.open(root / record["predicted_preview"]) as im:
            actual_output = np.asarray(im).copy()
        assert actual_input.shape == actual_output.shape == (height, width, 3)
        # Photo strength zero must give the exact saved input back. Get ink
        # independently from the unique codes of the PNG reopened from disk.
        assert np.array_equal(actual_input, actual_output)
        rgb_codes = np.unique(actual_input.reshape(-1, 3), axis=0)
        ink = Predictor(doc, 0, "photo").forward(rgb_codes)[2]
        assert int(ink.sum(axis=1).max()) * 100 / 255 == record["saved_png_max_ink_percent"]
        assert abs(result["analysis"]["css_angle"] - 135) < 1
        checks = {"square_export_preserves_aspect": width == height,
                  "line_uses_nearest_rgb_code": line_matches,
                  "source_pixel_center_bounds": bounds_rejected,
                  "avoids_full_preview_forward": max(batch_sizes) < width * height}
        print(json.dumps({"checks": checks, "saved_size": [width, height],
                          "largest_forward_batch": max(batch_sizes),
                          "saved_unique_rgb_codes": len(rgb_codes),
                          "saved_forward_and_tac_match": True}))
        if args.expect_before:
            assert not any(checks.values()), checks
        else:
            assert all(checks.values()), checks


if __name__ == "__main__":
    main()
