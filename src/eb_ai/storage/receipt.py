"""Durable local receipts, without importing the game or queue controller."""
import json
import os
from pathlib import Path
import uuid


def atomic_json(path:Path,value:dict,*,compact=False)->None:
    # A run's controller records go into its SQLite store when one is registered (eb_ai/session_store.py).
    from eb_ai.storage.session_store import store_for
    store=store_for(path)
    if store is not None:
        store.put(path,value);return
    path.parent.mkdir(parents=True,exist_ok=True)
    temporary=path.with_name(path.name+'.'+uuid.uuid4().hex+'.pending')
    with temporary.open('x') as stream:
        if compact:json.dump(value,stream,separators=(',',':'),allow_nan=False)
        else:json.dump(value,stream,indent=2,allow_nan=False)
        stream.write('\n');stream.flush();os.fsync(stream.fileno())
    os.replace(temporary,path)
    descriptor=os.open(path.parent,os.O_RDONLY|os.O_DIRECTORY)
    try:os.fsync(descriptor)
    finally:os.close(descriptor)
