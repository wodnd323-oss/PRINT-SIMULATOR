import json
from pathlib import Path
r=Path('evidence/before')
def read(p):return json.loads(p.read_text(encoding='utf8'))
ui=read(r/'ui_state_results.json');assert ui['completed']
assert {x['id'] for x in ui['findings']}=={'UI-01','UI-02','UI-03','UI-04'}
g=read(r/'inverse_geometry_results.json')['tests']['thin_identity']
assert len(g['target_unique_rgb'])==1 and g['analysis']['style']=='가로 그라데이션'
assert read(r/'tac_boundary_results.json')['finding_reproduced']
p=read(r/'windows/gray_icc_provenance/portable_gray_icc_provenance_results.json')
assert p['all_checks_completed']
assert p['checks']['gray16']['early_quantization_difference_observed']
assert p['checks']['unused_icc_provenance']['assumption_flag_changes_with_only_unused_resource']
print('All eight baseline findings reproduced')
