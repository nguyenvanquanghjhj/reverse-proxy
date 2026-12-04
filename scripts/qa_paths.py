"""Output locations for isolated QA; application data stays protected."""
import hashlib
import json
import os
import atexit
from pathlib import Path
import shutil
import stat

ROOT = Path(__file__).resolve().parents[1]
_output_locks = []


def evidence_path(value):
    original = Path(value).absolute()
    # Reject linked ancestors before resolve() erases their identity.
    for parent in (original, *original.parents):
        try:
            info = parent.lstat()
        except FileNotFoundError:
            continue
        if stat.S_ISLNK(info.st_mode) or getattr(info, 'st_file_attributes', 0) & 0x400:
            raise ValueError('QA output cannot traverse a link')
    path = original.resolve()
    allowed = (ROOT / 'target/test-results', ROOT / 'target/benchmark-results')
    if path == ROOT or ROOT in path.parents:
        if not any(path == parent or parent in path.parents for parent in allowed):
            raise ValueError('QA output must be in target/test-results or target/benchmark-results')
    return path


def new_evidence_path(label):
    if not label or any(c not in 'abcdefghijklmnopqrstuvwxyz0123456789-' for c in label):
        raise ValueError('Result label must contain lowercase letters, digits or hyphens')
    parent = Path(os.environ.get('PBL4_RESULTS_DIR', str(ROOT / 'target/test-results/latest')))
    if not parent.is_absolute():
        raise ValueError('PBL4_RESULTS_DIR must be absolute')
    return evidence_path(parent / label)


def prepare_results(value, label, *, benchmark=False):
    """Reuse a bounded default output; explicit output paths are never cleared."""
    if not label or any(c not in 'abcdefghijklmnopqrstuvwxyz0123456789-' for c in label):
        raise ValueError('Invalid result label')
    if value is not None:
        return evidence_path(value)
    if not benchmark and 'PBL4_RESULTS_DIR' in os.environ:
        return new_evidence_path(label)
    group = 'benchmark-results' if benchmark else 'test-results'
    path = evidence_path(ROOT / 'target' / group / 'latest' / label)
    lock_path = evidence_path(path.parent / ('.' + label + '.lock'))
    path.parent.mkdir(parents=True, exist_ok=True)
    handle = lock_path.open('a+b')
    try:
        if handle.seek(0, os.SEEK_END) == 0:
            handle.write(b'\0'); handle.flush()
        handle.seek(0)
        if os.name == 'nt':
            import msvcrt
            msvcrt.locking(handle.fileno(), msvcrt.LK_NBLCK, 1)
        else:
            import fcntl
            fcntl.flock(handle.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        if path.exists():
            if not path.is_dir():
                raise ValueError('Default result location is not a directory')
            pending = [path]
            while pending:
                entry = pending.pop()
                info = entry.lstat()
                if stat.S_ISLNK(info.st_mode) or getattr(info, 'st_file_attributes', 0) & 0x400:
                    raise ValueError('Refusing linked result cleanup path')
                if stat.S_ISDIR(info.st_mode):
                    pending.extend(entry.iterdir())
            shutil.rmtree(path)
    except BaseException:
        handle.close()
        raise
    _output_locks.append(handle)
    atexit.register(handle.close)
    return path


def release_generated_inputs(directory, artifacts, recipe):
    """Release only new-run temporary inputs after writers stop; keep the receipt.

    artifacts maps relative paths to the bytes/SHA recorded by their generator.
    Validate the whole plan before removing any entry. Evidence, DBs and shared
    files are never discovered/deleted recursively by this function.
    """
    original = Path(directory).absolute()
    if original.is_symlink() or getattr(original.lstat(), 'st_file_attributes', 0) & 0x400:
        raise ValueError('Refusing linked fixture root')
    root = evidence_path(original)
    plan = []
    for relative, expected in artifacts.items():
        relative = Path(relative)
        if relative.is_absolute() or '..' in relative.parts:
            raise ValueError('Fixture path escapes its run directory')
        path = root / relative
        cursor = path
        while cursor != root:
            info = cursor.lstat()
            if stat.S_ISLNK(info.st_mode) or getattr(info, 'st_file_attributes', 0) & 0x400:
                raise ValueError('Refusing linked fixture input')
            cursor = cursor.parent
        info = path.stat()
        if not stat.S_ISREG(info.st_mode):
            raise ValueError('Fixture input must be a regular file')
        with path.open('rb') as stream:
            digest = hashlib.file_digest(stream, 'sha256').hexdigest()
        if info.st_size != expected['bytes'] or digest != expected['sha256']:
            raise ValueError('Fixture changed; retaining every input')
        plan.append({'path': relative.as_posix(), 'bytes': info.st_size, 'sha256': digest,
                     'inode': info.st_ino, 'mtime_ns': info.st_mtime_ns})
    receipt = {'status': 'validated', 'recipe': recipe, 'files': plan, 'removed_logical_bytes': 0}
    target = root / 'fixture-inputs.json'
    if target.exists():
        raise ValueError('Fixture cleanup receipt already exists')
    target.write_text(json.dumps(receipt, indent=2) + '\n', encoding='utf-8')
    for item in plan:
        path = root / item['path']; info = path.lstat()
        if info.st_ino != item['inode'] or info.st_size != item['bytes'] or info.st_mtime_ns != item['mtime_ns']:
            raise ValueError('Fixture identity changed during release')
        path.unlink()
        receipt['removed_logical_bytes'] += item['bytes']
    receipt['status'] = 'removed'
    target.write_text(json.dumps(receipt, indent=2) + '\n', encoding='utf-8')
    return receipt
