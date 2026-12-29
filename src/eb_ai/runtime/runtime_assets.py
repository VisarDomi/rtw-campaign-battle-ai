"""Materialize the pinned runtime manifest once as reusable read-only input.

Pressure-vessel runtime.c v0.20261007.0 forces copying when usr-mtree is
present, even with --no-copy-runtime. A fully expanded, independently verified
files/ tree can instead use its supported non-mutable runtime path. This never
changes the installed runtime, game files, or a running session.
"""
import gzip
import hashlib
import json
import os
from pathlib import Path, PurePosixPath
import re
import shutil
import stat
import time
import uuid

from eb_ai.storage.receipt import atomic_json


def digest(path):
    with path.open('rb') as stream:
        return hashlib.file_digest(stream, 'sha256').hexdigest()


def entries(data):
    def decode(value):
        value=re.sub(r'\\([0-7]{3})',lambda m:chr(int(m[1],8)),value)
        if '\\' in value:raise ValueError('Unsupported manifest escape')
        return value
    result=[];seen=set()
    for line in gzip.decompress(data).decode().splitlines():
        if not line or line.startswith('#'):continue
        words=line.split();name=decode(words[0]);path=PurePosixPath(name)
        if path.is_absolute() or '..' in path.parts or str(path) in seen:raise ValueError('Unqualified or duplicate manifest path')
        seen.add(str(path));fields=dict(word.split('=',1) for word in words[1:])
        if set(fields)-{'type','mode','size','time','sha256','link','contents'}:raise ValueError('Unknown manifest fields')
        if fields['type'] not in ('dir','file','link'):raise ValueError('Unqualified manifest node')
        result.append((str(path),{key:decode(value) for key,value in fields.items()}))
    return result


def prepare(source, output, *, resume=None):
    source=source.resolve();output=output.absolute();manifest=source/'usr-mtree.txt.gz'
    data=manifest.read_bytes();parsed=entries(data)
    if output.exists():raise RuntimeError('Published runtime already exists; verify and reuse it rather than overwrite')
    stage=output.with_name(output.name+'.building-'+uuid.uuid4().hex) if resume is None else resume.absolute()
    if stage.parent!=output.parent or not re.fullmatch(re.escape(output.name)+r'\.building-[0-9a-f]{32}',stage.name):
        raise ValueError('Resume must identify this exact unpublished output staging tree')
    if resume is None:stage.mkdir(parents=True,exist_ok=False)
    elif not stage.is_dir() or stage.is_symlink():raise ValueError('Explicit staging tree is unavailable')
    preparation={'source':str(source),'source_manifest_sha256':hashlib.sha256(data).hexdigest()}
    if (stage/'preparation.json').exists():
        if json.loads((stage/'preparation.json').read_text())!=preparation:raise RuntimeError('Unpublished preparation source differs')
    else:atomic_json(stage/'preparation.json',preparation)
    files=stage/'files';files.mkdir(exist_ok=resume is not None)
    began=time.monotonic();records={};total=0
    for name, item in parsed:
        target=files/name;kind=item['type']
        # Every directory ancestor must be a previously declared directory;
        # symlink nodes must never redirect materialization outside this tree.
        parent=target.parent
        while parent!=files.parent:
            if parent.is_symlink():raise ValueError('Manifest ancestor is a symlink')
            if parent==files:break
            parent=parent.parent
        if kind=='dir':target.mkdir(exist_ok=True);target.chmod(0o755)
        elif kind=='link':
            if resume is not None and target.is_symlink():
                if os.readlink(target)!=item['link']:raise RuntimeError('Existing staging link differs from the source manifest')
            else:target.symlink_to(item['link'])
        else:
            size=int(item['size']);content=PurePosixPath(item.get('contents',name))
            if content.is_absolute() or '..' in content.parts:raise ValueError('Unqualified manifest content path')
            origin=source/'files'/str(content)
            retained=False
            if resume is not None and target.exists():
                if target.is_symlink() or not target.is_file():raise RuntimeError('Existing staging node is not the expected regular file')
                retained=target.stat().st_size==size and digest(target)==item.get('sha256',hashlib.sha256(b'').hexdigest())
                if not retained:target.unlink()
            if retained:pass
            elif size==0 and not item.get('sha256'):target.touch(exist_ok=False)
            else:
                if origin.is_symlink() or not origin.is_file():raise RuntimeError('Manifest source file is unavailable')
                with origin.open('rb') as reader,target.open('xb') as writer:
                    shutil.copyfileobj(reader,writer,1024*1024);writer.flush();os.fsync(writer.fileno())
            target.chmod(int(item['mode'],8));actual=digest(target)
            if target.stat().st_size!=size or (item.get('sha256') and actual!=item['sha256']):raise RuntimeError('Materialized runtime byte parity failed')
            with target.open('rb') as stream:os.fsync(stream.fileno())
            records[name]={'size':size,'sha256':actual,'mtime_ns':target.stat().st_mtime_ns,'mode':target.stat().st_mode&0o777}
            total+=size
    # Verify every directory/link again after all writes, independently of
    # creation order. The recognized usr-mtree filenames are intentionally not
    # installed: this tree already contains their complete verified result.
    links={}
    for name,item in parsed:
        target=files/name
        if item['type']=='link':
            if not target.is_symlink() or os.readlink(target)!=item['link']:raise RuntimeError('Runtime symlink parity failed')
            links[name]=item['link']
        elif item['type']=='dir' and (not target.is_dir() or target.is_symlink()):raise RuntimeError('Runtime directory parity failed')
    if not (files/'.ref').exists():(files/'.ref').touch(exist_ok=False)
    if (source/'metadata').exists():shutil.copy2(source/'metadata',stage/'metadata')
    receipt={'v':1,'source':str(source),'source_manifest_sha256':hashlib.sha256(data).hexdigest(),
        'source_runtime_modified':False,'regular_files':records,'links':links,
        'directories':[name for name,item in parsed if item['type']=='dir'],
        'explicitly_resumed_unpublished_stage':resume is not None,
        'manifest_entries':len(parsed),'regular_file_bytes':total,'prepare_seconds':time.monotonic()-began,
        'visibility':'Shared read-only runtime assets; per-invocation writable overrides/lease/var remain private',
        'upstream_source':'https://gitlab.steamos.cloud/steamrt/steam-runtime-tools/-/blob/v0.20261007.0/pressure-vessel/runtime.c'}
    atomic_json(stage/'runtime-assets.json',receipt)
    for root,_,__ in os.walk(stage,topdown=False,followlinks=False):
        descriptor=os.open(root,os.O_RDONLY|os.O_DIRECTORY)
        try:os.fsync(descriptor)
        finally:os.close(descriptor)
    os.rename(stage,output)
    descriptor=os.open(output.parent,os.O_RDONLY|os.O_DIRECTORY)
    try:os.fsync(descriptor)
    finally:os.close(descriptor)
    return receipt


