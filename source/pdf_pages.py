"""Progressive PDF rendering on the application's existing serial worker."""
import copy
import json
import os
import re
import shutil
from pathlib import Path
import tempfile
import threading

import proof_pdf

PROOF = ('relative', 'paper', 'TAC300', 'ink')
STAGES = (('source',), PROOF)


def filename(page, role):
    return f"page_{page:02d}_{role}.{'json' if role == 'ink' else 'png'}"


def fingerprint(path):
    stat = path.stat()
    return stat.st_dev, stat.st_ino, stat.st_size, stat.st_mtime_ns, stat.st_ctime_ns


def lock_scratch(stream):
    stream.seek(0)
    if os.name == 'nt':
        import msvcrt
        msvcrt.locking(stream.fileno(), msvcrt.LK_NBLCK, 1)
    else:
        import fcntl
        fcntl.flock(stream.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)


def reap_interrupted(state):
    # The OS releases this file lock on process exit, including forced exits.
    # Only discard private scratch owned by this renderer and never a live job.
    for old in state.glob('hardys_pdf_stage_*'):
        try:
            with (old/'.worker-lock').open('r+b') as marker:
                if not os.fstat(marker.fileno()).st_size:
                    continue
                lock_scratch(marker)
        except OSError:
            continue
        shutil.rmtree(old, ignore_errors=True)


class Document:
    def __init__(self, base, pdf, sha, name, inspect_spaces, save):
        self.pdf = pdf
        self.save = save
        self.initial = fingerprint(pdf)
        state = base/'state'
        reap_interrupted(state)
        self.temp = tempfile.TemporaryDirectory(prefix='hardys_pdf_stage_', dir=state)
        self.marker = None
        try:
            self.work = Path(self.temp.name)
            self.marker = (self.work/'.worker-lock').open('xb+')
            lock_scratch(self.marker)
            self.marker.write(b'1')
            self.marker.flush()
            self.plan = proof_pdf.prepare_render(pdf, self.work, inspect_spaces=inspect_spaces)
            info = self.plan.info
            if info['source_sha256'] != sha or fingerprint(pdf) != self.initial:
                raise ValueError('PDF 원본이 변경되었습니다. 다시 열어 주세요.')
            count = info['pages']
            self.identity = {k: info[k] for k in ('source_sha256', 'render_revision', 'profile_sha256', 'dpi', 'pages')}
            self.directory = base/'renders'/('paged_'+sha[:20]+'_'+info['render_revision'])
            self.directory.mkdir(parents=True, exist_ok=True)
            self.prefix = self.directory.relative_to(base).as_posix()
            self.receipt = self.directory/'page_checksums.json'
            self.partial = self.directory/'partial_record.json'
            self.final = self.directory/'record.json'
            self.checks = [{} for _ in range(count)]
            self.record = {k: info[k] for k in ('source_sha256', 'profile', 'pipeline', 'render_revision',
                           'source_profile_description', 'source_profile_note', 'warnings', 'input_unchanged',
                           'source_discovered_object_icc_profiles', 'source_object_icc_profiles',
                           'source_object_icc_usage_scope', 'source_object_icc_usage_complete')}
            self.record.update(id='pdf_'+sha[:16], name=name, source=name, kind='pdf', page_count=count,
                               pages=[{} for _ in range(count)], color_spaces=self.plan.color_spaces,
                               embedded_profile=not info['source_profile_assumed'],
                               progressive=dict(complete=False, ready_pages=0, active_page=None, error=None))
            self.priority = 1
            self.restore()
        except BaseException:
            self.close()
            raise

    def close(self):
        self.plan = None
        if self.marker is not None:
            self.marker.close()
        self.temp.cleanup()

    def restore(self):
        try:
            saved = json.loads(self.receipt.read_text(encoding='utf8'))
            cached = saved['checksums'] if saved['identity'] == self.identity else []
            if not isinstance(cached, list) or len(cached) != len(self.checks):
                cached = []
        except (OSError, ValueError, KeyError, TypeError):
            cached = []
        for page, hashes in enumerate(cached, 1):
            if not isinstance(hashes, dict):
                continue
            for roles in STAGES:
                try:
                    valid = all(hashes[role] == proof_pdf.digest(self.directory/filename(page, role)) for role in roles)
                except (OSError, KeyError):
                    valid = False
                if not valid:
                    break
                for role in roles:
                    self.checks[page-1][role] = hashes[role]
                self.expose(self.record, page, roles)
        if self.record['progressive']['ready_pages'] != self.record['page_count']:
            self.final.unlink(missing_ok=True)
            self.save(self.partial, self.record)

    @staticmethod
    def expose(record, page, roles):
        record['pages'][page-1].update({role: self.prefix+'/'+filename(page, role) for role in roles if role != 'ink'})
        if roles == PROOF:
            record['progressive']['ready_pages'] += 1

    def pending(self):
        pages = self.record['pages']
        preferred = self.priority
        if 'TAC300' not in pages[preferred-1]:
            return preferred
        return next((n for n, item in enumerate(pages, 1) if 'TAC300' not in item), None)

    def render_stage(self, page, roles):
        if fingerprint(self.pdf) != self.initial:
            raise RuntimeError('PDF 원본이 변경되었습니다. 다시 열어 주세요.')
        method = self.plan.source_page if roles == ('source',) else self.plan.proof_page
        method(page, self.work)
        if fingerprint(self.pdf) != self.initial:
            raise RuntimeError('PDF 원본이 변경되었습니다. 다시 열어 주세요.')
        names = [filename(page, role) for role in roles]
        hashes = {role: proof_pdf.digest(self.work/name) for role, name in zip(roles, names)}
        log = f"page_{page:02d}_{'source' if roles == ('source',) else 'CMYK'}_render.log"
        for name in [*names, log]:
            os.replace(self.work/name, self.directory/name)
        self.checks[page-1].update(hashes)
        self.save(self.receipt, {'identity': self.identity, 'checksums': self.checks})

    def finish(self):
        proof_pdf.finish_render(self.pdf, self.work, self.plan.info)
        for name in ('sRGB.icc', 'source_output_intent.icc', 'preview_info.json', 'RESULT.html'):
            if (self.work/name).is_file():
                os.replace(self.work/name, self.directory/name)
        completed = copy.deepcopy(self.record)
        completed['progressive'].update(complete=True, active_page=None)
        self.save(self.final, completed)
        self.partial.unlink(missing_ok=True)
        return completed


