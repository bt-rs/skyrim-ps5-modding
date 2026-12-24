#!/usr/bin/env python3
"""Tests that need no game files: every input is built here.

    python3 tests/test_tools.py        (numpy for the texture tests, the lz4 tool for the archive tests)
"""
import os
import shutil
import struct
import subprocess
import sys
import tempfile
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
for d in ('hkx', 'textures', 'archives', 'audio'):
    sys.path.insert(0, os.path.join(ROOT, d))

import hklayout  # noqa: E402
import hkxconv  # noqa: E402
import xwma2wav  # noqa: E402

try:
    import numpy as np
    import gnf
except ImportError:
    np = gnf = None


def packfile_pc():
    """A PC-layout Havok packfile with a capsule shape and a two-bone skeleton, written out by hand."""
    names = b''
    off = {}
    db = hklayout.ClassDB(reuse_padding=False)
    for n in ('hkaSkeleton', 'hkpCapsuleShape'):
        names += struct.pack('<IB', db.raw[n]['signature'], 9)
        off[n] = len(names)
        names += n.encode() + b'\0'
    names += b'\xff' * (-len(names) % 16)

    # object 1 at 0x00: hkaSkeleton, 120 bytes on PC, then its string, parent indices, bones and pose
    data = bytearray(128)
    local = []

    def put(field_at, blob, count=None):
        data.extend(b'\0' * (-len(data) % 16))
        local.append((field_at, len(data)))
        at = len(data)
        data.extend(blob)
        data.extend(b'\0' * (-len(data) % 16))
        if count is not None:
            struct.pack_into('<II', data, field_at + 8, count, count | 0x80000000)
        return at
    put(16, b'Root skeleton\0')
    put(24, struct.pack('<2h', -1, 0), 2)
    bones = put(40, bytes(32), 2)                       # hkaBone = name pointer + bool, 16 bytes each
    for i, n in enumerate((b'Pelvis\0', b'Spine\0')):
        data[bones + 16 * i + 8] = i
        put(bones + 16 * i, n)
    pose = struct.pack('<12f', 0, 0, 0, 0, 0, 0, 0, 1, 1, 1, 1, 0)
    put(56, pose * 2, 2)
    for at in (72, 88, 104):                            # empty arrays
        struct.pack_into('<II', data, at + 8, 0, 0x80000000)
    # object 2: hkpCapsuleShape, radius at 32 on PC
    cap = len(data)
    data += bytes(80)
    struct.pack_into('<Q', data, cap + 16, 7)           # userData
    struct.pack_into('<f', data, cap + 32, 1.5)         # radius
    struct.pack_into('<8f', data, cap + 48, 1, 2, 3, 1.5, 4, 5, 6, 1.5)

    lt = b''.join(struct.pack('<II', *r) for r in local)
    lt += b'\xff' * (-len(lt) % 16)
    vt = struct.pack('<3I', 0, 0, off['hkaSkeleton']) + struct.pack('<3I', cap, 0, off['hkpCapsuleShape'])
    vt += b'\xff' * (-len(vt) % 16)

    head = bytearray(0x40)
    head[0:8] = hkxconv.MAGIC
    struct.pack_into('<I', head, 12, 8)
    head[0x10:0x14] = hklayout.RULES['pc']
    struct.pack_into('<IIIII', head, 0x14, 3, 2, 0, 0, off['hkaSkeleton'])
    head[0x28:0x28 + 14] = b'hk_2010.2.0-r1'
    head[0x37:0x3c] = b'\0\xff\xff\xff\xff'
    first = 0x40 + 3 * 0x30
    start = first + len(names)

    def section(tag, at, n_data, n_local=0, n_virt=0):
        a, b = n_data, n_data + n_local
        e = b + n_virt
        return tag.encode().ljust(19, b'\0') + b'\xff' + struct.pack('<7I', at, a, b, b, e, e, e)
    secs = section('__classnames__', first, len(names)) + section('__types__', start, 0) + \
        section('__data__', start, len(data), len(lt), len(vt))
    return bytes(head) + secs + names + bytes(data) + lt + vt, start, cap


