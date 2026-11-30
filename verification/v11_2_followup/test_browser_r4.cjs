'use strict';

const assert = require('node:assert/strict');
const child = require('node:child_process');
const crypto = require('node:crypto');
const fs = require('node:fs');
const path = require('node:path');
const { chromium } = require('playwright');

const app = path.resolve(process.argv[2]);
const evidence = path.resolve(process.argv[3]);
const python = path.join(app, 'runtime/python/python.exe');
const timeout = 180_000;
const localLogId = crypto.randomBytes(16).toString('hex');
const logFile = path.join(app, 'state', 'startup_' + localLogId + '.log');
const pages = 12;
const pdfName = 'r4-pages-' + localLogId + '.pdf';
const report = { passed: [], all_pass: false };
fs.mkdirSync(evidence, { recursive: true });

const milliseconds = () => Math.round(performance.now());

function makeFixtures() {
  const fixture = [
    "import sys, pathlib",
    "from pypdf import PdfWriter",
    "from pypdf.generic import NameObject, DecodedStreamObject",
    "from PIL import Image",
    "root=pathlib.Path(sys.argv[1]); n=int(sys.argv[2]); filename=sys.argv[3]",
    "writer=PdfWriter(); writer.add_metadata({'/Title':filename})",
    "for idx in range(n):",
    "    page=writer.add_blank_page(width=360,height=240)",
    "    stream=DecodedStreamObject()",
    "    stream.set_data(f'{(idx+1)/(n+1):.6f} .25 .75 rg 0 0 360 240 re f 0 .65 .1 .1 k {4+idx*7} 30 50 70 re f'.encode('ascii'))",
    "    page[NameObject('/Contents')]=writer._add_object(stream)",
    "with (root/filename).open('wb') as dest: writer.write(dest)",
    "gradient=Image.new('RGB',(641,64))",
    "row=[(x*255//640, (640-x)*145//640+35, 70+abs(320-x)//3) for x in range(641)]",
    "gradient.putdata(row*64); gradient.save(root/'target.png')"
  ].join('\n');
  child.execFileSync(python, ['-c', fixture, evidence, String(pages), pdfName], { timeout });
}

async function until(check, title, deadline = timeout, gap = 75) {
  const start = milliseconds();
  for (;;) {
    const value = await check();
    if (value) return value;
    if (milliseconds() - start > deadline) throw Error('Timed out waiting for ' + title);
    await new Promise(resolve => setTimeout(resolve, gap));
  }
}

function routeIs(response, route, method = 'POST') {
  return new URL(response.url()).pathname === route && response.request().method() === method;
}

async function jobStatus(page, url, job, terminal = true) {
  return until(async () => {
    const response = await page.request.get(url + '/api/job?id=' + encodeURIComponent(job));
    assert.equal(response.status(), 200);
    const row = await response.json();
    if (!terminal && row.status === 'running') return row;
    if (['done', 'cancelled', 'error'].includes(row.status)) {
      if (!terminal) throw Error('Job ' + job + ' ended before the UI could supersede it: ' + row.status);
      return row;
    }
    return null;
  }, 'job ' + job, timeout, terminal ? 60 : 10);
}

async function standalone(page, url, endpoint, options) {
  const payload = { ...options };
  delete payload._cancellable;
  const token = (await (await page.request.get(url + '/api/session')).json()).token;
  const start = await page.request.post(url + endpoint, { data: payload, headers: { 'X-Hardys-Token': token } });
  assert.equal(start.status(), 200);
  const row = await jobStatus(page, url, (await start.json()).job);
  assert.equal(row.status, 'done', JSON.stringify(row));
  return row.result;
}

