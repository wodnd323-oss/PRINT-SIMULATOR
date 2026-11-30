'use strict';
(() => {
  const dialog = $('performanceDialog');
  const status = $('performanceStatus');
  const run = $('runPerformance');
  const labels = {
    case7_pdf_import: '케이스7 PDF 전체 프루프 생성 완료',
    cold_preview: '첫 미리보기 · 강도 100%',
    warm_preview: '같은 미리보기 다시 열기',
    strength_change: '보정 강도 100% → 65%',
    png_copy: '예상 PNG 파일 복사',
    gradient_inverse: '256×48 그라데이션 역산',
  };
  let last = null;
  let running = false;
  let sequence = 0;
  const seconds = value => value < .1 ? (value * 1000).toFixed(1) + 'ms' : value.toFixed(2) + '초';

  function display(report) {
    last = report;
    const rows = $('performanceRows');
    rows.replaceChildren();
    for (const [key, label] of Object.entries(labels)) {
      const sample = report.measurements[key];
      const row = rows.insertRow();
      row.insertCell().textContent = label;
      row.insertCell().textContent = seconds(sample.elapsed_seconds);
    }
    const first = report.measurements.cold_preview.components_seconds;
    $('performanceSummary').textContent = new Date(report.completed_at).toLocaleString('ko-KR')
      + ' · ' + report.revision + ' · 최대 메모리 ' + report.peak_working_set_mib.toFixed(1) + 'MiB';
    $('performanceDetail').textContent = '첫 미리보기의 세부 시간: 원본 읽기·ICC 변환 '
      + seconds(first.decode_and_profile) + ', 사진 보정 ' + seconds(first.photo_model)
      + ', 범위·통계 ' + seconds(first.support_overlay + first.support_statistics)
      + ', PNG 압축·저장 ' + seconds(first.encode_and_write_png) + '.';
    $('performanceResults').hidden = false;
  }
  $('openPerformance').onclick = async () => {
    dialog.showModal();
    if (running) return;
    const current = ++sequence;
    try {
      const latest = await request('/api/performance/latest');
      if (current !== sequence) return;
      if (latest.report) { display(latest.report); status.textContent = '마지막 점검 결과'; }
      else status.textContent = '아직 저장된 점검 결과가 없습니다.';
    } catch (err) { if (current === sequence) status.textContent = err.message; }
  };
  $('closePerformance').onclick = () => dialog.close();
  run.onclick = async () => {
    if (running) return;
    ++sequence;
    running = true;
    run.disabled = true;
    status.textContent = '점검을 요청했습니다. 처리 순서가 되면 이 PC에서 측정합니다…';
    try {
      const {job} = await request('/api/performance', {payload:{}});
      const result = await waitJob(job);
      display(result.report);
      status.textContent = '점검 완료';
    } catch (err) { status.textContent = '점검을 완료하지 못했습니다. ' + err.message; }
    finally { running = false; run.disabled = false; }
  };
  $('savePerformance').onclick = () => {
    if (!last) return;
    const uri = URL.createObjectURL(new Blob([JSON.stringify(last, null, 2)], {type:'application/json'}));
    const link = document.createElement('a');
    link.href = uri;
    link.download = last.report_file.split('/').pop();
    link.click();
    setTimeout(() => URL.revokeObjectURL(uri), 30000);
  };
})();