class Havok(unittest.TestCase):
    def test_layout_engine_matches_the_pc_dump(self):
        db, bad = hklayout.check_against_pc()
        self.assertEqual(len(db.raw), 678)
        self.assertEqual({b[0] for b in bad}, hklayout.UNSUPPORTED)

    def test_tail_padding_is_what_moves(self):
        pc, ps5 = hklayout.ClassDB(reuse_padding=False), hklayout.ClassDB(reuse_padding=True)

        def at(db, cls, name):
            return next(m.offset for m in db.layout(cls).members if m.name == name)
        self.assertEqual((at(pc, 'hkaAnimation', 'type'), at(ps5, 'hkaAnimation', 'type')), (16, 12))
        self.assertEqual((at(pc, 'hkpCapsuleShape', 'radius'), at(ps5, 'hkpCapsuleShape', 'radius')), (32, 28))

    def test_hand_made_file_converts_and_comes_back(self):
        pc, start, cap = packfile_pc()
        self.assertEqual(hkxconv.convert_bytes(pc, 'pc'), pc, 'the reader or writer changed a PC file')
        ps5, src = hkxconv.convert_checked(pc, 'ps5')
        self.assertEqual(src, 'pc')
        self.assertEqual(ps5[0x10:0x14], bytes([8, 1, 1, 1]))
        pf, r = hkxconv.load(ps5)
        shape = next(o for o in r.objs if o.cls == 'hkpCapsuleShape')
        self.assertEqual(struct.unpack_from('<f', ps5, start + shape.src_off + 28)[0], 1.5)
        self.assertEqual(hkxconv.convert_bytes(ps5, 'pc'), pc)

    def test_a_changed_header_byte_alone_is_refused(self):
        pc, _, _ = packfile_pc()
        fake = bytearray(pc)
        fake[0x12] = 1
        fake = bytes(fake)
        try:
            out = hkxconv.convert_bytes(fake, 'ps5')
        except hkxconv.HkxError:
            return
        self.assertNotEqual(out, fake)

    def test_wrong_signature_is_refused(self):
        pc = bytearray(packfile_pc()[0])
        pc[0x40 + 3 * 0x30] ^= 1
        with self.assertRaises(hkxconv.HkxError):
            hkxconv.convert_bytes(bytes(pc), 'ps5')


@unittest.skipIf(np is None, 'numpy is not installed')
class Textures(unittest.TestCase):
    def dds(self, fmt, w, h, mips, cube=False):
        esize, edge = gnf.FMT[fmt][1], gnf.FMT[fmt][2]
        n = sum(a * b for a, b in gnf.mip_elems(w, h, edge, mips)) * esize * (6 if cube else 1)
        px = np.random.default_rng(1).integers(0, 256, n, np.uint8).tobytes()
        return gnf.dds_header(fmt, w, h, mips, cube) + px

    def test_there_and_back(self):
        for fmt, w, h, mips, cube in ((169, 256, 128, 9, False), (174, 512, 512, 10, False), (181, 64, 64, 7, False),
                                      (56, 128, 128, 8, False), (175, 1024, 256, 11, False), (173, 256, 256, 1, False),
                                      (169, 128, 128, 8, True)):
            with self.subTest(fmt=gnf.FMT[fmt][0], w=w, h=h, mips=mips, cube=cube):
                src = self.dds(fmt, w, h, mips, cube)
                tiled, info = gnf.dds_to_gnf(src)
                self.assertEqual(info['mips'], mips)
                self.assertEqual(struct.unpack_from('<I', tiled, 12)[0], len(tiled))
                self.assertEqual((len(tiled) - 0x1000) % 4096, 0)
                back, _ = gnf.gnf_to_dds(tiled)
                self.assertEqual(back, src)
                self.assertNotEqual(tiled[0x1000:0x1000 + 4096], src[148:148 + 4096])

    def test_srgb_flag(self):
        tiled, info = gnf.dds_to_gnf(self.dds(181, 64, 64, 7), srgb=True)
        self.assertEqual(gnf.FMT[info['fmt']][0], 'BC7_SRGB')