async function cancelSingle(page, url) {
  await page.locator('#inverseDialogBtn').click();
  const calls = [];
  const observe = response => { if (routeIs(response, '/api/inverse')) calls.push(response); };
  page.on('response', observe);
  try {
    const [first] = await Promise.all([
      page.waitForResponse(response => routeIs(response, '/api/inverse')),
      page.locator('#inverseHex').fill('#0A141E')
    ]);
    const id = await first.json();
    assert(id.job && id.cancel_key);
    await jobStatus(page, url, id.job, false);
    const started = milliseconds();
    const cancelledRequest = page.waitForResponse(response => routeIs(response, '/api/cancel-inverse') &&
      response.request().postDataJSON().job === id.job);
    const finalRequest = page.waitForResponse(response => routeIs(response, '/api/inverse') &&
      response.request().postDataJSON().rgb.join(',') === '210,220,230');
    await page.locator('#inverseHex').fill('#D2DCE6');
    const [cancel, last] = await Promise.all([cancelledRequest, finalRequest]);
    assert.equal(cancel.status(), 200);
    const old = await jobStatus(page, url, id.job);
    assert.equal(old.status, 'cancelled');
    assert.equal(old.result, undefined);
    const cancellationMs = milliseconds() - started;
    await page.waitForFunction(() => !document.querySelector('#inverseResult').hidden &&
      document.querySelector('#inverseTargetValue').textContent.toUpperCase() === '#D2DCE6');
    const finalVisibleMs = milliseconds() - started;
    const shown = await page.evaluate(() => state.inverse);
    assert.deepEqual(shown.target_rgb, [210, 220, 230]);
    assert.equal(calls.length, 2);
    page.off('response', observe);
    const standaloneStart = milliseconds();
    const expected = await standalone(page, url, '/api/inverse', last.request().postDataJSON());
    const standaloneMs = milliseconds() - standaloneStart;
    assert.deepEqual(shown, expected);
    report.passed.push({ flow: 'supersede running single-color inverse', submissions: 2,
      old_terminal: old.status, final_equals_standalone: true, cancel_and_schedule_ms: cancellationMs,
      last_input_to_visible_ms: finalVisibleMs, same_inputs_standalone_api_ms: standaloneMs });
  } finally {
    page.off('response', observe);
  }
}

async function saveDownload(page, selector, destination) {
  const [download] = await Promise.all([page.waitForEvent('download'), page.locator(selector).click()]);
  assert.equal(await download.failure(), null);
  await download.saveAs(destination);
}

function gradientExports() {
  const dir = path.join(app, 'exports');
  return fs.existsSync(dir) ? fs.readdirSync(dir).sort() : [];
}

function pixelHashes(files) {
  const script = [
    'import hashlib, json, sys',
    'from PIL import Image',
    'out={}',
    'for p in json.loads(sys.argv[1]):',
    '    with Image.open(p) as im:',
    '        out[p]=[im.mode, list(im.size), hashlib.sha256(im.tobytes()).hexdigest()]',
    'print(json.dumps(out))'
  ].join('\n');
  return JSON.parse(child.execFileSync(python, ['-c', script, JSON.stringify(files)], { cwd: app, timeout, encoding: 'utf8' }));
}

async function cancelGradient(page, url) {
  await page.locator('#targetImageInput').setInputFiles(path.join(evidence, 'target.png'));
  await page.waitForFunction(() => gradientState.image && !gradientState.uploading);
  const before = gradientExports();
  const [first] = await Promise.all([
    page.waitForResponse(r => routeIs(r, '/api/inverse-gradient')),
    page.locator('#calculateGradient').click()
  ]);
  const id = await first.json();
  assert(id.job && id.cancel_key);
  await jobStatus(page, url, id.job, false);
  const t0 = milliseconds();
  const [cancel] = await Promise.all([
    page.waitForResponse(r => routeIs(r, '/api/cancel-inverse') && r.request().postDataJSON().job === id.job),
    page.locator('#targetImageTool').selectOption('color')
  ]);
  assert.equal(cancel.status(), 200);
  const old = await jobStatus(page, url, id.job);
  assert.equal(old.status, 'cancelled');
  assert.equal(old.result, undefined);
  const cancelledMs = milliseconds() - t0;
  assert.deepEqual(gradientExports(), before);
  assert(await page.locator('#gradientResult').isHidden());
  await page.locator('#targetImageTool').selectOption('auto');
  const finalStart = milliseconds();
  const [last] = await Promise.all([
    page.waitForResponse(r => routeIs(r, '/api/inverse-gradient')),
    page.locator('#calculateGradient').click()
  ]);
  await page.waitForFunction(() => gradientState.result && !gradientState.running && !document.querySelector('#gradientResult').hidden);
  const finalVisibleMs = milliseconds() - finalStart;
  const shown = await page.evaluate(() => gradientState.result);
  const files = [shown.target_preview, shown.two_stop.input_preview, shown.two_stop.predicted_preview];
  if (shown.three_stop) files.push(shown.three_stop.input_preview, shown.three_stop.predicted_preview);
  const digests = pixelHashes(files);
  const standaloneStart = milliseconds();
  const expected = await standalone(page, url, '/api/inverse-gradient', last.request().postDataJSON());
  const standaloneMs = milliseconds() - standaloneStart;
  assert.deepEqual(shown, expected);
  assert.deepEqual(pixelHashes(files), digests);
  await page.locator('#closeInverse').click();
  report.passed.push({ flow: 'supersede running gradient', old_terminal: old.status, old_published_exports: 0,
    cancellation_ms: cancelledMs, last_click_to_visible_ms: finalVisibleMs, same_inputs_standalone_api_ms: standaloneMs,
    final_equals_standalone: true, decoded_pngs: digests });
}

