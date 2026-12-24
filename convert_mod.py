"""Convert a PC Skyrim Special Edition mod for the PS5 version of the game, in one go.

    python3 convert_mod.py MOD [OUT]          (Windows:  py convert_mod.py MOD [OUT])

MOD  the mod you downloaded: a .zip, .7z or .rar, or an unpacked folder.
OUT  a new folder for the result. Default: the mod's name plus "(PS5)", in the current folder.

It converts textures and animations, packs everything into the one archive the console wants, reads that archive back
to check it, and tells you what a PS5 can't use. In OUT you get:

    data/                    copy these files to the console's download0/data/
    add-to-Plugins.txt       the lines to add to the console's Plugins.txt
    report.txt               what was converted, left out, or needs your attention

Mods with an installer that asks questions (FOMOD): install them in Mod Organizer 2 or Vortex first, then give this
the installed mod's folder.

Options:
    --nifconv PATH           the nifconv program (see meshes/), to convert meshes made for the 2011 game
    --name NAME              name for the archive if the mod has no plugin of its own

Needs Python 3.9 or newer, plus:  python3 -m pip install numpy lz4
"""
import argparse
import collections
import os
import re
import shutil
import struct
import subprocess
import sys
import tempfile
import threading
import time
import zipfile
import zlib
from concurrent.futures import ProcessPoolExecutor

HERE = os.path.dirname(os.path.abspath(__file__))
for _d in ('hkx', 'textures', 'archives'):
    sys.path.insert(0, os.path.join(HERE, _d))

import lz4io  # noqa: E402

NEEDS = 'This needs two Python packages. Install them with:\n\n    %s\n' % lz4io.pip('numpy lz4')
try:
    import gnf
except ImportError:
    sys.exit(NEEDS)
import bsa105  # noqa: E402
import bsasplit  # noqa: E402
import hkxconv  # noqa: E402

# Folders the game reads. Anything else in a mod is for PC tools or for SKSE.
GAME = {'meshes', 'textures', 'scripts', 'sound', 'music', 'interface', 'seq', 'strings', 'lodsettings', 'grass',
        'shadersfx', 'video', 'dialogueviews', 'materials', 'trees', 'lsdata', 'terrain', 'facegendata', 'actors', 'fonts'}
OTHER = {'skse', 'calientetools', 'nemesis_engine', 'pandora_engine', 'source', 'docs', 'fomod', 'tools', 'edit scripts',
         'mcm', 'slanims', 'dyndolod'}
PLUGINS = ('.esm', '.esp', '.esl')
JUNK = {'.dll', '.exe', '.pdb', '.psc', '.md', '.url', '.bat', '.7z', '.zip', '.rar', '.lib', '.exp', '.htm', '.html',
        '.pdf', '.jpg', '.jpeg', '.png', '.bmp', '.psd', '.ini', '.db'}
SOUNDS = {'.wav', '.xwm', '.fuz', '.mp3', '.ogg'}
MESHES = {'.nif', '.bto', '.btr'}
OFFICIAL = {'skyrim.esm', 'update.esm', 'dawnguard.esm', 'hearthfires.esm', 'dragonborn.esm', '_resourcepack.esl'}
AT9_GUID = bytes.fromhex('d242e147ba368d4d88fc61654f8c836c')
SPLIT = 1_900_000_000            # one archive's worth; bigger mods get a second archive with its own empty plugin
HEAD = 512                       # enough of a file to tell what it is


def title_of(path):
    """The mod's name, without the ids and dates Nexus adds to a download's file name."""
    base = os.path.basename(os.path.abspath(path))
    if not os.path.isdir(path):
        base = os.path.splitext(base)[0]
    base = re.sub(r' \(\d+\)$', '', base)
    short = re.sub(r'-\d+(-[0-9A-Za-z]+)*-\d{10}$|(?: \d+)? \S+ \d{4}-\d\d-\d\dT\d\d-\d\dZ(?: \w+)?$', '', base).strip()
    return short or base


class Stop(SystemExit):
    """A problem to explain to the person running this, without a traceback."""


