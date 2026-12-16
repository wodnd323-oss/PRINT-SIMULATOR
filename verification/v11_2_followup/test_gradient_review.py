"""Exercise stored gradient geometry, rounding, and prediction on the extracted product."""
import argparse
import ctypes
import hashlib
import os
import time
import json
from pathlib import Path
import sys
import tempfile
from unittest.mock import patch

# Keep the paired diagnostic on one numerical thread for a modest PC.
os.environ.update(OPENBLAS_NUM_THREADS='1', OMP_NUM_THREADS='1', MKL_NUM_THREADS='1')

import numpy as np
from PIL import Image


def windows_peak_bytes():
    from ctypes import wintypes
    class Counters(ctypes.Structure):
        _fields_ = [("cb", wintypes.DWORD), ("faults", wintypes.DWORD)] + [
            (name, ctypes.c_size_t) for name in ("peak_ws", "ws", "pp", "p", "pn", "n", "pf", "peak_pf")]

    counters = Counters()
    counters.cb = ctypes.sizeof(counters)
    kernel = ctypes.WinDLL("kernel32", use_last_error=True)
    get_memory = kernel.K32GetProcessMemoryInfo
    get_memory.argtypes = [wintypes.HANDLE, ctypes.POINTER(Counters), wintypes.DWORD]
    get_memory.restype = wintypes.BOOL
    if not get_memory(wintypes.HANDLE(-1), ctypes.byref(counters), counters.cb):
        raise ctypes.WinError(ctypes.get_last_error())
    return counters.peak_ws


def benchmark(app, nanchors, receipt, compare):
    import inverse_gradient as gradient
    from prediction import Predictor
    from color_model import save_srgb

    doc = json.loads((app / "default_calibration.json").read_text(encoding="utf-8"))
    base = [a for a in doc["anchors"] if a.get("enabled", True)]
    doc["anchors"] = [base[i % len(base)] for i in range(nanchors)]
    counts = {}
    elapsed = {}
    original = Predictor.forward

    def observed_forward(self, points, input_mode="RGB"):
        caller = sys._getframe(2).f_code.co_name
        name = caller if caller in ("score", "previews", "repair") else "other"
        batch = len(np.asarray(points).reshape(-1, len(input_mode)))
        stats = counts.setdefault(name, {"calls": 0, "total_rows": 0, "max_rows": 0})
        stats["calls"] += 1
        stats["total_rows"] += batch
        stats["max_rows"] = max(stats["max_rows"], batch)
        before = time.perf_counter()
        result = original(self, points, input_mode)
        elapsed[name] = elapsed.get(name, 0) + time.perf_counter() - before
        return result

    with tempfile.TemporaryDirectory() as folder:
        root = Path(folder)
        (root / "exports").mkdir()
        gradient.BASE = root
        y, x = np.indices((240, 640))
        ramp = ((x + y) / (639 + 239))[..., None]
        pixels = np.rint([55, 116, 144] + ramp * np.array([116, -40, -60]))
        source = root / "source.png"
        save_srgb(Image.fromarray(pixels.astype(np.uint8)), source)
        payload = {"model_mode": "photo", "strength": .75, "tac": 300}
        start = time.perf_counter()
        with patch.object(Predictor, "forward", observed_forward):
            result = gradient.inverse_gradient(source, payload, doc)
        end = time.perf_counter()
        evidence = {"anchors": nanchors, "size": [640, 240], "seconds": end-start,
                    "peak_working_set_bytes": windows_peak_bytes(), "forward_batches": counts,
                    "forward_seconds": elapsed, "numerical_threads": 1, "output": {}}
        target = root / result["target_preview"]
        with Image.open(target) as im:
            evidence["output"]["target"] = hashlib.sha256(im.tobytes()).hexdigest()
        for key in ("two_stop", "three_stop"):
            record = result[key]
            if record is None:
                continue
            summary = {"stops": record["stops"], "saved_tac": record["saved_png_max_ink_percent"],
                       "mean_delta": record["mean_delta_e76"], "max_delta": record["max_delta_e76"]}
            for path in ("input_preview", "predicted_preview"):
                with Image.open(root / record[path]) as im:
                    summary[path] = hashlib.sha256(im.tobytes()).hexdigest()
            evidence["output"][key] = summary
        if compare:
            previous = json.loads(compare.read_text(encoding="utf-8"))
            evidence["output_identical_to_previous"] = previous["output"] == evidence["output"]
            evidence["previous_seconds"] = previous["seconds"]
            evidence["previous_peak_working_set_bytes"] = previous["peak_working_set_bytes"]
        receipt.parent.mkdir(parents=True, exist_ok=True)
        receipt.write_text(json.dumps(evidence, indent=2), encoding="utf-8")
        print(json.dumps(evidence))
        if compare:
            assert evidence["output_identical_to_previous"], "Forward, stops or stored pixels changed"


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--app", type=Path, required=True)
    parser.add_argument("--expect-before", action="store_true")
    parser.add_argument("--benchmark", choices=(13,128), type=int)
    parser.add_argument("--receipt", type=Path)
    parser.add_argument("--compare", type=Path)
    args = parser.parse_args()
    sys.path.insert(0, str(args.app.resolve()))
    if args.benchmark:
        if not args.receipt:
            parser.error("--benchmark requires --receipt")
        return benchmark(args.app.resolve(), args.benchmark, args.receipt, args.compare)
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

        doc = {"radius": 100, "anchors": [{"source_rgb": [98, 132, 168],
                                           "target_rgb": [98, 132, 168]}]}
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
        gray = root / "neutral.png"
        save_srgb(Image.new("RGB", (32, 8), (160, 160, 160)), gray)
        neutral = gradient.inverse_gradient(gray, {"strength": 0, "tac": 400}, doc)
        assert neutral["two_stop"]["reference_support"]["chromatic_samples"] == 0
        support = record["reference_support"]
        assert support["extrapolated_percent"] == 0 and support["transition_samples"] > 0
        checks = {"custom_radius_report": result["extrapolated_sample_percent"] == 0,
                  "neutral_report": neutral["extrapolated_sample_percent"] is None,
                  "square_export_preserves_aspect": width == height,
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