async function pdfStatus(page, url, id) {
  const res = await page.request.get(url + '/api/pdf-status?id=' + encodeURIComponent(id));
  assert.equal(res.status(), 200);
  const record = await res.json();
  assert(!record.progressive.error, record.progressive.error);
  return record;
}

async function progressivePdf(page, url) {
  await page.locator('#viewSelect').selectOption('paper');
  const importStart = milliseconds();
  const [start] = await Promise.all([
    page.waitForResponse(r => routeIs(r, '/api/pdf') && new URL(r.url()).searchParams.get('progressive') === '1'),
    page.locator('#pdfInput').setInputFiles(path.join(evidence, pdfName))
  ]);
  assert.equal(start.status(), 200);
  await page.waitForFunction(n => {
    const shown = document.querySelector('#beforeImage');
    return state.current?.pages?.length === n && state.page === 0 && shown.complete && shown.naturalWidth > 0 &&
      !shown.hidden && shown.getBoundingClientRect().width > 0 && !!state.current.pages[0].source && decodeURIComponent(new URL(shown.src).pathname).endsWith('/' + state.current.pages[0].source);
  }, pages);
  const firstSourceMs = milliseconds() - importStart;
  const id = await page.evaluate(() => state.current.id);
  const initial = await pdfStatus(page, url, id);
  assert.equal(initial.progressive.complete, false);
  assert(!initial.pages[pages-1].source, 'far page should still be pending at first-page display');
  assert((await page.locator('#pdfProgress').textContent()).trim());
  await page.evaluate(() => {
    document.querySelector('#pageSelect').addEventListener('change', () => queueMicrotask(() => {
      window.__r4Pending = {
        save: document.querySelector('#savePng').disabled, open: document.querySelector('#openPng').disabled,
        beforeHidden: document.querySelector('#beforeImage').hidden, afterHidden: document.querySelector('#afterImage').hidden,
        selected: document.querySelector('#pageSelect').value
      };
    }), { once: true });
  });
  const pageChange = milliseconds();
  const selectedSource = page.waitForFunction(n => {
    const image = document.querySelector('#beforeImage');
    const asset = state.current?.pages[n-1]?.source;
    return state.page === n-1 && asset && !image.hidden && image.complete && image.naturalWidth > 0 &&
      image.getBoundingClientRect().width > 0 && decodeURIComponent(new URL(image.src).pathname).endsWith('/' + asset);
  }, pages).then(() => milliseconds() - pageChange);
  const [priority] = await Promise.all([
    page.waitForResponse(r => routeIs(r, '/api/pdf-priority') && r.request().postDataJSON().page === pages),
    page.locator('#pageSelect').selectOption(String(pages - 1))
  ]);
  assert.equal(priority.status(), 200);
  assert.equal(priority.request().postDataJSON().id, id);
  const gate = await page.evaluate(() => window.__r4Pending);
  assert.deepEqual(gate, { save: true, open: true, beforeHidden: true, afterHidden: true, selected: String(pages - 1) });
  const selected = await until(async () => {
    const row = await pdfStatus(page, url, id);
    return row.pages[pages - 1].relative && row;
  }, 'selected far page FOGRA39 proof');
  assert.equal(selected.progressive.complete, false);
  assert(selected.pages.slice(1, -1).some(p => !p.relative), 'last selected proof must finish before all intermediate proofs');
  const selectedSourceMs = await selectedSource;
  const proof = selected.pages[pages - 1].relative;
  await page.waitForFunction(asset => {
    const after = document.querySelector('#afterImage');
    return !after.hidden && after.complete && after.naturalWidth && after.getBoundingClientRect().width > 0 && state.displayOutput?.path === asset &&
      decodeURIComponent(new URL(after.src).pathname).endsWith('/' + asset) && !document.querySelector('#savePng').disabled &&
      !document.querySelector('#openPng').disabled;
  }, proof);
  const selectedProofMs = milliseconds() - pageChange;
  const partial = await pdfStatus(page, url, id);
  assert.equal(partial.progressive.complete, false);
  await page.locator('#viewerZoomIn').click();
  assert.notEqual(await page.locator('#zoomSelect').inputValue(), 'fit');
  await page.locator('#zoomSelect').selectOption('4');
  const stage = page.locator('#afterStage');
  await stage.scrollIntoViewIfNeeded();
  const frame = await stage.boundingBox();
  const scroll = await stage.evaluate(s => ({ left: s.scrollLeft, remaining: s.scrollWidth - s.clientWidth - s.scrollLeft }));
  assert(scroll.left > 32 || scroll.remaining > 32, 'zoomed proof must have room to pan');
  const x = frame.x + frame.width / 2, y = frame.y + frame.height / 2;
  await page.mouse.move(x, y);
  await page.mouse.down();
  await page.mouse.move(x + (scroll.remaining > 32 ? -32 : 32), y, { steps: 3 });
  await page.mouse.up();
  assert.notEqual(await stage.evaluate(s => s.scrollLeft), scroll.left);
  await page.locator('#viewerFit').click();
  assert.equal(await page.locator('#zoomSelect').inputValue(), 'fit');
  const downloaded = path.join(evidence, 'priority-page-proof.png');
  await saveDownload(page, '#savePng', downloaded);
  assert.deepEqual(fs.readFileSync(downloaded), fs.readFileSync(path.join(app, proof)));
  assert.notDeepEqual(fs.readFileSync(path.join(app, selected.pages[0].source)), fs.readFileSync(path.join(app, selected.pages[pages - 1].source)));
  const endOfExport = await pdfStatus(page, url, id);
  assert.equal(endOfExport.progressive.complete, false, 'export must succeed during background processing');
  await page.screenshot({ path: path.join(evidence, 'progressive-page.png') });
  const completed = await until(async () => {
    const row = await pdfStatus(page, url, id);
    return row.progressive.complete && row;
  }, 'all PDF pages');
  const allReadyMs = milliseconds() - importStart;
  assert.equal(completed.progressive.ready_pages, pages);
  assert(completed.pages.every(p => p.source && p.relative && p.TAC300));
  assert.equal(await page.locator('#pageSelect').inputValue(), String(pages - 1));
  report.passed.push({ flow: 'real progressive multi-page PDF', page_count: pages, initial_ready: initial.progressive.ready_pages,
    selected_page: pages, ready_at_selected_proof: selected.progressive.ready_pages, ready_at_export: endOfExport.progressive.ready_pages,
    initial_file_to_visible_source_ms: firstSourceMs, selection_to_visible_source_ms: selectedSourceMs, selection_to_visible_proof_ms: selectedProofMs,
    file_to_all_pages_complete_ms: allReadyMs, first_source_to_all_pages_ms: allReadyMs - firstSourceMs,
    completed_ready: completed.progressive.ready_pages, gated_old_images_and_export: true, zoom_pan_fit: true, exported_exact_proof: true });
  return id;
}

