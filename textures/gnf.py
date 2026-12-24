#!/usr/bin/env python3
"""PS5 Skyrim textures: GNF (what the console's BSAs hold, still named .dds) <-> PC DDS.

    gnf.py info FILE...                      header of GNF or DDS files
    gnf.py todds IN.gnf OUT.dds              untile a console texture into a PC DDS
    gnf.py fromdds IN.dds OUT.gnf [--srgb|--unorm]   tile a PC DDS for the console
    gnf.py preview IN(.gnf|.dds) OUT.png     BC1/BC3/RGBA mip 0 as a PNG, to eyeball results

Layout (checked against vanilla PS5 files, sizes match to the byte):
- 4096-byte header: 'GNF ', u32 0xff8 (data starts at 0x1000), 04 01 0c 00, u32 file size,
  then an RDNA (GFX10) image descriptor T# at 0x10 whose last dword holds the data size.
- Pixels use GFX10 SW_4KB_S tiling: 4 KB blocks, inside each a fixed bit interleave of x/y
  (AMD addrlib GFX10_SW_4K_S_PATINFO, nibble rows below). Small mips share one 4 KB "mip tail"
  block at offset 0; bigger mips follow smallest-first, so mip 0 sits at the end.
Needs numpy (python3 -m pip install numpy). The tiling tables and the mip-tail rules follow AMD's addrlib as shipped in Mesa (MIT);
see THIRD_PARTY.md.
"""
import functools
import struct
import sys
import zlib

try:
    import numpy as np
except ImportError:
    if __name__ != '__main__':
        raise
    sys.exit('gnf.py needs numpy. Install it with:  %s -m pip install numpy' % ('py' if sys.platform == 'win32' else 'python3'))

# GFX10 image formats (Mesa gfx10-rsrc.json) -> (name, bytes per element, block edge in pixels)
FMT = {
    169: ('BC1_UNORM', 8, 4), 170: ('BC1_SRGB', 8, 4), 171: ('BC2_UNORM', 16, 4), 172: ('BC2_SRGB', 16, 4),
    173: ('BC3_UNORM', 16, 4), 174: ('BC3_SRGB', 16, 4), 175: ('BC4_UNORM', 8, 4), 176: ('BC4_SNORM', 8, 4),
    177: ('BC5_UNORM', 16, 4), 178: ('BC5_SNORM', 16, 4), 179: ('BC6_UFLOAT', 16, 4), 180: ('BC6_SFLOAT', 16, 4),
    181: ('BC7_UNORM', 16, 4), 182: ('BC7_SRGB', 16, 4),
    56: ('8_8_8_8_UNORM', 4, 1), 130: ('8_8_8_8_SRGB', 4, 1), 1: ('8_UNORM', 1, 1), 14: ('8_8_UNORM', 2, 1),
    71: ('16_16_16_16_FLOAT', 8, 1), 77: ('32_32_32_32_FLOAT', 16, 1),
}
SRGB_OF = {169: 170, 171: 172, 173: 174, 181: 182, 56: 130}
UNORM_OF = {v: k for k, v in SRGB_OF.items()}

# DXGI format -> GFX10 format (UNORM flavour; sRGB chosen separately)
DXGI = {71: 169, 72: 170, 74: 171, 75: 172, 77: 173, 78: 174, 80: 175, 81: 176, 83: 177, 84: 178,
        95: 179, 96: 180, 98: 181, 99: 182, 28: 56, 29: 130, 87: 56, 91: 130, 61: 1, 49: 14, 10: 71, 2: 77}
FOURCC = {b'DXT1': 169, b'DXT2': 171, b'DXT3': 171, b'DXT4': 173, b'DXT5': 173, b'ATI1': 175, b'BC4U': 175,
          b'BC4S': 176, b'ATI2': 177, b'BC5U': 177, b'BC5S': 178}
GNF_TO_DXGI = {v: k for k, v in DXGI.items() if k not in (87, 91)}

# AMD addrlib GFX10_SW_PATTERN_NIBBLE01 rows 0-4 and NIBBLE2 rows 1-5; SW_4K_S uses row e / e+1
# for 2^e-byte elements. Entries are address bits 0..11: ('x', n) = element x bit n.
N01 = ['X0 X1 X2 X3 Y0 Y1 Y2 Y3', '0 X0 X1 X2 Y0 Y1 Y2 X3', '0 0 X0 X1 Y0 Y1 Y2 X2',
       '0 0 0 X0 Y0 Y1 X1 X2', '0 0 0 0 Y0 Y1 X0 X1']
