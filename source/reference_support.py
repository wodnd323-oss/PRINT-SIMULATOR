"""Describe proximity to photograph-model input reference colors.

This is a count of input colors, not a confidence or print-accuracy estimate.
The reporting thresholds do not change the fitted model or its configurable
local correction radius (26 Delta E 76 in the default calibration).
"""
import numpy as np
from color_model import rgb_to_lab


def reference_support(model, rgb):
    """Return photograph-reference proximity for sRGB ``(..., 3)`` values.

    A single RGB triplet is one sample. Neutral/low-chroma samples have D65
    Lab C* <= 16 and are counted separately. Among chromatic samples, the
    nearest enabled source reference determines mutually exclusive groups:
    extrapolated d >= model.radius, near d <= 12 AND d < model.radius, and
    transition d > 12 AND d < model.radius. The extrapolation boundary takes
    precedence even when a custom calibration radius is less than 12.

    ``*_samples`` are integer counts. The three ``*_percent`` fields use
    ``chromatic_samples`` as denominator, round to two decimals, and are None
    when that denominator is zero. No-reference models therefore classify
    every chromatic sample as extrapolated, without labeling neutral samples
    as validated. Callers apply this only to the photograph-model input path.
    """
    values = np.asarray(rgb)
    if values.ndim < 1 or values.shape[-1] != 3:
        raise ValueError('Reference support requires RGB triplets.')
    values = values.reshape(-1, 3)
    radius = float(getattr(model, 'radius', 26))
    if not np.isfinite(radius) or radius <= 0:
        raise ValueError('Reference support radius must be finite and positive.')
    counts = {'near': 0, 'transition': 0, 'extrapolated': 0}
    colored = 0
    # Keep RGB conversion, Lab conversion and distance work bounded on large
    # images. Counters are integers so patch order cannot alter percentages.
    for start in range(0, len(values), 8192):
        batch = np.asarray(values[start:start + 8192], dtype=float)
        if not np.isfinite(batch).all() or ((batch < 0) | (batch > 255)).any():
            raise ValueError('Reference support RGB values must be finite and within 0..255.')
        chromatic = batch[np.linalg.norm(rgb_to_lab(batch)[:, 1:], axis=1) > 16]
        colored += len(chromatic)
        if not len(chromatic):
            continue
        if hasattr(model, 'anchors') and not model.anchors:
            counts['extrapolated'] += len(chromatic)
            continue
        distance = np.asarray(model.nearest(chromatic))
        local = distance < radius
        counts['near'] += int(((distance <= 12) & local).sum())
        counts['transition'] += int(((distance > 12) & local).sum())
        counts['extrapolated'] += int((~local).sum())
    total = len(values)
    result = {
        'total_samples': total,
        'neutral_samples': total - colored,
        'chromatic_samples': colored,
        'percentage_denominator': 'chromatic_samples',
        'neutral_chroma_max': 16.0,
        'near_delta_e76_max': 12.0,
        'extrapolated_delta_e76_min': radius,
        'near_requires_local_support': True,
        'metric': 'Delta E 76, sRGB-derived D65 Lab',
        'meaning': 'Proximity of input colors to photograph references; not prediction accuracy. Extrapolation starts at the active model radius.',
    }
    for name, count in counts.items():
        result[name + '_samples'] = count
        result[name + '_percent'] = round(count * 100 / colored, 2) if colored else None
    return result


def single_reference_fields(model, baseline, mode):
    """Photo support for one baseline sRGB triplet; ICC has no photo fit."""
    if mode == 'icc':
        return {'reference_support': None, 'near_reference': None,
                'distance_from_reference': None}
    support = reference_support(model, baseline)
    distance = float(np.asarray(model.nearest(baseline)).item()) if model.anchors else None
    return {'reference_support': support, 'near_reference': bool(support['near_samples']),
            'distance_from_reference': round(distance, 2) if distance is not None else None}