class ProgressivePDF:
    def __init__(self, get_base, submit, inspect_spaces, save):
        self.get_base = get_base
        self.submit = submit
        self.inspect_spaces = inspect_spaces
        self.save = save
        self.lock = threading.Lock()
        self.open_lock = threading.Lock()
        self.docs = {}

    def key(self, identifier):
        return Path(self.get_base()).resolve(), identifier

    def open(self, pdf, sha, name):
        key = self.key('pdf_'+sha[:16])
        with self.open_lock:
            with self.lock:
                previous = self.docs.get(key)
                if previous and previous.plan is not None:
                    if previous.record['source_sha256'] != sha:
                        raise ValueError('PDF 식별자가 충돌했습니다.')
                    return copy.deepcopy(previous.record)
            doc = Document(key[0], Path(pdf), sha, name, self.inspect_spaces, self.save)
            try:
                if doc.pending() is None:
                    doc.record = doc.finish()
                    doc.close()
                with self.lock:
                    self.docs[key] = doc
                    # Only live documents need a worker. Historical records live on disk.
                    finished = [k for k, v in self.docs.items() if v.plan is None and k != key]
                    for old in finished[:-31]:
                        del self.docs[old]
                if doc.plan is not None:
                    self.schedule(doc)
                return self.status(key[1])
            except BaseException:
                doc.close()
                raise

    def schedule(self, doc):
        try:
            self.submit(lambda: self.step(doc))
        except Exception as exc:
            self.fail(doc, exc)

    def fail(self, doc, exc):
        with self.lock:
            doc.record['progressive'].update(active_page=None, error=str(exc) or type(exc).__name__)
            snapshot = copy.deepcopy(doc.record)
        try:
            doc.save(doc.partial, snapshot)
        finally:
            doc.close()

    def step(self, doc):
        # Requeue after one source or separation pass. A newly selected page
        # and interactive preview jobs get the worker at the next boundary.
        with self.lock:
            page = doc.pending()
            roles = PROOF if 'source' in doc.record['pages'][page-1] else ('source',)
            doc.record['progressive']['active_page'] = page
        try:
            doc.render_stage(page, roles)
            with self.lock:
                snapshot = copy.deepcopy(doc.record)
            doc.expose(snapshot, page, roles)
            snapshot['progressive']['active_page'] = None
            # An anchor can be saved as soon as status exposes this source.
            # Publish its durable provenance before making it visible to HTTP.
            doc.save(doc.partial, snapshot)
            with self.lock:
                doc.record = snapshot
            if snapshot['progressive']['ready_pages'] < snapshot['page_count']:
                self.schedule(doc)
            else:
                complete = doc.finish()
                with self.lock:
                    doc.record = complete
                doc.close()
        except Exception as exc:
            self.fail(doc, exc)

    def status(self, identifier):
        with self.lock:
            doc = self.docs.get(self.key(identifier))
            if doc is not None:
                return copy.deepcopy(doc.record)
        if isinstance(identifier, str) and re.fullmatch(r'pdf_[0-9a-f]{16}', identifier):
            base = self.key(identifier)[0]
            for path in (base/'renders').glob(f'paged_{identifier[4:]}*_{proof_pdf.REVISION}/record.json'):
                try:
                    record = json.loads(path.read_text(encoding='utf8'))
                    if (record['id'] == identifier and record['render_revision'] == proof_pdf.REVISION
                            and record['progressive']['complete']):
                        return record
                except (OSError, ValueError, KeyError, TypeError):
                    continue
        raise ValueError('PDF 작업이 없습니다. PDF를 다시 열어 주세요.')

    def prioritize(self, identifier, page):
        with self.lock:
            doc = self.docs.get(self.key(identifier))
            if doc is not None:
                if type(page) is not int or not 1 <= page <= doc.record['page_count']:
                    raise ValueError('PDF 페이지를 확인해 주세요.')
                doc.priority = page
                return copy.deepcopy(doc.record)
        record = self.status(identifier)
        if type(page) is not int or not 1 <= page <= record['page_count']:
            raise ValueError('PDF 페이지를 확인해 주세요.')
        return record

    def records(self):
        base = Path(self.get_base()).resolve()
        with self.lock:
            return [copy.deepcopy(doc.record) for (root, _), doc in self.docs.items() if root == base
                    and not doc.record['progressive']['complete']]