@unittest.skipIf(shutil.which('lz4') is None, 'the lz4 command-line tool is not installed')
class Archives(unittest.TestCase):
    FILES = {'meshes/test/a.nif': b'mesh ' * 4000, 'meshes/test/b.nif': os.urandom(5000),
             'scripts/thing.pex': b'pex' * 100, 'textures/test/t.dds': b'\0' * 70000}

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.src = os.path.join(self.tmp.name, 'src')
        for rel, d in self.FILES.items():
            p = os.path.join(self.src, rel)
            os.makedirs(os.path.dirname(p), exist_ok=True)
            with open(p, 'wb') as f:
                f.write(d)

    def tearDown(self):
        self.tmp.cleanup()

    def run_tool(self, name, *args):
        r = subprocess.run([sys.executable, os.path.join(ROOT, 'archives', name), *args], capture_output=True, text=True)
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        return r.stdout

    def contents(self, path):
        import bsa105
        return {e[0].replace('\\', '/'): bsa105.data(e) for e in bsa105.read(path)}

    def test_write_repack_and_split(self):
        t = self.tmp.name
        plain, packed, repacked, big, rest = (os.path.join(t, n) for n in
                                              ('plain.bsa', 'packed.bsa', 'repacked.bsa', 'big.bsa', 'rest.bsa'))
        self.run_tool('bsa105w.py', self.src, plain)
        self.run_tool('bsa105w.py', '--lz4', self.src, packed)
        self.assertEqual(self.contents(plain), self.FILES)
        self.assertEqual(self.contents(packed), self.FILES)
        self.assertLess(os.path.getsize(packed), os.path.getsize(plain))
        self.run_tool('bsarepack.py', plain, repacked, '--allow-mixed')
        self.assertEqual(self.contents(repacked), self.FILES)
        self.run_tool('bsasplit.py', plain, big, rest)
        a, b = self.contents(big), self.contents(rest)
        self.assertEqual({**a, **b}, self.FILES)
        self.assertEqual(set(b), {'scripts/thing.pex'})

    def test_repack_refuses_textures_by_default(self):
        plain = os.path.join(self.tmp.name, 'plain.bsa')
        self.run_tool('bsa105w.py', self.src, plain)
        r = subprocess.run([sys.executable, os.path.join(ROOT, 'archives', 'bsarepack.py'), plain, plain + '2'],
                           capture_output=True, text=True)
        self.assertNotEqual(r.returncode, 0)
        self.assertIn('textures', r.stderr)


class Audio(unittest.TestCase):
    def xwma(self, tag=0x161):
        fmt = struct.pack('<HHIIHHH', tag, 1, 32000, 2500, 640, 16, 0)
        body = b'XWMA' + b'fmt ' + struct.pack('<I', len(fmt)) + fmt + b'dpds' + struct.pack('<II', 4, 9999) + \
            b'data' + struct.pack('<I', 640) + bytes(range(256)) * 2 + bytes(128)
        return b'RIFF' + struct.pack('<I', len(body)) + body

    def test_wrapping(self):
        for src in (self.xwma(), b'FUZE' + struct.pack('<II', 1, 5) + b'lip!!' + self.xwma()):
            w = xwma2wav.xwma_to_wav(src)
            self.assertEqual((w[:4], w[8:12]), (b'RIFF', b'WAVE'))
            self.assertEqual(struct.unpack_from('<I', w, 4)[0], len(w) - 8)
            self.assertEqual(struct.unpack_from('<H', w, 20 + 16)[0], 6)
            self.assertEqual(struct.unpack_from('<H', w, 20 + 22)[0], 0x17)
            self.assertTrue(w.endswith(bytes(range(256)) * 2 + bytes(128)))

    def test_other_formats_are_refused(self):
        for bad in (self.xwma(0x162), b'RIFF\0\0\0\0WAVE', b''):
            with self.assertRaises(ValueError):
                xwma2wav.xwma_to_wav(bad)


if __name__ == '__main__':
    unittest.main()