# ---------------------------------------------------------------- where the mod's files come from
class Folder:
    def __init__(self, root):
        self.paths = {}
        for dp, dirs, files in os.walk(root):
            dirs.sort()
            for f in sorted(files):
                p = os.path.join(dp, f)
                self.paths[os.path.relpath(p, root).replace(os.sep, '/')] = p

    def names(self):
        return list(self.paths)

    def read(self, name, n=-1):
        with open(self.paths[name], 'rb') as f:
            return f.read(n)

    def size(self, name):
        return os.path.getsize(self.paths[name])

    def path(self, name, tmp):
        return self.paths[name]

    def close(self):
        pass


class Zip:
    def __init__(self, path):
        self.z = zipfile.ZipFile(path)
        self.lock = threading.Lock()
        self.info = {}
        for i in self.z.infolist():
            if i.is_dir():
                continue
            if i.flag_bits & 1:
                raise Stop('This .zip has a password. Unpack it yourself, then give me the folder.')
            if i.compress_type not in (0, 8, 12, 14):
                raise NotImplementedError
            self.info[i.filename.replace('\\', '/').lstrip('/')] = i

    def names(self):
        return list(self.info)

    def read(self, name, n=-1):
        with self.lock, self.z.open(self.info[name]) as f:
            return f.read(n)

    def size(self, name):
        return self.info[name].file_size

    def path(self, name, tmp):
        """A real file for this entry (the archive reader needs one)."""
        fd, p = tempfile.mkstemp('.bsa', dir=tmp)
        with os.fdopen(fd, 'wb') as out, self.z.open(self.info[name]) as f:
            shutil.copyfileobj(f, out, 1 << 20)
        return p

    def close(self):
        self.z.close()


class Bsa:
    """The files inside an archive that came with the mod."""
    def __init__(self, path):
        self.entries = {e[0].replace('\\', '/').lower(): e for e in bsa105.read(path)}

    def names(self):
        return list(self.entries)

    def read(self, name, n=-1):
        d = bsa105.data(self.entries[name])
        return d if n < 0 else d[:n]

    def size(self, name):
        _, comp, b, p, size, _ = self.entries[name]
        return struct.unpack_from('<I', b, p)[0] if comp else size

    def close(self):
        for e in self.entries.values():
            e[2].close()
            break


def unpack(path, tmp):
    """Unpack a .7z or .rar with whatever this computer has."""
    seven = [shutil.which(n) for n in ('7z', '7zz', '7za')]
    seven += [os.path.join(os.environ.get(v, ''), '7-Zip', '7z.exe') for v in ('ProgramFiles', 'ProgramFiles(x86)', 'ProgramW6432')]
    for exe in seven:
        if exe and os.path.isfile(exe):
            r = subprocess.run([exe, 'x', '-y', '-p', '-o' + tmp, os.path.abspath(path)], capture_output=True)
            if r.returncode == 0:
                return Folder(tmp)
    tar = shutil.which('bsdtar') or shutil.which('tar')       # Windows 11 and macOS ship a tar that reads these
    if tar and subprocess.run([tar, '-xf', os.path.abspath(path), '-C', tmp], capture_output=True).returncode == 0:
        src = Folder(tmp)
        if src.paths:
            return src
    raise Stop("I couldn't unpack %s. Unpack it with 7-Zip (7-zip.org), then give me the folder." % os.path.basename(path))


def open_mod(path, tmp):
    if os.path.isdir(path):
        return Folder(path)
    if not os.path.isfile(path):
        raise Stop("There's no file or folder called %s" % path)
    if zipfile.is_zipfile(path):
        try:
            return Zip(path)
        except NotImplementedError:
            pass
    if os.path.splitext(path)[1].lower() in PLUGINS + ('.bsa',):
        raise Stop('Give me the whole mod (its folder or download), not one file from it.')
    return unpack(path, tmp)


