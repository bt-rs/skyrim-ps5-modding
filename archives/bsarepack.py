#!/usr/bin/env python3
"""Make an LZ4-compressed copy of a Skyrim SE archive (BSA v105): same files, names, hashes and order.
    python3 -I bsarepack.py IN.bsa OUT.bsa [--jobs N] [--allow-mixed]

Every entry becomes u32 original size + one LZ4 frame, the format of the PS5's own Skyrim - Animations.bsa
(flags 0x7). A mesh archive written with these options renders in game (lz4 CLI level 12, 64 KB linked
blocks, no frame checksum: the same options as bsa105w.py --lz4). Archive flag 0x4 is set and the directory
is copied byte for byte; only each file record's size and offset change. Then the copy is read back, every
entry decompressed and compared (length + CRC32) with the original's data, and the directories compared.

Textures and sounds are refused unless --allow-mixed. Compressed meshes, animations and textures load on the PS5;
sounds that are compressed inside an archive do not play. Needs the lz4 command-line tool."""
import mmap, struct, subprocess, sys, zlib
from concurrent.futures import ThreadPoolExecutor

LZ4 = ['lz4', '-12', '-B4', '-BD', '--no-frame-crc', '-c', '-q']
MIXED_TOPS = ('textures', 'sound', 'music')


def parse(b):
    magic, ver, off, af, nfold, nfile, lfold, lfile, ff = struct.unpack_from('<4sIIIIIIIH', b, 0)
    if magic != b'BSA\0' or ver != 105 or off != 36:
        raise SystemExit(f'not a v105 BSA: {bytes(magic)!r} {ver} {off}')
    if af & 0x100:
        raise SystemExit('archives with embedded file names are not handled')
    o = off; counts = []
    for _ in range(nfold):
        counts.append(struct.unpack_from('<I', b, o + 8)[0]); o += 24
    recs = []  # [record position, folder, size field, data offset, name]
    for cnt in counts:
        folder = ''
        if af & 1:
            n = b[o]; folder = bytes(b[o + 1:o + n]).rstrip(b'\0').decode('latin-1'); o += 1 + n
        for _ in range(cnt):
            _h, sz, foff = struct.unpack_from('<QII', b, o); recs.append([o, folder, sz, foff, '']); o += 16
    if len(recs) != nfile:
        raise SystemExit(f'file count {len(recs)} != header {nfile}')
    if af & 2:
        for r in recs:
            e = b.find(b'\0', o); r[4] = bytes(b[o:e]).decode('latin-1'); o = e + 1
    return af, o, recs


def unlz4(blob):
    orig = struct.unpack_from('<I', blob)[0]
    out = subprocess.run(['lz4', '-dc'], input=bytes(blob[4:]), capture_output=True, check=True).stdout
    if len(out) != orig:
        raise ValueError(f'LZ4 entry decoded to {len(out)} bytes, header says {orig}')
    return out


def raw_of(b, af, r):
    sz = r[2]; n = sz & 0x3fffffff
    d = b[r[3]:r[3] + n]
    if bool(af & 4) != bool(sz & 0x40000000):
        return unlz4(d)
    return bytes(d)


def main():
    args = [a for a in sys.argv[1:] if not a.startswith('--')]
    jobs = int(sys.argv[sys.argv.index('--jobs') + 1]) if '--jobs' in sys.argv else 3
    if '--jobs' in sys.argv:
        args.remove(str(jobs))
    src, dst = args
    fi = open(src, 'rb'); b = mmap.mmap(fi.fileno(), 0, access=mmap.ACCESS_READ)
    af, dir_end, recs = parse(b)
    tops = {r[1].split('\\')[0].lower() for r in recs}
    if tops & set(MIXED_TOPS) and '--allow-mixed' not in sys.argv:
        raise SystemExit(f'{src}: holds {sorted(tops & set(MIXED_TOPS))}; refusing without --allow-mixed')
    data_start = min((r[3] for r in recs), default=dir_end)
    if data_start < dir_end:
        raise SystemExit(f'data starts at {data_start}, inside the directory ({dir_end})')

    def pack(r):
        raw = raw_of(b, af, r)
        blob = struct.pack('<I', len(raw)) + subprocess.run(LZ4, input=raw, capture_output=True, check=True).stdout
        return blob, len(raw), zlib.crc32(raw)

    with ThreadPoolExecutor(jobs) as ex:
        packed = list(ex.map(pack, recs))
    hdr = bytearray(b[:dir_end])
    struct.pack_into('<I', hdr, 12, af | 4)
    d = dir_end; raw_total = 0
    for r, (blob, rawlen, _c) in zip(recs, packed):
        if len(blob) >= 0x40000000:
            raise SystemExit('entry too big: ' + r[1] + '\\' + r[4])
        struct.pack_into('<II', hdr, r[0] + 8, len(blob), d); d += len(blob); raw_total += rawlen
    if d > 0xFFFFFFFF:
        raise SystemExit('archive over 4 GiB')
    crc = zlib.crc32(hdr)
    with open(dst, 'wb') as fo:
        fo.write(hdr)
        for blob, _l, _c in packed:
            fo.write(blob); crc = zlib.crc32(blob, crc)
    del packed

    # read back and check every entry and the directory
    fo = open(dst, 'rb'); c = mmap.mmap(fo.fileno(), 0, access=mmap.ACCESS_READ)
    af2, end2, recs2 = parse(c)
    if af2 != af | 4 or end2 != dir_end or len(recs2) != len(recs):
        raise SystemExit('read-back directory differs')
    mask = bytearray(b[:dir_end]); mask2 = bytearray(c[:dir_end])
    struct.pack_into('<I', mask, 12, 0); struct.pack_into('<I', mask2, 12, 0)
    for r in recs:
        mask[r[0] + 8:r[0] + 16] = mask2[r[0] + 8:r[0] + 16] = b'\0' * 8
    if mask != mask2:
        raise SystemExit('read-back directory bytes differ outside size/offset fields')

    def check(i):
        a = raw_of(b, af, recs[i]); z = raw_of(c, af2, recs2[i])
        return len(a) == len(z) and zlib.crc32(a) == zlib.crc32(z) and a == z

    with ThreadPoolExecutor(jobs) as ex:
        bad = [recs[i][1] + '\\' + recs[i][4] for i, ok in enumerate(ex.map(check, range(len(recs)))) if not ok]
    if bad:
        raise SystemExit(f'{len(bad)} entries differ after repack, e.g. {bad[:3]}')
    print(f'{dst}: {len(recs)} files, {raw_total} raw bytes -> {d} bytes ({d / max(1, len(b)) * 100:.1f}% of '
          f'{len(b)}), flags {af:#x}->{af | 4:#x}, crc32 {crc & 0xffffffff:08x}, all entries verified')


if __name__ == '__main__':
    main()
