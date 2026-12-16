"""Compare PDF color-space references and GA16 PNG output to independent fixtures."""
import argparse
import io
import json
import pathlib
import struct
import sys
import zlib


def chunk(kind, data):
    return struct.pack(">I", len(data)) + kind + data + struct.pack(">I", zlib.crc32(kind + data))


def test_gray_alpha(fixtures, out):
    import numpy as np
    from PIL import Image, ImageCms
    from proof_rgb_image import read_image_srgb

    with Image.open(fixtures / "gray16_icc_linear.png") as img:
        icc = img.info["icc_profile"]
    gray = np.arange(0, 65536, 257, dtype=np.uint16).reshape(16, 16)
    gray[:, 1] = [1, 17, 33, 49, 65, 81, 97, 113, 129, 145, 161, 177, 193, 209, 225, 241]
    alpha = np.tile([0, 1, 128, 255, 256, 514, 1234, 8192, 16001,
                     32767, 32768, 49151, 51000, 65408, 65534, 65535], (16, 1)).astype(np.uint16)
    profile = ImageCms.ImageCmsProfile(io.BytesIO(icc))
    expected_rgb = np.asarray(ImageCms.profileToProfile(
        Image.fromarray(gray), profile, ImageCms.createProfile("sRGB"), outputMode="RGB",
        renderingIntent=1, flags=ImageCms.Flags.BLACKPOINTCOMPENSATION))
    tests = {}
    for name, opacity in [("translucent", alpha), ("opaque", np.full_like(alpha, 65535))]:
        pairs = np.stack([gray, opacity], axis=-1).astype(">u2")
        scanlines = b"".join(b"\0" + row.tobytes() for row in pairs)
        file = out / ("gray_alpha16_" + name + ".png")
        file.write_bytes(b"\x89PNG\r\n\x1a\n" +
            chunk(b"IHDR", struct.pack(">IIBBBBB", 16, 16, 16, 4, 0, 0, 0)) +
            chunk(b"iCCP", b"gray\0\0" + zlib.compress(icc)) +
            chunk(b"IDAT", zlib.compress(scanlines)) + chunk(b"IEND", b""))
        actual, info = read_image_srgb(file)
        a = opacity[:, :, None].astype(np.float64) / 65535
        expected = np.rint(expected_rgb * a + 255 * (1 - a)).astype(np.uint8)
        delta = int(np.abs(np.asarray(actual, dtype=int) - expected).max())
        tests[name] = {"max_rgb_error": delta, "profile_applied": not info["profile_assumed"],
                       "metadata": info}
    return tests


