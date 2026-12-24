#!/usr/bin/env python3
"""Minimal Skyrim SE BSA (v105, LZ4 frames) lister/extractor.
Usage: bsa105.py list BSA            -> path, size
       bsa105.py extract BSA OUTDIR EXT  -> extracts files ending in EXT (e.g. .pex)
LZ4 comes from the Python lz4 package or the lz4 command. v104 (Skyrim LE, zlib) archives can be read too.
"""
import mmap, os, struct, sys, zlib

sys.path.append(os.path.dirname(os.path.abspath(__file__)))
import lz4io  # noqa: E402

def read(path):
    with open(path, 'rb') as f: b = mmap.mmap(f.fileno(), 0, access=mmap.ACCESS_READ)
    magic, ver, off, aflags, nfold, nfile, lfold, lfile, fflags = struct.unpack_from('<4sIIIIIIIH', b, 0)
    if magic != b'BSA\x00' or ver not in (104, 105): raise SystemExit('not a v104/v105 BSA: %r %d' % (magic, ver))
    o = off; folders = []
    for _ in range(nfold):
        if ver == 105: h, cnt, _pad, foff = struct.unpack_from('<QIIQ', b, o); o += 24
        else: h, cnt, foff = struct.unpack_from('<QII', b, o); o += 16
        folders.append(cnt)
    recs = []
    for cnt in folders:
        name = ''
        if aflags & 1:
            n = b[o]; name = b[o+1:o+n].rstrip(b'\x00').decode('latin-1'); o += 1 + n
        for _ in range(cnt):
            h, size, foff = struct.unpack_from('<QII', b, o); o += 16
            recs.append([name, size, foff])
    if aflags & 2:
        for r in recs:
            e = b.find(b'\x00', o); r.append(b[o:e].decode('latin-1')); o = e + 1
    out = []
    for folder, size, foff, fname in recs:
        comp = bool(aflags & 4) ^ bool(size & 0x40000000)
        size &= 0x3FFFFFFF
        p = foff
        if aflags & 0x100:
            n = b[p]; p += 1 + n; size -= 1 + n
        out.append((folder + '\\' + fname, comp, b, p, size, ver))
    return out

def data(entry):
    path, comp, b, p, size, ver = entry
    if not comp: return b[p:p+size]
    orig = struct.unpack_from('<I', b, p)[0]
    if ver == 104:
        raw = zlib.decompress(b[p+4:p+size])
    else:
        raw = lz4io.unpack(b[p+4:p+size])
    assert len(raw) == orig, (path, len(raw), orig)
    return raw

if __name__ == '__main__':
    mode, bsa = sys.argv[1], sys.argv[2]
    ents = read(bsa)
    if mode == 'list':
        for e in ents: print(e[0], e[4])
    else:
        outdir, ext = sys.argv[3], sys.argv[4].lower()
        for e in ents:
            if not e[0].lower().endswith(ext): continue
            dst = os.path.join(outdir, *e[0].split('\\'))
            os.makedirs(os.path.dirname(dst), exist_ok=True)
            open(dst, 'wb').write(data(e))
        print('extracted', sum(1 for e in ents if e[0].lower().endswith(ext)), 'files')