def verify(output):
    receipt=json.loads((output/'runtime-assets.json').read_text())
    if receipt['v']!=1 or digest(Path(receipt['source'])/'usr-mtree.txt.gz')!=receipt['source_manifest_sha256']:
        raise RuntimeError('Materialized runtime source manifest changed')
    for name, expected in receipt['regular_files'].items():
        path=output/'files'/name;info=path.lstat()
        if not stat.S_ISREG(info.st_mode) or (info.st_size,info.st_mtime_ns,info.st_mode&0o777)!=(expected['size'],expected['mtime_ns'],expected['mode']):
            raise RuntimeError('Published runtime file changed: '+name)
    for name,target in receipt['links'].items():
        if os.readlink(output/'files'/name)!=target:raise RuntimeError('Published runtime link changed')
    for name in receipt['directories']:
        path=output/'files'/name
        if not path.is_dir() or path.is_symlink():raise RuntimeError('Published runtime directory changed')
    actual={str(p.relative_to(output/'files')) for p in (output/'files').rglob('*')}
    expected=set(receipt['regular_files'])|set(receipt['links'])|set(receipt['directories'])|{'.ref'}
    expected.discard('.')
    if actual!=expected:raise RuntimeError('Published runtime tree membership changed')
    return receipt


def prepare_mountpoints(source, output):
    """Add only stock host-provider mount destinations to a verified tree.

    The non-mutable runtime cannot create these below its read-only /usr.
    Existing runtime files remain byte-identical; the entire asset pool must
    be mounted read-only, with only the chosen lease replaced privately.
    """
    source=source.resolve();output=output.absolute();receipt=verify(source)
    if output.exists():raise RuntimeError('Structural runtime version already published')
    stage=output.with_name(output.name+'.building-'+uuid.uuid4().hex);stage.mkdir()
    files=stage/'files';files.mkdir()
    for name in sorted(receipt['directories'],key=lambda n:len(Path(n).parts)):
        (files/name).mkdir(exist_ok=True)
    for name in receipt['regular_files']:os.link(source/'files'/name,files/name)
    for name,target in receipt['links'].items():(files/name).symlink_to(target)
    for name in ('share/nvidia','share/defaults','share/defaults/etc'):
        path=files/name
        if not path.exists():path.mkdir();receipt['directories'].append(name)
    path=files/'sbin/ldconfig.real';path.touch(exist_ok=False);path.chmod(0o644)
    info=path.stat();receipt['regular_files']['sbin/ldconfig.real']={'size':0,'sha256':digest(path),
        'mtime_ns':info.st_mtime_ns,'mode':info.st_mode&0o777}
    name='share/defaults/etc/ld.so.conf';target='/var/pressure-vessel/ldso/ld.so.conf'
    (files/name).symlink_to(target);receipt['links'][name]=target
    receipt['structural_mountpoints']={'sbin/ldconfig.real':'Empty placeholder covered by the same host ldconfig.real that stock preparation uses',
        'share/nvidia':'Directory for the ordinary read-only host NVIDIA profile mount',
        name:'Same private ldso configuration symlink that stock mutable preparation creates'}
    receipt['base_asset_receipt_sha256']=digest(source/'runtime-assets.json')
    receipt['original_runtime_file_bytes_changed']=False
    if (source/'metadata').exists():shutil.copy2(source/'metadata',stage/'metadata')
    atomic_json(stage/'runtime-assets.json',receipt)
    for root,_,__ in os.walk(stage,topdown=False,followlinks=False):
        descriptor=os.open(root,os.O_RDONLY|os.O_DIRECTORY)
        try:os.fsync(descriptor)
        finally:os.close(descriptor)
    os.rename(stage,output)
    descriptor=os.open(output.parent,os.O_RDONLY|os.O_DIRECTORY)
    try:os.fsync(descriptor)
    finally:os.close(descriptor)
    return verify(output)
