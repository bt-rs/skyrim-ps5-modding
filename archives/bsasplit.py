#!/usr/bin/env python3
"""Split one Skyrim SE archive (v105) in two for the PS5's small mod area:
    python3 -I bsasplit.py IN.bsa BIG_LZ4.bsa REST.bsa
BIG_LZ4.bsa: textures\\ and meshes\\, every entry LZ4-compressed (archive flags 0x7, seen working on the
             console). Load it with its own light carrier plugin.
REST.bsa:    everything else (scripts, seq, interface, sound, music) uncompressed, flags 0x3. Keeps the mod's own
             archive name. Skyrim does not play sounds that are compressed inside an archive.
Entries are streamed, so nothing is unpacked to disk. Both outputs are read back and every entry compared with the
source; the two name lists together must equal the source's."""
import mmap, os, struct, subprocess, sys, zlib
from concurrent.futures import ThreadPoolExecutor
sys.path.append(os.path.dirname(os.path.abspath(__file__)))
from bsa105w import FLAGS, bsa_hash  # noqa: E402
from bsarepack import LZ4, parse, raw_of  # noqa: E402

BIG = ('textures', 'meshes')


def opened(path):
    f = open(path, 'rb'); b = mmap.mmap(f.fileno(), 0, access=mmap.ACCESS_READ); af, _end, recs = parse(b)
    return b, af, {(r[1].lower(), r[4].lower()): r for r in recs}


def write(out, names, read, lz4, jobs=3):
    folders = {}
    for fold, name in names:
        folders.setdefault(fold, []).append(name)
    fl = sorted(folders, key=lambda f: bsa_hash(f, True))
    for f in fl: folders[f].sort(key=bsa_hash)
    flat = [(f, n) for f in fl for n in folders[f]]
    tfold = sum(len(f) + 1 for f in fl); tfile = sum(len(n) + 1 for _, n in flat); ff = 0
    for f in fl:
        top = f.split('\\')[0]; ff |= FLAGS.get(top, 0x100)
        if top == 'sound' and '\\voice\\' in '\\' + f + '\\': ff |= 0x10
    data = 36 + 24 * len(fl) + sum(1 + len(f) + 1 + 16 * len(folders[f]) for f in fl) + tfile

    def blob(k):
        raw = read(k)
        if not lz4: return raw
        return struct.pack('<I', len(raw)) + subprocess.run(LZ4, input=raw, capture_output=True, check=True).stdout
    size = {}
    with open(out, 'wb') as fo, ThreadPoolExecutor(jobs) as ex:
        fo.seek(data)
        for i in range(0, len(flat), 32):                          # bounded memory: 32 entries at a time
            for k, d in zip(flat[i:i + 32], ex.map(blob, flat[i:i + 32])):
                size[k] = len(d); fo.write(d)
        end = fo.tell()
        if end > 0xFFFFFFFF: raise SystemExit('archive over 4 GiB')
        h = bytearray(struct.pack('<4sIIIIIIIHH', b'BSA\0', 105, 36, 7 if lz4 else 3, len(fl), len(flat), tfold, tfile, ff, 0))
        o = 36 + 24 * len(fl)
        for f in fl:
            h += struct.pack('<QIIQ', bsa_hash(f, True), len(folders[f]), 0, o + tfile); o += 2 + len(f) + 16 * len(folders[f])
        d = data
        for f in fl:
            h += bytes([len(f) + 1]) + f.encode('latin-1') + b'\0'
            for n in folders[f]:
                h += struct.pack('<QII', bsa_hash(n), size[f, n], d); d += size[f, n]
        for _, n in flat: h += n.encode('latin-1') + b'\0'
        assert len(h) == data and d == end, (len(h), data, d, end)
        fo.seek(0); fo.write(h)


def main():
    src, big, rest = sys.argv[1:4]
    b, af, recs = opened(src); read = lambda k: raw_of(b, af, recs[k])
    parts = [(big, [k for k in recs if k[0].split('\\')[0] in BIG], True), (rest, [k for k in recs if k[0].split('\\')[0] not in BIG], False)]
    seen = set()
    for out, names, lz4 in parts:
        if not names: print(out, 'would be empty: not written'); continue
        write(out, names, read, lz4)
        c, af2, recs2 = opened(out)
        with ThreadPoolExecutor(3) as ex:
            bad = [k for k, ok in zip(recs2, ex.map(lambda k: raw_of(c, af2, recs2[k]) == read(k), recs2)) if not ok]
        if bad or set(recs2) != set(names): raise SystemExit(f'{out}: {len(bad)} entries differ, e.g. {bad[:3]}')
        seen |= set(recs2); crc = 0
        for i in range(0, len(c), 1 << 22): crc = zlib.crc32(c[i:i + (1 << 22)], crc)
        print(f'{out}: {len(names)} files, {len(c)} bytes, flags {af2:#x}, crc32 {crc:08x}, all entries verified', flush=True)
    if seen != set(recs): raise SystemExit('some source files are in neither output')
    print(f'source {len(b)} bytes -> {sum(os.path.getsize(p[0]) for p in parts if p[1])}')


if __name__ == '__main__':
    main()
