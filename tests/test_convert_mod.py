"""Tests for convert_mod.py on a small made-up mod. No game files needed.

    python3 tests/test_convert_mod.py

EXPECTED is the hash of the archive this mod must turn into, made on a Mac. A pass on Windows or Linux means those
give the same bytes.
"""
import hashlib
import os
import random
import shutil
import struct
import subprocess
import sys
import tempfile
import unittest
import zipfile
from unittest import mock

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
sys.path.insert(0, HERE)
sys.path.insert(0, ROOT)
import convert_mod  # noqa: E402  (it also makes the tools in the subfolders importable)
import bsa105  # noqa: E402
import gnf  # noqa: E402
import hklayout  # noqa: E402
import hkxconv  # noqa: E402
from test_tools import packfile_pc  # noqa: E402

SEVEN_ZIP = next((p for p in (shutil.which('7z'), shutil.which('7zz'), r'C:\Program Files\7-Zip\7z.exe') if p and os.path.isfile(p)), None)
EXPECTED = '772d2bc544145621b7e05321836874d70283eef19470dbadd581fe27f4f78e2d'


def noise(n, seed):
    return random.Random(seed).randbytes(n)


def dds(fmt, w, h, mips, seed=1):
    esize, edge = gnf.FMT[fmt][1:]
    return gnf.dds_header(fmt, w, h, mips) + noise(sum(a * b for a, b in gnf.mip_elems(w, h, edge, mips)) * esize, seed)


def nif(stream):
    return b'Gamebryo File Format, Version 20.2.0.7\n' + struct.pack('<IBIII', 0x14020007, 1, 12, 0, stream) + bytes(200)


def plugin(*masters, flags=0):
    def f(tag, d):
        return tag + struct.pack('<H', len(d)) + d
    body = f(b'HEDR', struct.pack('<fII', 1.7, 0, 0x800))
    for m in masters:
        body += f(b'MAST', m.encode() + b'\0') + f(b'DATA', bytes(8))
    return b'TES4' + struct.pack('<IIIIHH', len(body), flags, 0, 0, 44, 0) + body


def mod_files():
    return {
        'Data/My Mod.esp': plugin('Skyrim.esm', 'Other Mod.esp'),
        'Data/Meshes/Test/Chair.nif': nif(100),
        'Data/Meshes/Test/Old.nif': nif(83),
        'Data/Meshes/Actors/Character/Animations/Wave.hkx': packfile_pc()[0],
        'Data/Meshes/Actors/Character/Animations/Text.hkx': b'<?xml version="1.0" encoding="ascii"?>\n<hkpackfile/>',
        'Data/Textures/Test/Chair.dds': dds(174, 256, 256, 9),
        'Data/Textures/Test/Chair_n.dds': dds(181, 128, 64, 8, 2),
        'Data/Textures/Actors/Character/Character Assets/TintMasks/Lips.dds': dds(169, 64, 64, 7, 3),
        'Data/Scripts/Thing.pex': b'\xfa\x57\xc0\xde' + bytes(60),
        'Data/Scripts/Source/Thing.psc': b'scriptname Thing',
        'Data/Sound/fx/Bang.wav': b'RIFF' + struct.pack('<I', 40) + b'WAVEfmt ' + struct.pack('<IHHIIHH', 16, 1, 1, 48000, 96000, 2, 16),
        'Data/SKSE/Plugins/Thing.dll': b'MZ',
        'Data/readme.txt': b'hello',
    }


def write_tree(root, files):
    for rel, d in files.items():
        p = os.path.join(root, *rel.split('/'))
        os.makedirs(os.path.dirname(p), exist_ok=True)
        with open(p, 'wb') as f:
            f.write(d)


def contents(path):
    b = convert_mod.Bsa(path)
    try:
        return {n: b.read(n) for n in b.names()}
    finally:
        b.close()


