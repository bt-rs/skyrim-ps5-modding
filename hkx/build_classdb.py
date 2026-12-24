#!/usr/bin/env python3
"""Merge serde-hkx's per-class JSON files (assets/classes/*.json, hk_2010.2.0-r1) into hkclasses.json.

Usage: python3 -I build_classdb.py SERDE_HKX/assets/classes hkclasses.json

The source data is MIT/Apache-2.0 (github.com/SARDONYX-sard/serde-hkx). Only the fields the
converter needs are kept: member names, types, flags and the PC (MSVC x64) offsets, which the
layout engine uses as a cross-check, not as its source of truth.
"""
import glob, json, os, sys

KEEP_M = ('name', 'vtype', 'vsubtype', 'class_ref', 'ctype', 'arrsize', 'flags',
          'offset_x86_64', 'type_size_x86_64')


def main(src, out):
    db = {}
    for f in sorted(glob.glob(os.path.join(src, '*.json'))):
        c = json.load(open(f))
        db[c['name']] = {
            'signature': int(c['signature'], 16),
            'parent': c.get('parent'),
            'vtable': c['vtable'],
            'size_x86_64': c['size_x86_64'],
            'members': [{k: m[k] for k in KEEP_M if k in m} for m in c['members']],
        }
    with open(out, 'w') as fo:
        json.dump(db, fo, separators=(',', ':'), sort_keys=True)
    print(out, len(db), 'classes')


if __name__ == '__main__':
    main(sys.argv[1], sys.argv[2])