def data_root(names):
    """The folder inside the mod that stands for the game's Data folder."""
    root = ''
    for _ in range(8):
        rel = [n[len(root):] for n in names if n.startswith(root)]
        tops = {r.split('/')[0] for r in rel if '/' in r}
        files = [r for r in rel if '/' not in r]
        if any(f.lower().endswith(PLUGINS + ('.bsa',)) for f in files) or any(t.lower() in GAME for t in tops):
            return root
        data = [t for t in tops if t.lower() == 'data']
        real = [t for t in tops if t.lower() not in OTHER]
        if data:
            root += data[0] + '/'
        elif len(real) == 1:
            root += real[0] + '/'
        else:
            break
    if any(n.lower().endswith('fomod/moduleconfig.xml') for n in names):
        raise Stop('This mod has an installer that asks which parts you want. Install it in Mod Organizer 2 or Vortex first,\n'
                   "then give me the installed mod's folder.")
    if any(n.lower().endswith('.dll') for n in names):
        raise Stop("This mod only has SKSE plugins. Those are Windows programs and can't run on a PS5.")
    raise Stop("I can't find any game files in there: no plugin, no .bsa, and no meshes, textures or scripts folder.")


# ---------------------------------------------------------------- telling files apart
def mesh_stream(head):
    """The number that says which game a mesh is for: 83 = Skyrim 2011, 100 = Special Edition. None if unreadable."""
    i = head.find(b'\n')
    if not head.startswith(b'Gamebryo File Format') or i < 0 or len(head) < i + 18:
        return None
    if struct.unpack_from('<I', head, i + 1)[0] != 0x14020007:
        return -1
    return struct.unpack_from('<I', head, i + 14)[0]


def is_atrac9(head):
    if head[:4] == b'FUZE' and len(head) >= 12:
        lip = struct.unpack_from('<I', head, 8)[0]
        if 12 + lip + 64 > len(head):
            return None                                    # the lip data fills the part we read
        head = head[12 + lip:]
    return head[:4] == b'RIFF' and AT9_GUID in head[:80]


def plugin_info(b):
    flags, size = struct.unpack_from('<I', b, 8)[0], struct.unpack_from('<I', b, 4)[0]
    masters, o = [], 24
    while o + 6 <= min(24 + size, len(b)):
        tag, n = b[o:o + 4], struct.unpack_from('<H', b, o + 4)[0]
        if tag == b'MAST':
            masters.append(b[o + 6:o + 6 + n].split(b'\0')[0].decode('latin-1'))
        o += 6 + n
    return dict(masters=masters, master=bool(flags & 1), light=bool(flags & 0x200))


def empty_plugin():
    """A plugin with nothing in it, whose only job is to make the game load the archive with the same name. It's light
    (ESL-flagged), so it doesn't use up a load order slot, and the PS5 lets light plugins' archives win."""
    def sub(tag, d):
        return tag + struct.pack('<H', len(d)) + d
    body = sub(b'HEDR', struct.pack('<fII', 1.71, 0, 0x800)) + sub(b'CNAM', b'convert_mod\0') + \
        sub(b'MAST', b'Skyrim.esm\0') + sub(b'DATA', bytes(8))
    return b'TES4' + struct.pack('<IIIIHH', len(body), 0x200, 0, 0, 44, 0) + body


# ---------------------------------------------------------------- converting one file
def convert(kind, data):
    """(converted bytes, note). Runs in worker processes; raises on a file that can't be converted."""
    if kind == 'texture':
        out, info = gnf.dds_to_gnf_checked(data, srgb=True)
        return out, 'smaller versions dropped' if info['mips_dropped'] else ''
    if kind == 'animation':
        return hkxconv.convert_checked(data, 'ps5')[0], ''
    return data, ''


def convert_mesh(nifconv, rel, data, tmp):
    with tempfile.TemporaryDirectory(dir=tmp) as t:
        a, b = os.path.join(t, 'in.nif'), os.path.join(t, 'out.nif')
        with open(a, 'wb') as f:
            f.write(data)
        r = subprocess.run([nifconv, 'conv', a, b] + (['--head'] if '/facegendata/facegeom/' in '/' + rel else []),
                           capture_output=True, text=True, errors='replace')
        if r.returncode or not os.path.exists(b):
            raise ValueError('nifconv: ' + (r.stderr.strip()[-120:] or 'failed'))
        with open(b, 'rb') as f:
            return f.read()


