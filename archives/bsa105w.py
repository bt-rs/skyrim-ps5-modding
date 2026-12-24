#!/usr/bin/env python3
"""Write a Skyrim SE BSA (v105) from a folder.
Usage: bsa105w.py SRC_DIR OUT.bsa         uncompressed (archive flags 0x3)
       bsa105w.py --lz4 SRC_DIR OUT.bsa   every file LZ4-compressed (flags 0x7, like the PS5's own Skyrim - Animations.bsa):
                                          data = u32 original size + one LZ4 frame (lz4 CLI: HC level 12, 64 KB linked
                                          blocks, no frame checksum = LZ4F library defaults)
       bsa105w.py --hash NAME [folder]  (print the BSA hash)"""
import os, struct, sys

def bsa_hash(name, folder=False):
    name = name.lower().replace('/', '\\')
    if folder: base, ext = name, ''
    else:
        i = name.rfind('.')
        base, ext = (name[:i], name[i:]) if i > 0 else (name, '')
    n = len(base); h = 0
    if n:
        h = ord(base[-1]) | ((ord(base[-2]) if n > 2 else 0) << 8) | (n << 16) | (ord(base[0]) << 24)
    h |= {'.kf': 0x80, '.nif': 0x8000, '.dds': 0x8080, '.wav': 0x80000000}.get(ext, 0)
    h2 = 0
    for c in base[1:n - 2]: h2 = (h2 * 0x1003F + ord(c)) & 0xFFFFFFFF
    h3 = 0
    for c in ext: h3 = (h3 * 0x1003F + ord(c)) & 0xFFFFFFFF
    return (((h2 + h3) & 0xFFFFFFFF) << 32) | h

FLAGS = {'meshes': 0x1, 'textures': 0x2, 'interface': 0x4, 'sound': 0x8, 'music': 0x8, 'shadersfx': 0x20,
         'trees': 0x40, 'fonts': 0x80}

def lz4_frame(path):
    import subprocess
    r = subprocess.run(['lz4', '-12', '-B4', '-BD', '--no-frame-crc', '-c', '-q', path], capture_output=True, check=True)
    return r.stdout

def write(src, out, lz4=False):
    folders = {}
    for root, _, files in os.walk(src):
        rel = os.path.relpath(root, src)
        if rel == '.':
            if files: raise SystemExit('files at archive root are not allowed: %s' % files[:3])
            continue
        fold = rel.replace('/', '\\').lower()
        for f in files:
            folders.setdefault(fold, []).append((f.lower(), os.path.join(root, f)))
    fl = sorted(folders, key=lambda f: bsa_hash(f, True))
    for f in fl: folders[f].sort(key=lambda e: bsa_hash(e[0]))
    nfile = sum(len(v) for v in folders.values())
    tfold = sum(len(f) + 1 for f in fl); tfile = sum(len(e[0]) + 1 for v in folders.values() for e in v)
    fileflags = 0
    for f in fl:
        top = f.split('\\')[0]; fileflags |= FLAGS.get(top, 0x100)
        if top == 'sound' and '\\voice\\' in '\\' + f + '\\': fileflags |= 0x10
    hdr = 36; frec = 24 * len(fl)
    blocks = sum(1 + len(f) + 1 + 16 * len(folders[f]) for f in fl)
    data_off = hdr + frec + blocks + tfile
    out_b = bytearray(struct.pack('<4sIIIIIIIHH', b'BSA\0', 105, 36, 0x7 if lz4 else 0x3, len(fl), nfile, tfold, tfile, fileflags, 0))
    # folder records
    o = hdr + frec
    for f in fl:
        out_b += struct.pack('<QIIQ', bsa_hash(f, True), len(folders[f]), 0, o + tfile)
        o += 1 + len(f) + 1 + 16 * len(folders[f])
    # folder blocks + file records
    d = data_off; payload = []
    for f in fl:
        out_b += bytes([len(f) + 1]) + f.encode('latin-1') + b'\0'
        for name, path in folders[f]:
            if lz4:
                raw = os.path.getsize(path); blob = struct.pack('<I', raw) + lz4_frame(path)
                size = len(blob); payload.append(blob)
            else:
                size = os.path.getsize(path); payload.append(path)
            if size >= 0x40000000: raise SystemExit('file too big: ' + path)
            out_b += struct.pack('<QII', bsa_hash(name), size, d); d += size
    for f in fl:
        for name, _ in folders[f]: out_b += name.encode('latin-1') + b'\0'
    assert len(out_b) == data_off, (len(out_b), data_off)
    if d > 0xFFFFFFFF: raise SystemExit('archive over 4 GiB; split it')
    with open(out, 'wb') as fo:
        fo.write(out_b)
        for p in payload:
            if isinstance(p, bytes): fo.write(p)
            else:
                with open(p, 'rb') as fi: fo.write(fi.read())
    print(out, len(fl), 'folders', nfile, 'files', d, 'bytes', 'fileflags %#x' % fileflags)

if __name__ == '__main__':
    if sys.argv[1] == '--hash':
        print('%016x' % bsa_hash(sys.argv[2], len(sys.argv) > 3))
    elif sys.argv[1] == '--lz4':
        write(sys.argv[2], sys.argv[3], lz4=True)
    else:
        write(sys.argv[1], sys.argv[2])
