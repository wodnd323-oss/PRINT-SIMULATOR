"""Validate reporting against actual predicted colors and 8-bit ink separations.

Use the application's embedded interpreter: test_model_review.py APP [--before].
The --before run expects the three reporting defects in the previous candidate.
"""
import argparse
import copy
import json
import math
import pathlib
import sys
from unittest.mock import patch

parser = argparse.ArgumentParser(description=__doc__)
parser.add_argument('app', type=pathlib.Path)
parser.add_argument('--before', action='store_true')
args = parser.parse_args()
app = args.app.resolve()
sys.path.insert(0, str(app))

import numpy as np
import inverse_color as inverse
from color_model import PhotoModel, rgb_to_lab
from prediction import Predictor

doc = json.loads((app / 'default_calibration.json').read_text('utf8'))
source = np.array([row['source_rgb'] for row in doc['anchors']])
target = np.array([row['target_rgb'] for row in doc['anchors']])
assert len(source) == 13
model = PhotoModel(doc)
train_errors = np.linalg.norm(rgb_to_lab(model.transform(source)) - rgb_to_lab(target), axis=1)
held_errors = []
for i, rgb in enumerate(source):
    held = copy.deepcopy(doc)
    held['anchors'] = [a for a in held['anchors'] if not np.array_equal(a['source_rgb'], rgb)]
    estimate = PhotoModel(held).transform(rgb)
    held_errors.append(float(np.linalg.norm(rgb_to_lab(estimate) - rgb_to_lab(target[i]))))
print(json.dumps({'case7_regions': len(source), 'source_rgb_groups': len(np.unique(source,axis=0)),
                  'training_mean_continuous': float(train_errors.mean()),
                  'held_color_mean_continuous': float(np.mean(held_errors)),
                  'held_color_max_continuous': max(held_errors)}), flush=True)

# Keep the normal API path and capture exactly the feasibility predicate used
# by the optimizer. This isolates its limit from which candidate wins a search.
class Captured(Exception):
    pass


def inspect_limit(points, forward, *args, **kwargs):
    global accepted_over_limit
    _, _, _, valid = forward([[255, 1, 0, 0]])
    accepted_over_limit = bool(valid[0])
    raise Captured


cap = math.nextafter(256 * 100 / 255, -math.inf)
with patch.object(inverse, '_search', side_effect=inspect_limit):
    try:
        inverse.inverse_color({'rgb': [0, 0, 0], 'tac': cap}, doc)
    except Captured:
        pass
assert accepted_over_limit == args.before, (cap, accepted_over_limit)

# radius 1 < distance < 12: this chromatic input is outside the active fit.
local = copy.deepcopy(doc)
local['radius'] = 1
local['anchors'] = [{'source_rgb': [150, 90, 40], 'target_rgb': [145, 85, 35]}]
request = {'rgb': [158, 90, 40], 'strength': 0, 'tac': 400}
from PIL import Image
classified = PhotoModel(local).support(Image.new('RGB', (1,1), tuple(request['rgb'])))
assert classified['unsupported_percent'] == 100
assert classified['near_reference_percent'] == (100 if args.before else 0)
results = {}
for mode in ('photo', 'icc'):
    result = inverse.inverse_color(dict(request, model_mode=mode), local)
    records = [result['rgb_result'], result['cmyk_result']]
    path = Predictor(local, 0, mode)
    for record, kind in zip(records, ('RGB', 'CMYK')):
        point = record['input_rgb'] if kind == 'RGB' else np.rint(np.array(record['cmyk']) * 255 / 100)
        predicted, _, ink = path.forward([point], kind)
        assert predicted[0].tolist() == record['predicted_rgb']
        results[(mode, kind)] = record['total_ink_percent'] == round(int(ink.sum()) * 100 / 255, 2)
    rgb = result['rgb_result']
    if mode == 'photo':
        assert rgb['input_rgb'] == request['rgb']
        assert 1 < rgb['distance_from_reference'] < 12
        assert rgb['reference_support']['extrapolated_samples'] == 1
        assert rgb['near_reference'] is args.before
    else:
        assert (rgb['near_reference'] is not None) == args.before
        assert (rgb['distance_from_reference'] is not None) == args.before
assert all(results.values()) != args.before, results

if not args.before:
    for total in range(255, 1021):
        boundary = total * 100 / 255
        assert inverse.ink_code_limit(boundary) == total
        assert inverse.ink_code_limit(math.nextafter(boundary, -math.inf)) == total - 1
        assert inverse.ink_code_limit(math.nextafter(boundary, math.inf)) == total
    from reference_support import single_reference_fields
    empty = PhotoModel(dict(local, anchors=[]))
    fields = single_reference_fields(empty, np.array([[155, 90, 40]]), 'photo')
    assert fields['distance_from_reference'] is None and fields['near_reference'] is False
print(json.dumps({'prior_findings_reproduced': args.before, 'post_fix_pass': not args.before,
                  'cap_below_256_codes': cap, 'accepted_over_limit': accepted_over_limit,
                  'quantized_total_matches': {'/'.join(k): v for k, v in results.items()}}))
