#!/usr/bin/env python3
"""One explicit bounded offline preparation; never starts a game or model."""
import argparse
import json
from pathlib import Path
import sys

sys.path.insert(0,str(Path(__file__).resolve().parents[1] / 'src'))
from eb_ai.runtime.runtime_assets import prepare,verify,prepare_mountpoints

parser=argparse.ArgumentParser(description=__doc__)
parser.add_argument('--source',type=Path,required=True)
parser.add_argument('--output',type=Path,required=True)
parser.add_argument('--resume',type=Path,help='Explicitly finish only this known unpublished tree; verify every retained byte first')
parser.add_argument('--structural-mountpoints',action='store_true',help='Source is an already verified expanded runtime; add the stock host-provider mount destinations only')
args=parser.parse_args()
receipt=verify(args.output) if args.output.exists() else prepare_mountpoints(args.source,args.output) if args.structural_mountpoints else prepare(args.source,args.output,resume=args.resume)
print(json.dumps({k:receipt[k] for k in ('source_manifest_sha256','manifest_entries','regular_file_bytes','prepare_seconds','source_runtime_modified')}))
