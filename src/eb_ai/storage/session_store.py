"""One SQLite file per private run's transport records (the user, 2026-12-15: fewer, safer files).

Replaces, for new runs, the per-order receipt files (campaign-transport/requests/<id>.json, written twice each
with two fsyncs) and the two append-only logs (native-stream.jsonl, request-timings.jsonl):

- requests: one row per order sent to the game. The "pending" row is committed with a full sync before the order
  is sent, so a power cut can never hide an order that may have reached the game (no replay after a reboot);
  the reply is recorded with a normal sync (in WAL mode it is durable once the next full sync lands).
- stream: every message to and from the bridge, in order (what native-stream.jsonl held).
- timings: per-request timing (what request-timings.jsonl held).

WAL mode lets the watcher and analysis tools read while the run writes. Readers below accept old runs (the JSON
files) as well, so finished sessions need no conversion. Values are stored as JSON text: JSON stays the format
of each record; SQLite replaces the thousands of files and the fsync-per-file cost.
"""
import json
import sqlite3
from pathlib import Path

NAME='transport.sqlite'
SCHEMA='''
create table if not exists requests(request text primary key,action text,faction integer,turn integer,serial integer,
    phase text not null,message text not null,reply text,unit text,invocation text,sent_at real,received_at real);
create table if not exists stream(seq integer primary key,direction text not null,at real not null,message text not null);
create table if not exists timings(seq integer primary key,body text not null);
'''


def dumps(value):return json.dumps(value,allow_nan=False,separators=(',',':'))


class TransportStore:
    def __init__(self,directory:Path):
        directory.mkdir(parents=True,exist_ok=True)
        self.path=directory/NAME
        # One writer (the harness's event loop); isolation_level=None: each statement is its own transaction.
        self.db=sqlite3.connect(self.path,isolation_level=None,check_same_thread=False)
        self.db.execute('pragma journal_mode=wal')
        self.db.executescript(SCHEMA)
        self.full=None;self.sync(False)

    def sync(self,full):
        if self.full!=full:self.db.execute('pragma synchronous='+('full' if full else 'normal'));self.full=full

    def pending(self,message,*,unit,invocation,sent_at):
        """Before the order goes out: durable on return, even across a power cut."""
        self.sync(True)
        self.db.execute('insert into requests(request,action,faction,turn,serial,phase,message,unit,invocation,sent_at) values(?,?,?,?,?,?,?,?,?,?)',
            (message['request'],message.get('action'),message.get('faction'),message.get('turn'),message.get('serial'),'pending',
             dumps(message),dumps(unit),dumps(invocation),sent_at))

    def received(self,request,reply,*,received_at):
        self.sync(False)
        self.db.execute("update requests set phase='received',reply=?,received_at=? where request=?",(dumps(reply),received_at,request))

    def stream(self,direction,at,message):
        self.sync(False)
        self.db.execute('insert into stream(direction,at,message) values(?,?,?)',(direction,at,dumps(message)))

    def timing(self,metrics):
        self.sync(False)
        self.db.execute('insert into timings(body) values(?)',(dumps(metrics),))

    def close(self):
        if self.db is not None:
            self.sync(True);self.db.execute('pragma wal_checkpoint(truncate)');self.db.close();self.db=None


def _connect(directory:Path):
    path=directory/NAME
    if not path.exists():return None
    db=sqlite3.connect('file:'+str(path)+'?mode=ro',uri=True)
    return db


def stream_records(directory:Path,after=0):
    """(seq, {direction: at, 'message': message}) in order, from the store or an old native-stream.jsonl
    (seq is then the line's end offset in bytes, so a watcher can resume either way)."""
    db=_connect(directory)
    if db is not None:
        try:
            try:rows=db.execute('select seq,direction,at,message from stream where seq>? order by seq',(after,)).fetchall()
            except sqlite3.OperationalError as error:
                if 'no such table' in str(error):rows=[] # a new run's store exposed the file before its schema
                else:raise
            for seq,direction,at,message in rows:
                yield seq,{direction:at,'message':json.loads(message)}
        finally:db.close()
        return
    path=directory/'native-stream.jsonl'
    if not path.exists():return
    with path.open('rb') as f:
        f.seek(after)
        for line in f:
            try:value=json.loads(line)
            except ValueError:
                if not line.endswith(b'\n'):break # a live writer's incomplete tail: read it next time
                after+=len(line);continue
            after+=len(line);yield after,value


def timing_records(directory:Path):
    db=_connect(directory)
    if db is not None:
        try:return [json.loads(body) for (body,) in db.execute('select body from timings order by seq')]
        finally:db.close()
    path=directory/'request-timings.jsonl'
    return [json.loads(line) for line in path.read_text().splitlines() if line.strip()] if path.exists() else []