def test_packed_gray_transparency(fixtures, out):
    """Wire keys must be expanded just like the decoded grayscale samples."""
    import numpy as np
    from PIL import Image
    from proof_rgb_image import read_image_srgb, proof_image

    with Image.open(fixtures / "gray16_icc_linear.png") as image:
        gray_icc = image.info["icc_profile"]
    tags = {"plain": b"", "gamma": chunk(b"gAMA", struct.pack(">I", 100000)),
            "icc": chunk(b"iCCP", b"gray\0\0" + zlib.compress(gray_icc))}
    count = 0
    for depth in (2, 4, 8):
        levels = 1 << depth
        per_byte = 8 // depth
        packed = bytes(sum((i + j) << (8 - depth * (1 + j)) for j in range(per_byte))
                       for i in range(0, levels, per_byte))
        header = b"\x89PNG\r\n\x1a\n" + chunk(
            b"IHDR", struct.pack(">IIBBBBB", levels, 1, depth, 0, 0, 0, 0))
        data = chunk(b"IDAT", zlib.compress(b"\0" + packed)) + chunk(b"IEND", b"")
        for name, color in tags.items():
            file = out / f"trns_{depth}_{name}.png"
            file.write_bytes(header + color + data)
            reference, _ = read_image_srgb(file)
            for key in (0, 1, levels // 2, levels - 1):
                file.write_bytes(header + color + chunk(b"tRNS", struct.pack(">H", key)) + data)
                source = file.read_bytes()
                rgb, info = read_image_srgb(file)
                expected = np.array(reference)
                expected[0, key] = 255
                assert np.array_equal(np.asarray(rgb), expected), (depth, name, key)
                assert info["alpha_composite"], (depth, name, key, info)
                if depth == 4 and name == "icc" and key == 1:
                    target = proof_image(file, out / "trns_proof")
                    with Image.open(target / "RGB_reference.png") as ref:
                        assert np.array_equal(np.asarray(ref), expected)
                assert file.read_bytes() == source
                count += 1
    return {"matched": count, "proof_reference": True}


def test_pdf_default(fixtures, out):
    from pypdf import PdfReader, PdfWriter
    from pypdf.generic import NameObject, DecodedStreamObject, NumberObject
    import proof_pdf

    original = fixtures / "unprofiled_cmyk_unused_gracol_resource.pdf"
    cases = {}
    for name in ("explicit_device", "image_device", "unused_default"):
        writer = PdfWriter()
        writer.add_page(PdfReader(original).pages[0])
        page = writer.pages[0]
        resources = page["/Resources"]
        spaces = resources["/ColorSpace"]
        spaces[NameObject("/DefaultCMYK")] = spaces["/Unused"]
        del spaces[NameObject("/Unused")]
        rgb_content = b"0 0 1 rg 0 0 32 32 re f"
        operations = b"/DeviceCMYK cs 0 0 0 1 sc 0 0 32 32 re f"
        if name == "image_device":
            from pypdf.generic import DictionaryObject
            image = DecodedStreamObject()
            image.update({NameObject("/Type"): NameObject("/XObject"),
                          NameObject("/Subtype"): NameObject("/Image"),
                          NameObject("/Width"): NumberObject(1), NameObject("/Height"): NumberObject(1),
                          NameObject("/BitsPerComponent"): NumberObject(8),
                          NameObject("/ColorSpace"): NameObject("/DeviceCMYK")})
            image.set_data(bytes([0, 255, 0, 0]))
            resources[NameObject("/XObject")] = DictionaryObject({NameObject("/Im0"): writer._add_object(image)})
            operations = b"q 32 0 0 32 0 0 cm /Im0 Do Q"
        elif name == "unused_default":
            operations = rgb_content
        stream = DecodedStreamObject()
        stream.set_data(operations)
        page[NameObject("/Contents")] = writer._add_object(stream)
        fixture = out / (name + ".pdf")
        with fixture.open("wb") as dst:
            writer.write(dst)
        reader = PdfReader(fixture)
        discovered, warnings = proof_pdf.object_icc_profiles(reader)
        used, usage_warnings = proof_pdf.object_icc_profiles(reader, used_only=True)
        cases[name] = {"discovered": len(discovered), "used": len(used),
                       "warnings": warnings + usage_warnings}
    return cases


def test_strips(out):
    import numpy as np
    from PIL import Image
    from proof_rgb_image import _gray_alpha16
    from proof_pdf import tac_overlay

    width, height = 2048, 257
    gray = np.arange(width, dtype=np.uint16)
    opaque = np.full(width, 65535, dtype=np.uint16)
    mixed = opaque.copy()
    mixed[-2:] = (1, 512)
    def scan(opacity):
        return b"\0" + np.stack([gray, opacity], axis=-1).astype(">u2").tobytes()
    opaque_row = scan(opaque)
    for name, last_row in (("opaque", opaque_row), ("late_alpha", scan(mixed))):
        file = out / ("strips_" + name + ".png")
        file.write_bytes(b"\x89PNG\r\n\x1a\n" +
            chunk(b"IHDR", struct.pack(">IIBBBBB", width, height, 16, 4, 0, 0, 0)) +
            chunk(b"IDAT", zlib.compress(opaque_row * (height - 1) + last_row)) + chunk(b"IEND", b""))
        image, alpha = _gray_alpha16(file)
        assert np.all(np.asarray(image) == gray)
        if name == "opaque":
            assert alpha is None
        else:
            assert np.all(alpha[:-1] == 65535) and np.array_equal(alpha[-1], mixed)

    # Just below/at/above each 8-bit ink boundary, across several strips.
    rng = np.random.default_rng(42)
    inks = rng.integers(256, size=(height,width,4), dtype=np.uint8)
    inks[0,:4] = [[255,255,255,0], [255,255,255,1], [255,255,255,76], [255,255,255,77]]
    rgb = rng.integers(256, size=(height,width,3), dtype=np.uint8)
    sums = inks.astype(np.float64).sum(axis=2)*100/255
    expected = rgb.copy()
    expected[sums > 300] = [255,0,255]
    relative = Image.fromarray(rgb)
    stats = tac_overlay(Image.frombytes("CMYK", (width,height), inks.tobytes()), relative)
    assert np.array_equal(np.asarray(relative), expected)
    assert stats["max_TAC_percent"] == round(float(sums.max()), 2)
    for bound in (300, 330):
        assert stats[f"pixels_over_{bound}_percent"] == round(float((sums>bound).mean()*100),3)
    return {"pixels": width*height, "transparent_and_opaque_strips": True,
            "tac_pixels_and_statistics_match_original": True}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--app", type=pathlib.Path, required=True)
    parser.add_argument("--fixtures", type=pathlib.Path, required=True)
    parser.add_argument("--out", type=pathlib.Path, required=True)
    parser.add_argument("--expect-old", action="store_true")
    args = parser.parse_args()
    sys.path.insert(0, str(args.app.resolve()))
    args.out.mkdir(parents=True, exist_ok=True)
    gray = test_gray_alpha(args.fixtures, args.out)
    pdf = test_pdf_default(args.fixtures, args.out)
    checks = {"gray_alpha16": gray, "default_device_icc": pdf}
    if not args.expect_old:
        checks["memory_bounded_strips"] = test_strips(args.out)
        checks["packed_gray_transparency"] = test_packed_gray_transparency(args.fixtures, args.out)
    (args.out / "proof_review.json").write_text(json.dumps(checks, ensure_ascii=False, indent=2), encoding="utf8")
    print(json.dumps(checks, ensure_ascii=False))
    assert all(case["discovered"] == 1 and not case["warnings"] for case in pdf.values())
    assert pdf["unused_default"]["used"] == 0
    for key in ("explicit_device", "image_device"):
        assert pdf[key]["used"] == (0 if args.expect_old else 1), pdf[key]
    for case in gray.values():
        if args.expect_old:
            assert case["max_rgb_error"] > 0 and not case["profile_applied"], case
        else:
            assert case["max_rgb_error"] == 0 and case["profile_applied"], case


if __name__ == "__main__":
    main()