# ---------------------------------------------------------------- the whole mod
class Mod:
    def __init__(self, path, out, nifconv=None, name=None):
        self.path, self.out, self.nifconv = path, out, nifconv
        self.title = name or title_of(path)
        self.files = {}                                    # lower-case path in the archive -> [source, name, kind]
        self.plugins = {}                                  # file name -> bytes
        self.left = collections.OrderedDict()              # reason -> [files]
        self.notes, self.done, self.failed = [], collections.Counter(), []
        self.sources = []
        self.dropped = 0

    def leave(self, reason, rel):
        self.left.setdefault(reason, []).append(rel)

    # -- 1. look at everything
    def scan(self, tmp):
        src = open_mod(self.path, tmp)
        self.sources.append(src)
        names = src.names()
        root = data_root(names)
        if any(n.lower().endswith('fomod/moduleconfig.xml') for n in names):
            self.notes.append('This mod has an installer with options. Only the files outside its option folders were converted. '
                              'If something is missing, install it in Mod Organizer 2 first and convert the installed folder.')
        archives = []
        loose = [(n, n[len(root):]) for n in names if n.startswith(root)]
        for n, rel in sorted(loose, key=lambda x: x[1].lower()):
            low = rel.lower()
            if '/' not in rel and low.endswith(PLUGINS):
                self.plugins[rel] = src.read(n)
            elif '/' not in rel and low.endswith('.bsa'):
                archives.append((n, rel))
        for n, rel in archives:                            # archives first: a loose file wins over an archived one
            try:
                a = Bsa(src.path(n, tmp))
            except (SystemExit, ValueError, struct.error) as e:
                self.failed.append((rel, "couldn't read this archive: %s" % e))
                continue
            self.sources.append(a)
            for f in a.names():
                self.add(a, f, f)
        for n, rel in loose:
            if '/' in rel or not rel.lower().endswith(PLUGINS + ('.bsa',)):
                self.add(src, n, rel)
        if not self.files and not self.plugins:
            raise Stop('Nothing in this mod is something the PS5 game can load.\n' +
                       '\n'.join('  %s: %s' % f for f in self.failed[:20]) +
                       '\n'.join('  left out: %s (%d)' % (why, len(f)) for why, f in self.left.items()))
        self.advise(names)

    def dlls(self):
        return [r for r in self.left.get('SKSE plugins and their settings', []) if r.lower().endswith('.dll')]

    def add(self, src, name, rel):
        low = rel.lower()
        parts, ext = low.split('/'), os.path.splitext(low)[1]
        if parts[0] == 'skse' or ext == '.dll':
            return self.leave('SKSE plugins and their settings', rel)
        if len(parts) == 1 or parts[0] not in GAME or ext in JUNK or parts[:2] == ['scripts', 'source']:
            return self.leave('not game files', rel)
        if len(low) - len(parts[-1]) - 1 > 254 or any(ord(c) > 255 for c in low):
            self.failed.append((rel, 'the name is too long or has letters an archive can\'t store'))
            return None
        kind = 'other'
        if ext in MESHES:
            v = mesh_stream(src.read(name, HEAD))
            kind = 'mesh'
            if v == 83 and self.nifconv:
                kind = 'old mesh'
            elif v == 83:
                return self.leave('meshes in the 2011 format', rel)
            elif v != 100:
                self.failed.append((rel, 'not a Skyrim mesh I recognise'))
                return None
        elif ext == '.hkx':
            head = src.read(name, HEAD)
            if head.lstrip(b'\xef\xbb\xbf \r\n\t')[:5] == b'<?xml':
                kind = 'text animation'
            elif head[:8] != hkxconv.MAGIC or len(head) < 0x14:
                self.failed.append((rel, 'not a Havok file'))
                return None
            elif head[0x10] != 8:
                return self.leave('animations in the 2011 format', rel)
            else:
                kind = 'PS5 animation' if head[0x10:0x14] == hkxconv.RULES['ps5'] else 'animation'
        elif ext == '.dds' and parts[0] == 'textures':
            head = src.read(name, HEAD)
            if head[:4] == b'GNF ':
                kind = 'PS5 texture'
            elif 'tintmasks' in parts:
                kind = 'tint mask'
            else:
                try:
                    gnf.read_dds(head)
                    kind = 'texture'
                except Exception as e:  # noqa: BLE001 - whatever is wrong with it, the person needs to know which file
                    self.failed.append((rel, str(e) or type(e).__name__))
                    return None
        elif ext in SOUNDS and parts[0] in ('sound', 'music'):
            at9 = is_atrac9(src.read(name, HEAD))
            if at9 is None:
                at9 = is_atrac9(src.read(name))
            kind = 'PS5 sound' if at9 else 'PC sound'
        elif ext == '.pex':
            kind = 'script'
        self.files[low] = [src, name, kind]
        return None

    def advise(self, names):
        low = [n.lower() for n in names] + list(self.files)
        dlls = self.dlls()
        if dlls:
            self.notes.append('It has %d SKSE plugin%s (%s). Those are Windows programs and can\'t run on a PS5, so whatever '
                              'they do won\'t work.' % (len(dlls), 's' * (len(dlls) > 1), ', '.join(sorted({os.path.basename(d) for d in dlls})[:4])))
        if any('/openanimationreplacer/' in n or '/dynamicanimationreplacer/' in n for n in low):
            self.notes.append('Some animations are made for Open Animation Replacer or Dynamic Animation Replacer. Both are SKSE '
                              "plugins, so those animations won't play on a PS5.")
        if any(os.path.basename(n).startswith('fnis_') and n.endswith('_list.txt') for n in low) or \
                any('nemesis_engine/' in n for n in low):
            self.notes.append('It adds new animations that must be registered with Pandora before the game can play them. '
                              'See "Animation mods" in docs/mod-route.md.')
        if any('bodyslide/' in n for n in low):
            self.notes.append('It has BodySlide projects. If its outfits are invisible, build them in BodySlide on a PC first, '
                              'then convert the mod with the built meshes in it.')
        n = len(self.left.get('meshes in the 2011 format', []))
        if n:
            self.notes.append('%d mesh%s made for the 2011 game, which can crash this one, so I left %s out. Run the mod through '
                              'Cathedral Assets Optimizer on a PC (or build meshes/nifconv and use --nifconv), then convert it again.'
                              % (n, ' is' if n == 1 else 'es are', 'it' if n == 1 else 'them'))
        n = len(self.left.get('animations in the 2011 format', []))
        if n:
            self.notes.append('%d animation or skeleton file%s for the 2011 game. Look for a Special Edition version of the mod.'
                              % (n, ' is' if n == 1 else 's are'))
        n = sum(k == 'text animation' for _, _, k in self.files.values())
        if n:
            self.notes.append('%d animation file%s in Havok\'s text form, which is the same on every platform, so %s kept as %s. The '
                              "PS5 game has a reader for them, but we haven't confirmed they play."
                              % (n, ' is' if n == 1 else 's are', 'it was' if n == 1 else 'they were', 'it is' if n == 1 else 'they are'))
        n = sum(k == 'PC sound' for _, _, k in self.files.values())
        if n:
            self.notes.append('%d sound or voice file%s will be silent. The PS5 only plays ATRAC9 audio, and this can\'t make it.'
                              % (n, '' if n == 1 else 's'))
        have = {p.lower() for p in self.plugins} | OFFICIAL
        need = sorted({m for b in self.plugins.values() for m in plugin_info(b)['masters']
                       if m.lower() not in have and not m.lower().startswith('cc')}, key=str.lower)
        if need:
            self.notes.append('It needs other mods: %s. They must be on the console and above it in Plugins.txt.' % ', '.join(need))

    # -- 2. decide the archives
    def order(self):
        """This mod's plugins in load order: master files first, and each after the ones it depends on."""
        info = {p: plugin_info(b) for p, b in self.plugins.items()}
        low = {p.lower(): p for p in info}
        out = []

        def visit(p, seen=()):
            if p in out or p in seen:
                return
            for m in info[p]['masters']:
                if m.lower() in low:
                    visit(low[m.lower()], seen + (p,))
            out.append(p)
        for p in sorted(info, key=lambda p: (not (info[p]['master'] or p.lower().endswith('.esm')), p.lower())):
            visit(p)
        return out

    def guess(self, low):
        src, name, kind = self.files[low]
        if kind != 'texture':
            return src.size(name)
        d = gnf.read_dds(src.read(name, HEAD))
        esize, edge = gnf.FMT[d['fmt']][1:]
        blocks = sum(a * b for a, b in gnf.mip_elems(d['width'], d['height'], edge, d['mips']))
        return (blocks * esize + 65536) * (6 if d['cube'] else 1)

    def groups(self):
        names = sorted(self.files)
        out, size, total = [[]], 0, 0
        for low in names:
            n = self.guess(low)
            total += n
            if out[-1] and size + n > SPLIT:
                out.append([])
                size = 0
            out[-1].append(low)
            size += n
        return (out if names else []), total

    # -- 3. convert into the archive
    def build(self, tmp, say=print):
        data = os.path.join(self.out, 'data')
        order = self.order()
        groups, total = self.groups()
        parent = os.path.dirname(os.path.abspath(self.out))
        os.makedirs(parent, exist_ok=True)
        free = shutil.disk_usage(parent).free
        if total * 1.02 + 50e6 > free:
            raise Stop('Not enough disk space: this needs about %.1f GB and %.1f GB is free.' % (total / 1e9 + 0.05, free / 1e9))
        os.makedirs(data)
        for p in order:
            with open(os.path.join(data, p), 'wb') as f:
                f.write(self.plugins[p])
        safe = ''.join(c if c.isascii() and (c.isalnum() or c in ' -_') else '_' for c in self.title).strip(' _') or 'Converted mod'
        stem = os.path.splitext(order[0])[0] if order else safe
        listed, taken = list(order), {os.path.splitext(p)[0].lower() for p in order}
        self.archives = []
        with ProcessPoolExecutor(max(1, min(8, (os.cpu_count() or 2) - 1))) as pool:
            for i, group in enumerate(groups):
                name = stem if i == 0 else '%s_part%d' % (stem, i + 1)
                if name.lower() not in taken:
                    with open(os.path.join(data, name + '.esp'), 'wb') as f:
                        f.write(empty_plugin())
                    listed.append(name + '.esp')
                self.pack(os.path.join(data, name + '.bsa'), group, pool, tmp, say)
        return listed

    def pack(self, path, group, pool, tmp, say):
        names = list(group)
        while names:
            crc, bad, notes, t = {}, {}, collections.Counter(), [time.time()]

            def read(key):
                low = (key[0] + '\\' + key[1]).replace('\\', '/')
                src, name, kind = self.files[low]
                try:
                    raw = src.read(name)
                    if kind in ('texture', 'animation'):
                        d, note = pool.submit(convert, kind, raw).result()
                    elif kind == 'old mesh':
                        d, note = convert_mesh(self.nifconv, low, raw, tmp), ''
                    else:
                        d, note = raw, ''
                except Exception as e:  # noqa: BLE001 - one broken file shouldn't stop the rest
                    bad[low] = str(e) or type(e).__name__
                    return b''
                notes[note] += 1
                crc[low] = zlib.crc32(d)
                if time.time() - t[0] > 2:
                    t[0] = time.time()
                    say('  %d of %d files...' % (len(crc), len(names)))
                return d
            keys = [tuple(low.replace('/', '\\').rsplit('\\', 1)) for low in names]
            bsasplit.write(path, keys, read, False, jobs=max(2, min(8, os.cpu_count() or 2)))
            if not bad:
                break
            self.failed += [(self.files[b][1], why) for b, why in sorted(bad.items())]
            names = [n for n in names if n not in bad]     # write it again without the files that failed
            os.unlink(path)
        if not names:
            return
        back = Bsa(path)
        try:
            wrong = [n for n in names if n not in back.entries or zlib.crc32(back.read(n)) != crc[n]]
            if wrong or len(back.entries) != len(names):
                raise Stop('The finished archive doesn\'t match what went in (%s). Please report this.' % (wrong[:3] or 'file count'))
        finally:
            back.close()
        self.dropped += notes['smaller versions dropped']
        for n in names:
            self.done[self.files[n][2]] += 1
        self.archives.append((os.path.basename(path), len(names), os.path.getsize(path)))

    # -- 4. tell the person
    def report(self, listed):
        L = ['%s, converted for PS5 Skyrim' % self.title, '']
        words = [('texture', 'textures converted'), ('animation', 'animations and skeletons converted'),
                 ('old mesh', 'meshes converted from the 2011 format'), ('mesh', 'meshes (already fine)'),
                 ('script', 'scripts (already fine)'), ('PS5 texture', 'textures already in PS5 format'),
                 ('PS5 animation', 'animations already in PS5 format'), ('text animation', 'animations in text form (kept as they are)'), ('PS5 sound', 'sounds already in PS5 format'),
                 ('PC sound', 'sounds that will be silent'), ('tint mask', 'face tint masks (kept as they are)'),
                 ('other', 'other game files')]
        L += ['  %6d  %s' % (self.done[k], w) for k, w in words if self.done[k]] or ['  Nothing to convert: its plugins work as they are.']
        L += ['  %6d  left out: %s' % (len(f), why) for why, f in self.left.items()]
        L += ['', 'Files for the console:']
        L += ['  data/%s  (%.1f MB, %d files, checked)' % (n, size / 1e6, c) for n, c, size in self.archives]
        L += ['  data/%s%s' % (p, '' if p in self.plugins else '  (empty plugin that loads the archive)') for p in listed]
        notes = list(self.notes)
        if self.dropped:
            notes.append('%d texture%s an unusual size, so only the full-size version was kept. That can shimmer in the distance.'
                         % (self.dropped, ' has' if self.dropped == 1 else 's have'))
        if notes:
            L += ['', 'Good to know:'] + ['  - ' + n for n in notes]
        if self.failed:
            L += ['', 'NOT converted, and left out (%d):' % len(self.failed)] + ['  %s: %s' % f for f in self.failed]
        return L