def pending_requests(directory:Path):
    """Orders recorded as sent with no reply (evidence after a crash or reboot; never resent)."""
    db=_connect(directory)
    if db is not None:
        try:return [json.loads(m) for (m,) in db.execute("select message from requests where phase='pending' order by sent_at")]
        finally:db.close()
    out=[]
    for path in sorted((directory/'requests').glob('*.json')):
        # An unreadable order record is never skipped: it may be the pending order that must not be replayed.
        try:value=json.loads(path.read_text())
        except ValueError as error:raise ValueError('Unreadable order record '+str(path)+': '+str(error)) from None
        if value.get('phase')=='pending':out.append(value['message'])
    return out


# ---------------------------------------------------------------------------------------------------------------
# The controller's own records (turn and state reports, plans, model-call receipts, memory, talks): one SQLite file
# per run in the controller directory. Writers keep calling receipt.atomic_json(path, value); a path under a
# registered controller directory goes into the store instead of a file (schemas stay files: the model CLI reads
# them). Readers use read_document / glob_documents, which also read older runs' files.

DOCUMENTS='controller.sqlite'
DOCUMENT_SCHEMA='''
create table if not exists documents(path text primary key,body text not null,at real not null);
create table if not exists lines(seq integer primary key,path text not null,body text not null);
create index if not exists lines_path on lines(path);
'''


class DocumentStore:
    def __init__(self,base:Path):
        import atexit,threading,time as _time
        base.mkdir(parents=True,exist_ok=True)
        self.base=base.resolve();self.time=_time.time;self._lock=threading.Lock()
        self.db=sqlite3.connect(self.base/DOCUMENTS,isolation_level=None,check_same_thread=False)
        self.db.execute('pragma journal_mode=wal');self.db.executescript(DOCUMENT_SCHEMA)
        self.full=None;self.sync(False);atexit.register(self.close)

    def sync(self,full):
        if self.full!=full:self.db.execute('pragma synchronous='+('full' if full else 'normal'));self.full=full

    def key(self,path):return str(Path(path).resolve().relative_to(self.base))

    def put(self,path,value,*,durable=False):
        # A turn's closing record (turn.json) is committed with a full sync, which also makes every earlier
        # commit durable; the rest use a normal sync (WAL: atomic, and durable at the next full sync).
        body=dumps(value);key=self.key(path);full=durable or Path(path).name=='turn.json';at=self.time()
        with self._lock:
            self.sync(full)
            self.db.execute('insert or replace into documents(path,body,at) values(?,?,?)',(key,body,at))

    def get(self,path):
        key=self.key(path)
        with self._lock:
            row=self.db.execute('select body from documents where path=?',(key,)).fetchone()
        return json.loads(row[0]) if row else None

    def append(self,path,value):
        body=dumps(value);key=self.key(path)
        with self._lock:
            self.sync(False);self.db.execute('insert into lines(path,body) values(?,?)',(key,body))

    def append_many(self,path,bodies):
        if not bodies:return
        key=self.key(path)
        rows=[(key,b) for b in bodies]
        with self._lock:
            self.sync(False)
            self.db.execute('begin')
            try:
                self.db.executemany('insert into lines(path,body) values(?,?)',rows)
                self.db.execute('commit')
            except BaseException:
                self.db.execute('rollback');raise

    def close(self):
        with self._lock:
            if self.db is not None:
                try:self.sync(True);self.db.execute('pragma wal_checkpoint(truncate)')
                finally:self.db.close();self.db=None


class LineSink:
    """A file-like append target (one JSON value per write) backed by the store, for phase-spans.jsonl."""
    def __init__(self,store,path,*,buffered=False):
        self.store,self.path,self._buffered=store,path,buffered
        self._buf=[]
    def write(self,text):
        for line in text.splitlines():
            s=line.strip()
            if not s:continue
            if self._buffered:self._buf.append(s)
            else:self.store.append(self.path,json.loads(s))
    def flush(self):pass
    def close(self):
        if self._buffered and self._buf:
            buf=self._buf;self._buf=[]
            self.store.append_many(self.path,buf)
    @property
    def closed(self):return False


_REGISTERED={}


def register(base:Path):
    """Route this controller directory's records into its store (the writing process)."""
    store=DocumentStore(base);_REGISTERED[store.base]=store;return store


def store_for(path:Path):
    """The registered store that owns path, if any (schemas excepted)."""
    if not _REGISTERED or Path(path).name.endswith('schema.json'):return None
    resolved=Path(path).resolve()
    for base,store in _REGISTERED.items():
        if store.db is not None and (base==resolved or base in resolved.parents):return store
    return None