async function localPerformance(page, url, id) {
  const calibration = await page.evaluate(() => JSON.stringify(state.calibration));
  await page.locator('#openPerformance').click();
  const [start] = await Promise.all([
    page.waitForResponse(r => r.request().method() === 'POST' && new URL(r.url()).pathname.startsWith('/api/performance')),
    page.locator('#runPerformance').click()
  ]);
  assert.equal(start.status(), 200);
  await page.waitForFunction(() => document.querySelector('#performanceStatus').textContent.includes('점검 완료'));
  assert((await page.locator('#performanceRows tr').count()) === 6);
  const res = await page.request.get(url + '/api/performance/latest');
  assert.equal(res.status(), 200);
  const result = (await res.json()).report;
  for (const key of ['case7_pdf_import','cold_preview','warm_preview','strength_change','png_copy','gradient_inverse']) {
    const measurement = result.measurements[key];
    assert(Number.isFinite(measurement.elapsed_seconds) && measurement.elapsed_seconds > 0, key + ' elapsed time');
    assert(Number.isFinite(measurement.cpu_seconds) && measurement.cpu_seconds >= 0, key + ' CPU time');
  }
  assert(Number.isFinite(result.peak_working_set_mib) && result.peak_working_set_mib > 0);
  assert(result.revision && result.input && result.report_file);
  const downloaded = path.join(evidence, 'local-performance.json');
  await saveDownload(page, '#savePerformance', downloaded);
  assert.deepEqual(JSON.parse(fs.readFileSync(downloaded, 'utf8')), result);
  assert.equal(await page.evaluate(() => JSON.stringify(state.calibration)), calibration);
  assert.equal(await page.evaluate(() => state.current.id), id);
  assert.equal(path.posix.dirname(result.report_file), 'state/performance');
  assert.deepEqual(JSON.parse(fs.readFileSync(path.join(app, result.report_file), 'utf8')), result);
  await page.screenshot({ path: path.join(evidence, 'performance-dialog.png') });
  await page.reload();
  await page.waitForFunction(() => state.current && !state.busy);
  await page.locator('#openPerformance').click();
  await page.waitForFunction(() => document.querySelectorAll('#performanceRows tr').length === 6 &&
    !document.querySelector('#savePerformance').disabled);
  report.passed.push({ flow: 'local performance button, persisted measurements, export and reopen',
    measurements: result.measurements, peak_working_set_mib: result.peak_working_set_mib, revision: result.revision });
}

