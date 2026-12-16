"""Check that only repeated ICC metadata serialization changes in an inverse job."""
import argparse
import gc
import hashlib
import json
from pathlib import Path
import sys
from unittest.mock import patch
import weakref

import numpy as np
from PIL import ImageCms


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--app', type=Path, required=True)
    args = parser.parse_args()
    app = args.app.resolve()
    sys.path.insert(0, str(app))
    from inverse_color import _inverse_predictor
    from prediction import image, Predictor
    doc = json.loads((app/'default_calibration.json').read_text(encoding='utf8'))
    rng = np.random.default_rng(1217)
    probes = np.vstack((np.tile(np.arange(256)[:,None],(1,3)),
                        [[0,0,255],[255,0,0],[0,255,0],[0,255,255]],
                        rng.integers(0,256,size=(8192,3))))
    cmyk = rng.integers(0,256,size=(8192,4))
    report = {}
    for mode, strength in (('photo',.75),('icc',0.)):
        plain = Predictor(doc,strength,mode)
        fast = _inverse_predictor(doc,strength,mode)
        assert fast.to_ink.output_profile is not plain.to_ink.output_profile
        assert fast.to_ink.output_profile.profile is fast.profile.profile
        calls = []
        original = ImageCms.ImageCmsProfile.tobytes

        def count(profile):
            data = original(profile)
            if profile.profile is fast.profile.profile:
                calls.append(len(data))
            return data

        with patch.object(ImageCms.ImageCmsProfile, 'tobytes', count):
            for values in (probes[:1], probes, probes[::-1], probes[::31]):
                a = ImageCms.applyTransform(image(values), plain.to_ink)
                b = ImageCms.applyTransform(image(values), fast.to_ink)
                assert a.tobytes() == b.tobytes()
                assert a.info['icc_profile'] == b.info['icc_profile']
                if len(values) != 1:
                    assert b.info['icc_profile'] is embedded
                embedded = b.info['icc_profile']
                for batch, space in ((values,'RGB'), (cmyk,'CMYK')):
                    before = plain.forward(batch,space)
                    after = fast.forward(batch,space)
                    assert all(np.array_equal(x,y) for x,y in zip(before,after))
        assert calls == [len(embedded)], calls
        report[mode] = {'serialization_count':len(calls), 'profile_bytes':len(embedded),
                        'icc_sha256':hashlib.sha256(embedded).hexdigest(),
                        'metadata_and_forward_arrays_equal':True}
        ref = weakref.ref(fast.to_ink.output_profile)
        del fast
        gc.collect()
        assert ref() is None, 'A previous job retained its metadata wrapper'
    print(json.dumps(report,indent=2))


if __name__ == '__main__':
    main()
