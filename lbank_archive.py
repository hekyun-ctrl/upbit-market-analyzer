"""Lossless archival of closed daily depth research. Never touch live DBs."""
import datetime as dt
import gzip
import hashlib
import logging
import os
from pathlib import Path
import re
import shutil
import tempfile
import time

LOG = logging.getLogger("lbank_archive")
MIB = 1024**2


def digest(stream):
    h = hashlib.sha256()
    for block in iter(lambda: stream.read(262144), b''):
        h.update(block)
    return h.digest()


def free(path):
    return shutil.disk_usage(path).free


def sync_dir(directory):
    fd = os.open(directory, os.O_RDONLY | os.O_DIRECTORY)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


def archive(src):
    dst = src.with_suffix('.jsonl.gz')
    original = src.lstat()
    if src.is_symlink() or not src.is_file() or original.st_nlink != 1 or not original.st_size:
        return 0
    if not dst.exists():
        if free(src.parent) < 8*MIB + original.st_size*2:
            return 0
        with tempfile.NamedTemporaryFile(dir=src.parent, prefix='.depth-') as tmp:
            with src.open('rb') as data, gzip.GzipFile(filename='',fileobj=tmp,mode='wb',compresslevel=5) as out:
                shutil.copyfileobj(data,out,262144)
            tmp.flush()
            os.fsync(tmp.fileno())
            if tmp.tell() >= original.st_size:
                return 0
            tmp.seek(0)
            with gzip.GzipFile(fileobj=tmp,mode='rb') as check, src.open('rb') as data:
                if digest(check) != digest(data):
                    return 0
            os.link(tmp.name,dst)
        sync_dir(src.parent)
    if dst.is_symlink() or not dst.is_file():
        return 0
    with gzip.open(dst,'rb') as check, src.open('rb') as data:
        if digest(check) != digest(data):
            LOG.warning('DEPTH_ARCHIVE_CONFLICT day=%s',src.stem)
            return 0
    current = src.lstat()
    if (current.st_ino,current.st_size,current.st_mtime_ns) != (original.st_ino,original.st_size,original.st_mtime_ns):
        return 0
    saved = original.st_size-dst.stat().st_size
    if saved <= 0:
        return 0
    sync_dir(src.parent)
    src.unlink()
    sync_dir(src.parent)
    return saved


def sweep(directory):
    root = Path(directory)
    if not root.is_dir() or root.is_symlink():
        return
    cutoff = (dt.datetime.now(dt.timezone.utc).date()-dt.timedelta(days=1)).isoformat()
    files = sorted(p for p in root.glob('orderbook_*.jsonl')
                   if re.fullmatch(r'orderbook_\d{4}-\d{2}-\d{2}\.jsonl',p.name)
                   and p.stem[10:] < cutoff)
    before=free(root)
    LOG.info('DEPTH_ARCHIVE_START files=%d bytes=%d free=%d',len(files),sum(p.lstat().st_size for p in files),before)
    count=saved=0
    for p in files:
        try:
            delta=archive(p)
            if delta:
                count+=1
                saved+=delta
        except (OSError,EOFError) as exc:
            LOG.warning('DEPTH_ARCHIVE_SKIP error=%s',type(exc).__name__)
    LOG.info('DEPTH_ARCHIVE_DONE verified=%d saved=%d free=%d',count,saved,free(root))
    if free(root)<80*MIB:
        large=sorted(((p.stat().st_size,p.name) for p in root.parent.iterdir()
                      if p.is_file() and not p.is_symlink() and p.stat().st_size>MIB),reverse=True)
        LOG.info('STORAGE_LARGEST bytes_and_names=%s',large[:12])


def run(directory):
    while True:
        try:
            sweep(directory)
        except Exception:
            LOG.exception('DEPTH_ARCHIVE_FAILED')
        time.sleep(6*3600)