N2 = ['Y4 X4 Y5 X5', 'Y3 X4 Y4 X5', 'Y3 X3 Y4 X4', 'Y2 X3 Y3 X4', 'Y2 X2 Y3 X3']
B256 = [(16, 16), (16, 8), (8, 8), (8, 4), (4, 4)]   # 256-byte micro block, in elements
BLOCK = 4096
MAX_TAIL = 8                                          # addrlib GetMaxNumMipsInTail(12, thin)
SW_4KB_S = 5


def pattern(e):
    bits = (N01[e] + ' ' + N2[e]).split()
    bw = 1 << (1 + max([int(b[1:]) for b in bits if b[0] == 'X']))
    bh = 1 << (1 + max([int(b[1:]) for b in bits if b[0] == 'Y']))
    ys, xs = np.mgrid[0:bh, 0:bw]
    addr = np.zeros((bh, bw), np.int64)
    for pos, b in enumerate(bits):
        if b != '0':
            src = xs if b[0] == 'X' else ys
            addr |= ((src >> int(b[1:])) & 1) << pos
    return bw, bh, addr


def log2(n):
    return n.bit_length() - 1


def align(v, a):
    return (v + a - 1) // a * a


@functools.lru_cache(maxsize=8)
def layout(w_el, h_el, mips, esize):
    """Element index arrays for each mip, plus total data size. Mirrors addrlib
    Gfx10Lib::ComputeSurfaceInfoMacroTiled + ComputeSurfaceAddrFromCoordMacroTiled (thin 2D)."""
    e = log2(esize)
    bw, bh, tab = pattern(e)
    tw, th = bw // 2, bh                     # GetMipTailDim: 4 KB is an even log2 -> halve width
    dims = [(max(1, w_el >> i), max(1, h_el >> i)) for i in range(mips)]
    first_tail = mips
    sizes = []
    for i, (mw, mh) in enumerate(dims):
        if mips > 1 and mw <= tw and mh <= th and mips - i <= MAX_TAIL:   # single-level surfaces have no tail
            first_tail = i
            break
        sizes.append(align(mw, bw) * align(mh, bh) * esize)
    total = sum(sizes) + (BLOCK if first_tail < mips else 0)
    out = [None] * mips
    off = BLOCK if first_tail < mips else 0
    for i in reversed(range(first_tail)):
        mw, mh = dims[i]
        pb = align(mw, bw) // bw
        ys, xs = np.mgrid[0:mh, 0:mw]
        addr = off + ((ys // bh) * pb + xs // bw) * BLOCK + tab[ys % bh, xs % bw]
        out[i] = addr // esize
        off += sizes[i]
    for i in range(first_tail, mips):
        m = MAX_TAIL - 1 - (i - first_tail)
        mo = (16 << m) if m > 6 else (m << 8)
        mx = sum(((mo >> (9 + 2 * k)) & 1) << k for k in range(6))   # odd offset bits -> x
        my = sum(((mo >> (8 + 2 * k)) & 1) << k for k in range(6))   # even offset bits -> y
        tx, ty = mx * B256[e][0], my * B256[e][1]
        mw, mh = dims[i]
        ys, xs = np.mgrid[0:mh, 0:mw]
        out[i] = tab[ys + ty, xs + tx] // esize
    return out, total, dims


# ---------- GNF ----------

def read_gnf(b):
    assert b[:4] == b'GNF ', 'not a GNF'
    data_off = 8 + struct.unpack_from('<I', b, 4)[0]
    w = struct.unpack_from('<8I', b, 0x10)
    fmt = (w[1] >> 20) & 0x1ff
    width = ((w[1] >> 30) | ((w[2] & 0xfff) << 2)) + 1
    height = ((w[2] >> 14) & 0x3fff) + 1
    last = (w[3] >> 16) & 0xf
    swm = (w[3] >> 20) & 0x1f
    typ = w[3] >> 28
    return dict(fmt=fmt, width=width, height=height, mips=last + 1, sw=swm, type=typ, faces=(w[4] & 0x1fff) + 1,
                dsel=w[3] & 0xfff, size=w[7], data=b[data_off:data_off + w[7]], words=w)


def gnf_header(fmt, width, height, mips, size, faces=1):
    h = bytearray(0x1000)
    h[0:4] = b'GNF '
    struct.pack_into('<I4BI', h, 4, 0xff8, 4, 1, 12, 0, 0x1000 + size)
    w = [0,
         0x0c | (fmt << 20) | (((width - 1) & 3) << 30),
         (((width - 1) >> 2) & 0xfff) | (((height - 1) & 0x3fff) << 14) | (1 << 31),
         0xfac | ((mips - 1) << 16) | (SW_4KB_S << 20) | ((11 if faces == 6 else 9) << 28),
         faces - 1, (mips - 1) << 4, 0, size]          # cube: TYPE 11 (SQ_RSRC_IMG_CUBE), DEPTH = last layer 5
    struct.pack_into('<8I', h, 0x10, *w)
    return bytes(h)


# ---------- DDS ----------

def read_dds(b):
    assert b[:4] == b'DDS ', 'not a DDS'
    height, width, pitch, depth, mips = struct.unpack_from('<5I', b, 12)
    pf_flags, fourcc = struct.unpack_from('<I4s', b, 80)
    bits, rm, gm, bm, am = struct.unpack_from('<5I', b, 88)
    caps2, = struct.unpack_from('<I', b, 112)
    off = 128
    swap_rb = False
    if caps2 & 0x200000:
        raise ValueError('volume textures are not handled')
    if pf_flags & 4 and fourcc == b'DX10':
        dxgi, dim, misc, asize = struct.unpack_from('<4I', b, 128)
        off = 148
        if dim != 3 or asize != 1:
            raise ValueError('only plain 2D textures and single cube maps are handled')
        if dxgi not in DXGI:
            raise ValueError('DXGI format %d not handled' % dxgi)
        fmt = DXGI[dxgi]
        swap_rb = dxgi in (87, 91)
        cube = bool(misc & 4)
    elif pf_flags & 4:
        if fourcc not in FOURCC:
            raise ValueError('FourCC %r not handled' % fourcc)
        fmt = FOURCC[fourcc]
        cube = bool(caps2 & 0x200)
    elif pf_flags & 0x40 and bits == 32:
        fmt = 56
        swap_rb = rm == 0x00ff0000
        cube = bool(caps2 & 0x200)
    elif pf_flags & 0x20040 and bits in (8, 16, 24) and all(
            m == 0 or m in (0xff, 0xff00, 0xff0000) for m in (rm, gm, bm, am)):
        # 24-bit RGB, L8, L8A8 (byte-aligned channels): widen to RGBA8, which tiles like any 32-bit format.
        # Per-pixel, so mips and cube faces keep their places in the buffer.
        bpp = bits // 8
        n = (len(b) - off) // bpp
        px = np.frombuffer(b, np.uint8, n * bpp, off).reshape(n, bpp)
        col = lambda m: px[:, (m & -m).bit_length() // 8]
        out = np.empty((n, 4), np.uint8)
        if pf_flags & 0x20000:
            out[:, 0] = out[:, 1] = out[:, 2] = col(rm)
        else:
            out[:, 0], out[:, 1], out[:, 2] = col(rm), col(gm), col(bm)
        out[:, 3] = col(am) if (pf_flags & 1 and am) else 255
        return dict(fmt=56, width=width, height=height, mips=max(1, mips), cube=bool(caps2 & 0x200),
                    swap_rb=False, data=out.tobytes())
    else:
        raise ValueError('pixel format flags %#x bits %d not handled' % (pf_flags, bits))
    return dict(fmt=fmt, width=width, height=height, mips=max(1, mips), cube=cube,
                swap_rb=swap_rb, data=b[off:])


def dds_header(fmt, width, height, mips, cube=False):
    esize, edge = FMT[fmt][1], FMT[fmt][2]
    h = bytearray(148)
    h[0:4] = b'DDS '
    pitch = max(1, (width + edge - 1) // edge) * esize * (1 if edge == 4 else 1)
    struct.pack_into('<7I', h, 4, 124, 0x1 | 0x2 | 0x4 | 0x1000 | 0x20000 | 0x80000, height, width,
                     pitch * max(1, (height + edge - 1) // edge) if edge == 4 else pitch, 1, mips)
    struct.pack_into('<II4s', h, 76, 32, 4, b'DX10')
    struct.pack_into('<II', h, 108, 0x1000 | 0x400000 | 0x8, 0xfe00 if cube else 0)
    struct.pack_into('<5I', h, 128, GNF_TO_DXGI[fmt], 3, 4 if cube else 0, 1, 0)
    return bytes(h)


def mip_elems(width, height, edge, mips):
    return [(max(1, (max(1, width >> i) + edge - 1) // edge), max(1, (max(1, height >> i) + edge - 1) // edge))
            for i in range(mips)]


# ---------- conversions ----------

def gnf_to_dds(b):
    g = read_gnf(b)
    if g['sw'] != SW_4KB_S or g['type'] not in (9, 11):
        raise ValueError('only 2D/cube SW_4KB_S handled (sw %d type %d)' % (g['sw'], g['type']))
    faces = 6 if g['type'] == 11 else 1
    name, esize, edge = FMT[g['fmt']]
    w_el, h_el = -(-g['width'] // edge), -(-g['height'] // edge)
    idx, total, dims = layout(w_el, h_el, g['mips'], esize)
    assert total * faces == g['size'], 'layout %d x %d != stored %d' % (total, faces, g['size'])
    parts = [dds_header(g['fmt'], g['width'], g['height'], g['mips'], faces == 6)]
    for f in range(faces):                    # each face/slice is a whole mip chain, slice after slice
        src = np.frombuffer(g['data'], np.uint8, total, f * total).reshape(-1, esize)
        for i, (dw, dh) in enumerate(mip_elems(g['width'], g['height'], edge, g['mips'])):
            assert (dw, dh) == dims[i], (dw, dh, dims[i])
            parts.append(src[idx[i]].tobytes())
    return b''.join(parts), g


def dds_to_gnf(b, srgb=None):
    d = read_dds(b)
    faces = 6 if d['cube'] else 1
    fmt = d['fmt']
    if srgb is True:
        fmt = SRGB_OF.get(fmt, fmt)
    elif srgb is False:
        fmt = UNORM_OF.get(fmt, fmt)
    name, esize, edge = FMT[fmt]
    W, H, mips = d['width'], d['height'], d['mips']
    w_el, h_el = -(-W // edge), -(-H // edge)
    melems = mip_elems(W, H, edge, mips)
    idx, total, dims = layout(w_el, h_el, mips, esize)
    face_bytes = sum(dw * dh * esize for dw, dh in melems)    # DDS: face after face, each with all its mips
    if melems != dims:                       # non-power-of-two: keep the top level only, which tiles exactly
        mips, melems = 1, melems[:1]
        idx, total, dims = layout(w_el, h_el, 1, esize)
    chunks = []
    for f in range(faces):
        out = np.zeros((total // esize, esize), np.uint8)
        pos = f * face_bytes
        for i, (dw, dh) in enumerate(melems):
            n = dw * dh * esize
            m = np.frombuffer(d['data'], np.uint8, n, pos).reshape(dh, dw, esize)
            if d['swap_rb']:
                m = m[:, :, [2, 1, 0, 3]]
            out[idx[i]] = m
            pos += n
        chunks.append(out.tobytes())
    return (gnf_header(fmt, W, H, mips, total * faces, faces) + b''.join(chunks),
            dict(fmt=fmt, width=W, height=H, mips=mips, faces=faces))


def dds_to_gnf_checked(b, srgb=True):
    """Tile a PC DDS, then untile the result and compare it with the source pixels. Raises ValueError if they differ."""
    d = read_dds(b)
    esize, edge = FMT[d['fmt']][1:]
    melems = mip_elems(d['width'], d['height'], edge, d['mips'])
    faces = 6 if d['cube'] else 1
    per_face = sum(w * h for w, h in melems) * esize
    if len(d['data']) < per_face * faces:
        raise ValueError('the file is cut short')
    out, info = dds_to_gnf(b, srgb)
    kept = sum(w * h for w, h in melems[:info['mips']]) * esize
    src = b''.join(d['data'][f * per_face:f * per_face + kept] for f in range(faces))
    if d['swap_rb']:
        src = np.frombuffer(src, np.uint8).reshape(-1, 4)[:, [2, 1, 0, 3]].tobytes()
    if gnf_to_dds(out)[0][148:] != src:
        raise ValueError('the tiled texture does not match its source (internal error)')
    info['mips_dropped'] = d['mips'] - info['mips']
    return out, info


# ---------- preview ----------

def _565(c):
    r = ((c >> 11) & 31) * 255 // 31
    g = ((c >> 5) & 63) * 255 // 63
    b = (c & 31) * 255 // 31
    return np.stack([r, g, b], -1).astype(np.int32)


def decode_bc1(blocks, bw, bh, color_off=0, esize=8):
    blk = blocks.reshape(bh, bw, esize)[:, :, color_off:color_off + 8]
    c0 = blk[:, :, 0].astype(np.int32) | (blk[:, :, 1].astype(np.int32) << 8)
    c1 = blk[:, :, 2].astype(np.int32) | (blk[:, :, 3].astype(np.int32) << 8)
    p0, p1 = _565(c0), _565(c1)
    four = (c0 > c1)[..., None] | (color_off > 0)
    p2 = np.where(four, (2 * p0 + p1) // 3, (p0 + p1) // 2)
    p3 = np.where(four, (p0 + 2 * p1) // 3, 0)
    pal = np.stack([p0, p1, p2, p3], 2)
    sel = blk[:, :, 4:8].astype(np.uint32)
    bitsv = sel[:, :, 0] | (sel[:, :, 1] << 8) | (sel[:, :, 2] << 16) | (sel[:, :, 3] << 24)
    img = np.zeros((bh * 4, bw * 4, 3), np.uint8)
    for py in range(4):
        for px in range(4):
            k = (bitsv >> (2 * (py * 4 + px))) & 3
            img[py::4, px::4] = np.take_along_axis(pal, k[:, :, None, None].repeat(3, 3), 2)[:, :, 0]
    return img


def png(path, img):
    h, w = img.shape[:2]
    raw = b''.join(b'\0' + img[y].tobytes() for y in range(h))
    chunk = lambda t, d: struct.pack('>I', len(d)) + t + d + struct.pack('>I', zlib.crc32(t + d) & 0xffffffff)
    open(path, 'wb').write(b'\x89PNG\r\n\x1a\n' + chunk(b'IHDR', struct.pack('>IIBBBBB', w, h, 8, 2, 0, 0, 0))
                           + chunk(b'IDAT', zlib.compress(raw, 6)) + chunk(b'IEND', b''))


def preview(b, path):
    if b[:4] == b'GNF ':
        b, _ = gnf_to_dds(b)
    d = read_dds(b)
    name, esize, edge = FMT[d['fmt']]
    bw, bh = -(-d['width'] // edge), -(-d['height'] // edge)
    data = np.frombuffer(d['data'], np.uint8, bw * bh * esize)
    if name.startswith('BC1'):
        img = decode_bc1(data, bw, bh)
    elif name.startswith(('BC2', 'BC3')):
        img = decode_bc1(data, bw, bh, 8, 16)
    elif name.startswith('8_8_8_8'):
        img = data.reshape(bh, bw, 4)[:, :, [2, 1, 0] if d['swap_rb'] else [0, 1, 2]]
    else:
        raise ValueError('no preview for ' + name)
    png(path, np.ascontiguousarray(img))


def main():
    if len(sys.argv) < 3:
        sys.exit(__doc__)
    cmd, args = sys.argv[1], sys.argv[2:]
    if cmd == 'info':
        for p in args:
            b = open(p, 'rb').read()
            if b[:4] == b'GNF ':
                g = read_gnf(b)
                print('%s GNF %s %dx%d mips %d sw %d type %d dsel %#x size %d' % (
                    p, FMT.get(g['fmt'], (g['fmt'],))[0], g['width'], g['height'], g['mips'], g['sw'], g['type'],
                    g['dsel'], g['size']))
            else:
                d = read_dds(b)
                print('%s DDS %s %dx%d mips %d cube %s' % (p, FMT[d['fmt']][0], d['width'], d['height'], d['mips'],
                                                          d['cube']))
    elif cmd == 'todds':
        out, g = gnf_to_dds(open(args[0], 'rb').read())
        open(args[1], 'wb').write(out)
    elif cmd == 'fromdds':
        srgb = True if '--srgb' in args else False if '--unorm' in args else None
        out, info = dds_to_gnf(open(args[0], 'rb').read(), srgb)
        open(args[1], 'wb').write(out)
        print(FMT[info['fmt']][0], info['width'], info['height'], info['mips'], len(out))
    elif cmd == 'preview':
        preview(open(args[0], 'rb').read(), args[1])


if __name__ == '__main__':
    main()