def main(argv=None):
    for s in (sys.stdout, sys.stderr):                     # a Windows console may not know every letter in a file name
        if hasattr(s, 'reconfigure'):
            s.reconfigure(errors='replace')
    ap = argparse.ArgumentParser(add_help=False, usage=argparse.SUPPRESS)
    ap.add_argument('mod', nargs='?')
    ap.add_argument('out', nargs='?')
    ap.add_argument('--nifconv')
    ap.add_argument('--name')
    ap.add_argument('-h', '--help', action='store_true')
    a = ap.parse_args(argv)
    if a.help or not a.mod:
        print(__doc__)
        return 0 if a.help else 2
    if not lz4io.available():
        raise Stop(NEEDS)
    nifconv = a.nifconv or shutil.which('nifconv')
    if a.nifconv and not os.path.isfile(a.nifconv):
        raise Stop("There's no nifconv at %s" % a.nifconv)
    path = os.path.normpath(a.mod)
    out = a.out or title_of(path) + ' (PS5)'
    if os.path.exists(out) and (not os.path.isdir(out) or os.listdir(out)):
        raise Stop('"%s" already exists. Delete it, or give me another folder name for the result.' % out)
    t = time.time()
    tmp = tempfile.mkdtemp(prefix='convert_mod-')
    mod = Mod(path, out, nifconv, a.name)
    try:
        print('Reading %s' % os.path.basename(os.path.abspath(path)), flush=True)
        mod.scan(tmp)
        print('Converting %d files' % len(mod.files), flush=True)
        listed = mod.build(tmp, lambda s: print(s, flush=True))
    except BaseException:                                  # stopped halfway: take away the unfinished result
        shutil.rmtree(os.path.join(out, 'data'), ignore_errors=True)
        if os.path.isdir(out) and not os.listdir(out):
            os.rmdir(out)
        raise
    finally:
        for s in reversed(mod.sources):
            s.close()
        shutil.rmtree(tmp, ignore_errors=True)
    lines = mod.report(listed)
    with open(os.path.join(out, 'add-to-Plugins.txt'), 'w', encoding='utf-8') as f:
        f.write(''.join('*%s\n' % p for p in listed))
    with open(os.path.join(out, 'report.txt'), 'w', encoding='utf-8') as f:
        f.write('\n'.join(lines) + '\n')
        for reason, files in mod.left.items():
            f.write('\nLeft out, %s (%d):\n' % (reason, len(files)) + ''.join('  %s\n' % x for x in files))
    print('\n' + '\n'.join(lines))
    print('\nDone in %.0f seconds. Next: copy everything in "%s" to the console\'s download0/data folder, and add the\n'
          'lines in add-to-Plugins.txt to its Plugins.txt. docs/mod-route.md shows how.'
          % (time.time() - t, os.path.join(out, 'data')))
    return 1 if mod.failed else 0


if __name__ == '__main__':
    sys.exit(main())