class ConvertMod(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(prefix='Möd test ')
        self.t = self.tmp.name

    def tearDown(self):
        self.tmp.cleanup()

    def run_it(self, *args, code=0):
        r = subprocess.run([sys.executable, os.path.join(ROOT, 'convert_mod.py'), *args], capture_output=True, text=True,
                           encoding='utf-8', errors='replace', cwd=self.t, env=dict(os.environ, PYTHONIOENCODING='utf-8'))
        self.assertEqual(r.returncode, code, r.stdout + r.stderr)
        self.assertNotIn('Traceback', r.stderr)
        return r.stdout + r.stderr

    def test_a_whole_mod(self):
        files = mod_files()
        write_tree(os.path.join(self.t, 'My Mod 1.0'), files)
        said = self.run_it('My Mod 1.0')
        out = os.path.join(self.t, 'My Mod 1.0 (PS5)')
        self.assertEqual(sorted(os.listdir(os.path.join(out, 'data'))), ['My Mod.bsa', 'My Mod.esp'])
        with open(os.path.join(out, 'data', 'My Mod.esp'), 'rb') as f:
            self.assertEqual(f.read(), files['Data/My Mod.esp'])
        with open(os.path.join(out, 'add-to-Plugins.txt')) as f:
            self.assertEqual(f.read(), '*My Mod.esp\n')
        got = contents(os.path.join(out, 'data', 'My Mod.bsa'))
        self.assertEqual(sorted(got), sorted(k[5:].lower() for k in files if 'Old' not in k and 'SKSE' not in k and
                                             'readme' not in k and 'Source' not in k and not k.endswith('.esp')))
        for same in ('Meshes/Test/Chair.nif', 'Scripts/Thing.pex', 'Meshes/Actors/Character/Animations/Text.hkx',
                     'Textures/Actors/Character/Character Assets/TintMasks/Lips.dds'):
            self.assertEqual(got[same.lower()], files['Data/' + same], same)
        wave = got['meshes/actors/character/animations/wave.hkx']
        self.assertEqual(wave[0x10:0x14], hklayout.RULES['ps5'])
        self.assertEqual(hkxconv.convert_bytes(wave, 'pc'), packfile_pc()[0])
        for name, fmt in (('Chair.dds', 'BC3_SRGB'), ('Chair_n.dds', 'BC7_SRGB')):
            tiled = got['textures/test/' + name.lower()]
            back, info = gnf.gnf_to_dds(tiled)
            self.assertEqual(gnf.FMT[info['fmt']][0], fmt)
            self.assertEqual(back[148:], files['Data/Textures/Test/' + name][148:])
        for words in ('Thing.dll', '1 mesh is made for the 2011 game', 'will be silent', 'Other Mod.esp'):
            self.assertIn(words, said)
        with open(os.path.join(out, 'data', 'My Mod.bsa'), 'rb') as f:
            self.assertEqual(hashlib.sha256(f.read()).hexdigest(), EXPECTED)

    def test_a_zip_gives_the_same_archive(self):
        with zipfile.ZipFile(os.path.join(self.t, 'mod.zip'), 'w', zipfile.ZIP_DEFLATED) as z:
            for rel, d in mod_files().items():
                z.writestr('My Mod/' + rel, d)
        self.run_it('mod.zip', 'result')
        with open(os.path.join(self.t, 'result', 'data', 'My Mod.bsa'), 'rb') as f:
            self.assertEqual(hashlib.sha256(f.read()).hexdigest(), EXPECTED)

    @unittest.skipIf(SEVEN_ZIP is None, '7-Zip is not installed')
    def test_a_7z_gives_the_same_archive(self):
        write_tree(os.path.join(self.t, 'mod'), mod_files())
        subprocess.run([SEVEN_ZIP, 'a', os.path.join(self.t, 'mod.7z'), 'mod'], cwd=self.t, check=True, capture_output=True)
        self.run_it('mod.7z', 'result')
        with open(os.path.join(self.t, 'result', 'data', 'My Mod.bsa'), 'rb') as f:
            self.assertEqual(hashlib.sha256(f.read()).hexdigest(), EXPECTED)

    def test_nexus_file_names_are_shortened(self):
        for name, want in (('Nicer Rocks-12345-1-2-1700000000.7z', 'Nicer Rocks'), ('Nicer Rocks-12345-1-2b-1700000000 (1).zip', 'Nicer Rocks'),
                           ('Nicer Rocks 2 12345 1.0.7 2026-10-12T22-47Z abcDEF12.zip', 'Nicer Rocks 2'), ('Nicer-Rocks-2.zip', 'Nicer-Rocks-2')):
            self.assertEqual(convert_mod.title_of(name), want)

    def test_loose_files_win_over_the_mods_own_archive(self):
        src = os.path.join(self.t, 'src')
        write_tree(src, {'meshes/a.nif': nif(100) + b'archived', 'meshes/b.nif': nif(100) + b'archived',
                         'textures/c.dds': dds(169, 64, 64, 7)})
        mod = os.path.join(self.t, 'mod')
        write_tree(mod, {'M.esp': plugin('Skyrim.esm'), 'Meshes/A.nif': nif(100) + b'loose'})
        for flag in ([], ['--lz4']):
            with self.subTest(flag=flag):
                subprocess.run([sys.executable, os.path.join(ROOT, 'archives', 'bsa105w.py'), *flag, src,
                                os.path.join(mod, 'M.bsa')], check=True, capture_output=True)
                out = 'out' + ''.join(flag)
                self.run_it('mod', out)
                got = contents(os.path.join(self.t, out, 'data', 'M.bsa'))
                self.assertTrue(got['meshes/a.nif'].endswith(b'loose'))
                self.assertTrue(got['meshes/b.nif'].endswith(b'archived'))
                self.assertEqual(got['textures/c.dds'][:4], b'GNF ')

    def test_no_plugin_gets_an_empty_light_one(self):
        write_tree(os.path.join(self.t, 'Nicer Rocks'), {'textures/rock.dds': dds(169, 64, 64, 7)})
        self.run_it('Nicer Rocks', 'out')
        with open(os.path.join(self.t, 'out', 'data', 'Nicer Rocks.esp'), 'rb') as f:
            info = convert_mod.plugin_info(f.read())
        self.assertEqual((info['light'], info['masters']), (True, ['Skyrim.esm']))
        self.assertTrue(os.path.exists(os.path.join(self.t, 'out', 'data', 'Nicer Rocks.bsa')))

    def test_a_broken_file_is_named_and_the_rest_still_converts(self):
        write_tree(os.path.join(self.t, 'mod'), {
            'M.esp': plugin('Skyrim.esm'), 'textures/good.dds': dds(169, 64, 64, 7), 'textures/short.dds': dds(169, 64, 64, 7)[:-99],
            'textures/odd.dds': b'not a texture at all', 'meshes/bad.hkx': packfile_pc()[0][:700]})
        said = self.run_it('mod', 'out', code=1)
        self.assertEqual(list(contents(os.path.join(self.t, 'out', 'data', 'M.bsa'))), ['textures/good.dds'])
        for name in ('short.dds', 'odd.dds', 'bad.hkx'):
            self.assertIn(name, said)

    def test_big_mods_are_split(self):
        write_tree(os.path.join(self.t, 'mod'), {'M.esp': plugin('Skyrim.esm'),
                                                 **{'textures/%d.dds' % i: dds(169, 256, 256, 9, i) for i in range(6)}})
        old, convert_mod.SPLIT = convert_mod.SPLIT, 250_000
        try:
            convert_mod.main([os.path.join(self.t, 'mod'), os.path.join(self.t, 'out')])
        finally:
            convert_mod.SPLIT = old
        data = os.path.join(self.t, 'out', 'data')
        bsas = sorted(f for f in os.listdir(data) if f.endswith('.bsa'))
        self.assertEqual(bsas, ['M.bsa', 'M_part2.bsa', 'M_part3.bsa'])
        self.assertEqual(sorted(n for b in bsas for n in contents(os.path.join(data, b))), ['textures/%d.dds' % i for i in range(6)])
        with open(os.path.join(self.t, 'out', 'add-to-Plugins.txt')) as f:
            self.assertEqual(f.read().split('\n'), ['*M.esp', '*M_part2.esp', '*M_part3.esp', ''])

    def test_nothing_is_left_behind_when_it_stops(self):
        write_tree(os.path.join(self.t, 'mod'), {'M.esp': plugin('Skyrim.esm'), 'textures/a.dds': dds(169, 64, 64, 7)})
        args = [os.path.join(self.t, 'mod'), os.path.join(self.t, 'out')]
        with mock.patch.object(shutil, 'disk_usage', return_value=mock.Mock(free=1000)):
            with self.assertRaisesRegex(convert_mod.Stop, 'Not enough disk space'):
                convert_mod.main(args)
        with mock.patch.object(convert_mod.Mod, 'pack', side_effect=KeyboardInterrupt):
            with self.assertRaises(KeyboardInterrupt):
                convert_mod.main(args)
        self.assertEqual(os.listdir(self.t), ['mod'])
        self.assertEqual(convert_mod.main(args), 0)

    def test_master_files_come_first(self):
        write_tree(os.path.join(self.t, 'mod'), {
            'A.esp': plugin('Skyrim.esm', 'Z.esp'), 'Z.esp': plugin('Skyrim.esm', 'Core.esm'), 'Core.esm': plugin('Skyrim.esm', flags=1)})
        self.run_it('mod', 'out')
        with open(os.path.join(self.t, 'out', 'add-to-Plugins.txt')) as f:
            self.assertEqual(f.read().split(), ['*Core.esm', '*Z.esp', '*A.esp'])

    def test_things_it_explains_instead_of_guessing(self):
        write_tree(os.path.join(self.t, 'installer'), {'fomod/ModuleConfig.xml': b'<config/>', '00 Core/meshes/a.nif': nif(100),
                                                       '01 Blue/textures/a.dds': b''})
        self.assertIn('Mod Organizer 2', self.run_it('installer', 'out', code=1))
        write_tree(os.path.join(self.t, 'dlls'), {'SKSE/Plugins/a.dll': b'MZ'})
        self.assertIn('only has SKSE plugins', self.run_it('dlls', 'out', code=1))
        self.assertIn('no file or folder', self.run_it('nowhere', 'out', code=1))
        write_tree(os.path.join(self.t, 'mod'), {'M.esp': plugin('Skyrim.esm')})
        write_tree(os.path.join(self.t, 'mine'), {'keep.txt': b'precious'})
        self.assertIn('already exists', self.run_it('mod', 'mine', code=1))
        self.assertEqual(os.listdir(os.path.join(self.t, 'mine')), ['keep.txt'])


if __name__ == '__main__':
    unittest.main()