let server, browser, serverOutput = '';
async function main() {
  makeFixtures();
  server = child.spawn(python, [path.join(app, 'background_server.py'), '--no-open', '--port', '0', '--startup-id', localLogId], {
    cwd: app, env: { ...process.env, PYTHONDONTWRITEBYTECODE: '1' }
  });
  server.stdout.on('data', b => { serverOutput += b; });
  server.stderr.on('data', b => { serverOutput += b; });
  const url = await until(() => {
    if (server.exitCode !== null) throw Error('Bundled server exited: ' + server.exitCode + '\n' + serverOutput);
    if (!fs.existsSync(logFile)) return false;
    return fs.readFileSync(logFile, 'utf8').match(/LOCAL_URL (http:\/\/[^\s]+)/)?.[1];
  }, 'bundled Windows HTTP server');
  browser = await chromium.launch({ headless: true });
  const page = await browser.newPage({ viewport: { width: 1500, height: 1000 }, acceptDownloads: true });
  page.setDefaultTimeout(timeout);
  // Exercise the application's browser-download fallback without invoking an OS file dialog in headless CI.
  await page.addInitScript(() => {
    for (let o = window; o; o = Object.getPrototypeOf(o)) {
      if (Object.hasOwn(o, 'showSaveFilePicker')) delete o.showSaveFilePicker;
    }
  });
  const scriptErrors = [];
  page.on('pageerror', e => scriptErrors.push(String(e)));
  await page.goto(url);
  await page.waitForFunction(() => state.preview && !state.busy);
  await cancelSingle(page, url);
  await cancelGradient(page, url);
  const id = await progressivePdf(page, url);
  await localPerformance(page, url, id);
  assert.deepEqual(scriptErrors, []);
  report.all_pass = true;
}
main().catch(err => {
  report.error = err.stack || String(err);
  process.exitCode = 1;
}).finally(async () => {
  try { if (browser) await browser.close(); }
  finally {
    if (server) server.kill();
    fs.writeFileSync(path.join(evidence, 'server.log'), serverOutput);
    fs.writeFileSync(path.join(evidence, 'browser-r4.json'), JSON.stringify(report, null, 2));
    console.log(JSON.stringify(report, null, 2));
  }
});