def _reader(path:Path):
    """A read connection to the store holding path: the writer's own, or one found by walking up."""
    store=store_for(path)
    if store is not None:return store.base,store.db,False
    resolved=Path(path).resolve()
    for base in (resolved,*resolved.parents):
        if (base/DOCUMENTS).exists():
            return base,sqlite3.connect(base/DOCUMENTS),True
    return None,None,False


def read_document(path,default=None):
    """The record at path: from its store, else the file (older runs), else default."""
    path=Path(path);base,db,own=_reader(path)
    if db is not None:
        try:row=db.execute('select body from documents where path=?',(str(path.resolve().relative_to(base)),)).fetchone()
        finally:
            if own:db.close()
        if row:return json.loads(row[0])
    if path.exists():return json.loads(path.read_text())
    return default


def read_lines(path):
    path=Path(path);base,db,own=_reader(path)
    if db is not None:
        try:rows=db.execute('select body from lines where path=? order by seq',(str(path.resolve().relative_to(base)),)).fetchall()
        finally:
            if own:db.close()
        if rows:return [json.loads(r[0]) for r in rows]
    if path.exists():return [json.loads(line) for line in path.read_text().splitlines() if line.strip()]
    return []


def glob_documents(root,pattern):
    """(path, value) for every record under root matching pattern (glob relative to root), store and files."""
    import fnmatch
    root=Path(root).resolve();seen=set();out=[]
    bases=set()
    for candidate in (root,*root.parents):
        if (candidate/DOCUMENTS).exists():bases.add(candidate)
    # Stores sit at a directory level of the pattern (e.g. */campaign-controller/controller.sqlite): look only there.
    parts=pattern.split('/')
    for depth in range(1,len(parts)):
        for store_path in root.glob('/'.join(parts[:depth]+[DOCUMENTS])):bases.add(store_path.parent.resolve())
    for base in bases:
        # The pattern as seen from the store's directory, matched in SQL (GLOB, like fnmatch: * spans /).
        if base==root:local=pattern
        elif root in base.parents:
            prefix=str(base.relative_to(root)).split('/');head=parts[:len(prefix)]
            if len(parts)<=len(prefix) or not all(fnmatch.fnmatchcase(a,b) for a,b in zip(prefix,head)):continue
            local='/'.join(parts[len(prefix):])
        else:local=str(root.relative_to(base))+'/'+pattern
        store=_REGISTERED.get(base);db=store.db if store and store.db is not None else sqlite3.connect(base/DOCUMENTS)
        try:rows=db.execute('select path,body from documents where path glob ?',(local,)).fetchall()
        finally:
            if not (store and store.db is db):db.close()
        for key,body in rows:
            full=base/key
            if full not in seen:seen.add(full);out.append((full,json.loads(body)))
    for path in root.glob(pattern):
        if path.is_file() and path.resolve() not in seen:
            try:out.append((path.resolve(),json.loads(path.read_text())))
            except ValueError as error:raise ValueError('Unreadable record '+str(path)+': '+str(error)) from None
    return sorted(out,key=lambda item:str(item[0]))


def archive_call(call:Path):
    """After a model call: its working files (instructions, report, model view, schema, CLI events, stderr, answer)
    go into the run's store as one record, call/call.json, and the folder is removed. Calls outside a registered
    store (battle commanders, probes) keep their files."""
    store=store_for(Path(call)/'call.json')
    if store is None or not Path(call).is_dir():return
    files={}
    for path in sorted(Path(call).iterdir()):
        if path.is_file():files[path.name]=path.read_text(errors='replace')
    store.put(Path(call)/'call.json',{'files':files})
    for name in files:
        try:(Path(call)/name).chmod(0o644);(Path(call)/name).unlink()
        except OSError:pass
    try:Path(call).rmdir()
    except OSError:pass


def call_files(call:Path):
    """A model call's working files by name: from the store's call.json, or the folder of an older run."""
    record=read_document(Path(call)/'call.json')
    if record:return record.get('files',{})
    return {p.name:p.read_text(errors='replace') for p in Path(call).iterdir() if p.is_file()} if Path(call).is_dir() else {}


def schema_file(directory:Path,value)->Path:
    """Where a model call's answer schema lives (the CLI reads it as a file). Within a private run identical
    schemas share one file, schemas/<sha256>.schema.json in the controller directory, instead of a copy per
    model folder (2026-12-15: 111 copies in two rounds); elsewhere directory/plan.schema.json as before."""
    import hashlib
    from eb_ai.storage.receipt import atomic_json
    store=store_for(Path(directory)/'x.json')
    if store is None:
        path=Path(directory)/'plan.schema.json'
    else:
        text=json.dumps(value,sort_keys=True,separators=(',',':'))
        path=store.base/'schemas'/(hashlib.sha256(text.encode()).hexdigest()[:24]+'.schema.json')
        if path.exists():return path
    atomic_json(path,value);return path
