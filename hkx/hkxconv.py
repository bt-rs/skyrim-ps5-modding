#!/usr/bin/env python3
"""Convert Skyrim SE Havok packfiles (.hkx, hk_2010.2.0-r1) between the PC and PS5 layouts.

  python3 -I hkxconv.py info FILE...                    layout, objects (bones, tracks, duration)
  python3 -I hkxconv.py convert IN OUT [--to ps5|pc]    convert one file (default --to ps5)
  python3 -I hkxconv.py tree IN_DIR OUT_DIR [--to ps5|pc]  convert every .hkx under IN_DIR
  python3 -I hkxconv.py roundtrip FILE...               read + write back; must be byte-identical

Every conversion is checked: the output is converted back and must equal the input re-packed in
its own layout, so a file is never written unless the change was lossless.

Both platforms use the same binary packfile format and the same classes. Only the C++ layout
rules differ (header bytes 0x10..0x13): PC is MSVC (08 01 00 01), PS5 is clang/Itanium with
tail-padding reuse (08 01 01 01). So the converter reads every object through the source layout
into a layout-free tree and writes it again through the target layout. Data blocks keep their
order from the source file; see write() for the packing rules, which were measured on the
console's own files.
"""
import os, struct, sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from hklayout import ClassDB, RULES, UNSUPPORTED, PRIM, STORAGE, rup  # noqa: E402

MAGIC = bytes.fromhex('57e0e05710c0c010')
SECTION_TAGS = ('__classnames__', '__types__', '__data__')
U32 = struct.Struct('<I')


class HkxError(Exception):
    pass


# ---------------------------------------------------------------- layout-free value tree
class Obj:
    """A top-level object (has a virtual fixup = class name)."""
    __slots__ = ('cls', 'vals', 'src_off')

    def __init__(self, cls, src_off):
        self.cls, self.vals, self.src_off = cls, None, src_off


class Ref:
    """Pointer to a top-level object, resolved after all objects are known."""
    __slots__ = ('off', 'obj')

    def __init__(self, off):
        self.off, self.obj = off, None


class Block:
    """Out-of-line data reached through a local fixup: array storage or a string."""
    __slots__ = ('kind', 'src_off', 'items', 'raw', 'elem', 'count', 'cap', 'in_array')

    def __init__(self, kind, src_off):
        self.kind, self.src_off = kind, src_off
        self.items = self.raw = self.elem = None
        self.count = self.cap = 0
        self.in_array = False  # a string held by an hkArray<hkStringPtr> (packed tighter)


# ---------------------------------------------------------------- packfile container
class Packfile:
    def __init__(self, buf):
        if buf[:8] != MAGIC:
            raise HkxError('not a Havok binary packfile')
        self.header = bytes(buf[:0x40])
        self.rules = bytes(buf[0x10:0x14])
        self.version = buf[0x28:0x38].split(b'\0')[0].decode('latin-1')
        if self.version != 'hk_2010.2.0-r1':
            raise HkxError('unsupported Havok version %s' % self.version)
        nsec, = U32.unpack_from(buf, 0x14)
        self.sec_headers, self.sections = [], []
        for i in range(nsec):
            o = 0x40 + 0x30 * i
            tag = buf[o:o + 19].split(b'\0')[0].decode('latin-1')
            vals = struct.unpack_from('<7I', buf, o + 20)
            self.sec_headers.append(bytes(buf[o:o + 0x30]))
            start = vals[0]
            rel = vals[1:]
            self.sections.append({
                'tag': tag, 'start': start,
                'data': bytes(buf[start:start + rel[0]]),
                'local': self._table(buf, start + rel[0], start + rel[1], 2),
                'global': self._table(buf, start + rel[1], start + rel[2], 3),
                'virtual': self._table(buf, start + rel[2], start + rel[3], 3),
                'rel': rel,
            })
        self.idx = {s['tag']: i for i, s in enumerate(self.sections)}
        if [s['tag'] for s in self.sections] != list(SECTION_TAGS):
            raise HkxError('unexpected sections %s' % [s['tag'] for s in self.sections])
        cn = self.sections[self.idx['__classnames__']]['data']
        self.classnames = {}  # offset of the name inside the section -> (name, signature)
        o = 0
        while o + 5 <= len(cn) and cn[o:o + 4] != b'\xff\xff\xff\xff':
            sig, = U32.unpack_from(cn, o)
            if cn[o + 4] != 9:
                break
            e = cn.index(b'\0', o + 5)
            self.classnames[o + 5] = (cn[o + 5:e].decode('latin-1'), sig)
            o = e + 1
        self.classnames_raw = cn

    @staticmethod
    def _table(buf, a, b, width):
        out = []
        for o in range(a, b - 4 * width + 1, 4 * width):
            row = struct.unpack_from('<%dI' % width, buf, o)
            if row[0] != 0xFFFFFFFF:
                out.append(row)
        return out


# ---------------------------------------------------------------- reader
class Reader:
    def __init__(self, pf, db):
        self.pf, self.db = pf, db
        d = pf.sections[pf.idx['__data__']]
        self.data = d['data']
        self.di = pf.idx['__data__']
        self.local = {}
        for src, dst in d['local']:
            self.local[src] = dst
        self.glob = {}
        for src, sec, dst in d['global']:
            if sec != self.di:
                raise HkxError('global fixup into section %d' % sec)
            self.glob[src] = dst
        self.objs = []
        self.by_off = {}
        for src, sec, nameoff in d['virtual']:
            name, sig = pf.classnames[nameoff]
            if name not in db:
                raise HkxError('class %s is not in the class database' % name)
            if name in UNSUPPORTED:
                raise HkxError('class %s has incomplete reflection data' % name)
            if db.raw[name]['signature'] != sig:
                raise HkxError('class %s signature %08x, database has %08x'
                               % (name, sig, db.raw[name]['signature']))
            o = Obj(name, src)
            self.objs.append(o)
            self.by_off[src] = o
        self.blocks = {}  # src offset -> Block (shared if two pointers reach the same data)
        self.used = set()  # local/global fixup sources consumed by the walk

    def u32(self, at):
        return U32.unpack_from(self.data, at)[0]

    def read(self):
        for o in self.objs:
            o.vals = self.read_struct(o.cls, o.src_off)
        for o in self.objs:
            self._resolve(o.vals)
        lost = [s for s in self.local if s not in self.used] + \
               [s for s in self.glob if s not in self.used]
        if lost:
            raise HkxError('%d fixups not reached by any member (first at %#x): the class '
                           'layout does not match this file' % (len(lost), lost[0]))
        return self.objs

    def _resolve(self, v):
        if isinstance(v, Ref):
            if v.off not in self.by_off:
                raise HkxError('pointer to %#x, which is not an object' % v.off)
            v.obj = self.by_off[v.off]
        elif isinstance(v, dict):
            for x in v.values():
                self._resolve(x)
        elif isinstance(v, (list, tuple)):
            for x in v:
                self._resolve(x)
        elif isinstance(v, Block) and v.items is not None and not getattr(v, '_r', False):
            for x in v.items:
                self._resolve(x)

    def read_struct(self, cls, base):
        L = self.db.layout(cls)
        vals = {}
        for m in L.members:
            if m.ignored:
                continue
            at = base + m.offset
            if m.arrsize:
                vals[m.name] = [self.read_elem(m.vtype, m.vsubtype, m.cls, m.elem_size,
                                               at + i * m.elem_size) for i in range(m.arrsize)]
            else:
                vals[m.name] = self.read_elem(m.vtype, m.vsubtype, m.cls, m.elem_size, at)
        return vals

    def read_elem(self, vt, sub, cls, size, at):
        if vt == 'TYPE_STRUCT':
            return self.read_struct(cls, at)
        if vt == 'TYPE_POINTER':
            return self.read_ptr(at)
        if vt in ('TYPE_STRINGPTR', 'TYPE_CSTRING'):
            return self.read_str(at)
        if vt == 'TYPE_ARRAY':
            return self.read_array(sub, cls, at, self.u32(at + 8), self.u32(at + 12))
        if vt == 'TYPE_SIMPLEARRAY':
            return self.read_array(sub, cls, at, self.u32(at + 8), None)
        if vt == 'TYPE_VARIANT':
            return (self.read_ptr(at), self.read_ptr(at + 8))
        if vt == 'TYPE_FUNCTIONPOINTER':
            return None
        return self.data[at:at + size]

    def read_ptr(self, at):
        if at in self.glob:
            self.used.add(at)
            return Ref(self.glob[at])
        if at in self.local:
            raise HkxError('pointer at %#x goes to plain data' % at)
        return None

    def read_str(self, at):
        if at not in self.local:
            return None
        self.used.add(at)
        dst = self.local[at]
        if dst in self.blocks:
            return self.blocks[dst]
        b = Block('str', dst)
        b.raw = self.data[dst:self.data.index(b'\0', dst)]
        self.blocks[dst] = b
        return b

    def read_array(self, sub, cls, at, count, cap):
        if at not in self.local:
            if count:
                raise HkxError('array at %#x has %d items but no data pointer' % (at, count))
            b = Block('arr', None)
            b.cap = cap
            b.items, b.elem = [], (sub, cls)
            return b
        self.used.add(at)
        dst = self.local[at]
        if dst in self.blocks:
            return self.blocks[dst]
        b = Block('arr', dst)
        b.count, b.cap, b.elem = count, cap, (sub, cls)
        self.blocks[dst] = b
        if sub == 'TYPE_STRUCT':
            stride = self.db.layout(cls).size
            b.items = [self.read_struct(cls, dst + i * stride) for i in range(count)]
        elif sub == 'TYPE_POINTER':
            b.items = [self.read_ptr(dst + 8 * i) for i in range(count)]
        elif sub in ('TYPE_STRINGPTR', 'TYPE_CSTRING'):
            b.items = [self.read_str(dst + 8 * i) for i in range(count)]
            for it in b.items:
                if it is not None:
                    it.in_array = True
        elif sub == 'TYPE_VARIANT':
            b.items = [(self.read_ptr(dst + 16 * i), self.read_ptr(dst + 16 * i + 8))
                       for i in range(count)]
        elif sub in PRIM and sub not in ('TYPE_ARRAY', 'TYPE_SIMPLEARRAY', 'TYPE_VOID'):
            es = PRIM[sub][0]
            b.raw = self.data[dst:dst + es * count]
        else:
            raise HkxError('array of %s at %#x is not supported' % (sub, at))
        return b


def load(path_or_bytes, db_cache={}):
    buf = path_or_bytes if isinstance(path_or_bytes, (bytes, bytearray)) else \
        open(path_or_bytes, 'rb').read()
    pf = Packfile(buf)
    reuse = pf.rules[2]
    if pf.rules[0] != 8 or pf.rules[1] != 1:
        raise HkxError('layout rules %s: only 64-bit little-endian files are supported'
                       % pf.rules.hex(' '))
    if reuse not in db_cache:
        db_cache[reuse] = ClassDB(reuse_padding=bool(reuse))
    r = Reader(pf, db_cache[reuse])
    r.read()
    return pf, r


# ---------------------------------------------------------------- writer
class Writer:
    """Lay the tree out again with db's rules, packing it the way Havok's own writer does.

    Packing rules (measured on all 7,699 hkx files in the PS5 Skyrim - Animations.bsa, and
    checked by writing every one of them back byte for byte):
      - objects are written in their source order: body on a 16-byte boundary, zero-padded to
        16 after it, then the object's out-of-line data, member by member:
          string  starts on a 2-byte boundary (hkStringPtr keeps a flag in bit 0), then pad 16
          array   storage on a 16-byte boundary, then the items' own out-of-line data in the
                  same way (strings held by an hkArray<hkStringPtr> are packed on 2 bytes), then
                  pad 16 once the array and everything under it are written
      - members marked SERIALIZE_IGNORED are zero, except an ignored hkArray, which is saved as
        empty with capacityAndFlags = 0x80000000 (DONT_DEALLOCATE)
      - padding inside __data__ is 0x00; the fixup tables are padded with 0xFF to 16 bytes
      - local fixups are listed in the order their data was written (= by destination)
      - global fixups follow a depth-first walk of objects in file order, members in
        declaration order, array items at their array's place
      - one virtual fixup (class name) per object, in file order
    """

    def __init__(self, db):
        self.db = db

    def write(self, pf, objs, rules, root_off):
        self.out = bytearray()
        self.pos = {}
        self.referrer = {}
        self.order = []  # blocks in write order
        for o in objs:
            self.align(16)
            self.pos[id(o)] = len(self.out)
            buf = bytearray(self.db.layout(o.cls).size)
            q = []
            self.ser_struct(o.cls, o.vals, buf, 0, len(self.out), q)
            self.out += buf
            self.align(16)
            self.flush(q)
        self.align(16)
        data = bytes(self.out)

        local = []
        for blk in self.order:
            for src in self.referrer[id(blk)]:
                local.append((src, self.pos[id(blk)]))
        self.glob = []
        for o in objs:
            self.walk_struct(o.cls, o.vals, self.pos[id(o)])

        di = pf.idx['__data__']
        name_off = {}
        for off, (name, sig) in pf.classnames.items():
            name_off.setdefault(name, off)

        def table(rows):
            t = bytearray()
            for r in rows:
                t += struct.pack('<%dI' % len(r), *r)
            t += b'\xff' * (rup(len(t), 16) - len(t))
            return bytes(t)
        lt = table(local)
        gt = table([(s, di, d) for s, d in self.glob])
        vt = table([(self.pos[id(o)], pf.idx['__classnames__'], name_off[o.cls]) for o in objs])

        start = pf.sections[di]['start']
        head = bytearray(pf.header)
        head[0x10:0x14] = rules
        root = [o for o in objs if o.src_off == root_off]
        if not root:
            raise HkxError('root object not found')
        struct.pack_into('<I', head, 0x1C, self.pos[id(root[0])])
        out = bytearray(head)
        for i, sh in enumerate(pf.sec_headers):
            sh = bytearray(sh)
            if i == di:
                l = len(data)
                g = l + len(lt)
                v = g + len(gt)
                e = v + len(vt)
                struct.pack_into('<7I', sh, 20, start, l, g, v, e, e, e)
            out += sh
        # classnames + types sections (everything before __data__) are copied as they are
        out += self.pre_data[len(out):start]
        return out, data + lt + gt + vt

    def flush(self, q):
        """Write queued out-of-line data (strings, array storage) in queue order."""
        for blk in q:
            if id(blk) in self.pos:
                continue  # shared data: written once, every pointer gets a fixup
            self.order.append(blk)
            if blk.kind == 'str':
                self.align(2)
                self.pos[id(blk)] = len(self.out)
                self.out += blk.raw + b'\0'
                self.align(2 if blk.in_array else 16)
            else:
                self.align(16)
                self.pos[id(blk)] = len(self.out)
                sub_q = []
                self.out += self.ser_array_data(blk, len(self.out), sub_q)
                self.flush(sub_q)
                self.align(16)

    def align(self, a):
        n = rup(len(self.out), a) - len(self.out)
        self.out += b'\0' * n

    # -- body serialisation (pointers stay zero; fixups say where they go)
    def ser_struct(self, cls, vals, buf, off, base, q):
        for m in self.db.layout(cls).members:
            if m.ignored:
                # Havok saves an ignored hkArray as empty with DONT_DEALLOCATE set
                if m.vtype == 'TYPE_ARRAY':
                    for i in range(max(1, m.arrsize)):
                        struct.pack_into('<I', buf, off + m.offset + i * m.elem_size + 12,
                                         0x80000000)
                continue
            v = vals[m.name]
            if m.arrsize:
                for i in range(m.arrsize):
                    self.ser_elem(m.vtype, m.cls, m.elem_size, v[i], buf,
                                  off + m.offset + i * m.elem_size, base, q)
            else:
                self.ser_elem(m.vtype, m.cls, m.elem_size, v, buf, off + m.offset, base, q)

    def refer(self, blk, src, q):
        self.referrer.setdefault(id(blk), []).append(src)
        q.append(blk)

    def ser_elem(self, vt, cls, size, v, buf, off, base, q):
        if vt == 'TYPE_STRUCT':
            self.ser_struct(cls, v, buf, off, base, q)
        elif vt in ('TYPE_STRINGPTR', 'TYPE_CSTRING'):
            if v is not None:
                self.refer(v, base + off, q)
        elif vt in ('TYPE_ARRAY', 'TYPE_SIMPLEARRAY'):
            n = v.count if v.src_off is not None else 0
            if v.src_off is not None:
                self.refer(v, base + off, q)
            struct.pack_into('<I', buf, off + 8, n)
            if vt == 'TYPE_ARRAY':
                struct.pack_into('<I', buf, off + 12, v.cap if v.cap is not None else n | 0x80000000)
        elif vt in ('TYPE_POINTER', 'TYPE_VARIANT', 'TYPE_FUNCTIONPOINTER'):
            pass
        else:
            buf[off:off + size] = v

    def ser_array_data(self, b, base, q):
        sub, cls = b.elem
        if b.raw is not None:
            return bytes(b.raw)
        if sub == 'TYPE_STRUCT':
            stride = self.db.layout(cls).size
            buf = bytearray(stride * len(b.items))
            for i, it in enumerate(b.items):
                self.ser_struct(cls, it, buf, i * stride, base, q)
            return buf
        es = 16 if sub == 'TYPE_VARIANT' else 8
        buf = bytearray(es * len(b.items))
        if sub in ('TYPE_STRINGPTR', 'TYPE_CSTRING'):
            for i, it in enumerate(b.items):
                if it is not None:
                    self.refer(it, base + 8 * i, q)
        return buf

    # -- global fixups, depth first
    def walk_struct(self, cls, vals, at):
        for m in self.db.layout(cls).members:
            if m.ignored:
                continue
            v = vals[m.name]
            if m.arrsize:
                for i in range(m.arrsize):
                    self.walk(m.vtype, m.vsubtype, m.cls, v[i], at + m.offset + i * m.elem_size)
            else:
                self.walk(m.vtype, m.vsubtype, m.cls, v, at + m.offset)

    def walk(self, vt, sub, cls, v, at):
        if v is None:
            return
        if vt == 'TYPE_POINTER':
            self.glob.append((at, self.pos[id(v.obj)]))
        elif vt == 'TYPE_VARIANT':
            for k, p in enumerate(v):
                if p is not None:
                    self.glob.append((at + 8 * k, self.pos[id(p.obj)]))
        elif vt == 'TYPE_STRUCT':
            self.walk_struct(cls, v, at)
        elif vt in ('TYPE_ARRAY', 'TYPE_SIMPLEARRAY') and v.items and v.src_off is not None:
            p = self.pos[id(v)]
            if sub == 'TYPE_STRUCT':
                stride = self.db.layout(cls).size
                for i, it in enumerate(v.items):
                    self.walk_struct(cls, it, p + i * stride)
            elif sub == 'TYPE_POINTER':
                for i, it in enumerate(v.items):
                    self.walk('TYPE_POINTER', None, None, it, p + 8 * i)
            elif sub == 'TYPE_VARIANT':
                for i, it in enumerate(v.items):
                    self.walk('TYPE_VARIANT', None, None, it, p + 16 * i)


_dbs = {}


def get_db(reuse):
    if reuse not in _dbs:
        _dbs[reuse] = ClassDB(reuse_padding=bool(reuse))
    return _dbs[reuse]


def convert_bytes(buf, to='ps5'):
    pf, r = load(buf, _dbs)
    rules = RULES[to]
    w = Writer(get_db(rules[2]))
    w.pre_data = buf
    if pf.sections[pf.idx['__data__']]['start'] < max(s['start'] for s in pf.sections):
        raise HkxError('__data__ is not the last section')
    root_off = struct.unpack_from('<I', pf.header, 0x1C)[0]
    head, body = w.write(pf, r.objs, rules, root_off)
    return bytes(head) + body


def convert_checked(buf, to='ps5'):
    """Convert, then prove it was lossless: converting the result back must give the same
    bytes as re-packing the input in its own layout."""
    pf = Packfile(buf)
    src = 'ps5' if pf.rules[2] else 'pc'
    out = convert_bytes(buf, to)
    if to != src:
        if convert_bytes(out, src) != convert_bytes(buf, src):
            raise HkxError('conversion is not reversible (internal error)')
    if convert_bytes(out, to) != out:
        raise HkxError('output does not re-pack identically (internal error)')
    return out, src


def describe(path):
    pf, r = load(path, _dbs)
    plat = 'PS5' if pf.rules[2] else 'PC'
    print('%s  layout %s (%s)  %s  %d objects, %d data blocks'
          % (path, pf.rules.hex(' '), plat, pf.version, len(r.objs), len(r.blocks)))
    for o in r.objs:
        extra = ''
        v = o.vals
        if 'duration' in v and 'numberOfTransformTracks' in v:
            dur = struct.unpack('<f', v['duration'])[0]
            extra = '  %.3fs, %d bone tracks, %d float tracks' % (
                dur, struct.unpack('<i', v['numberOfTransformTracks'])[0],
                struct.unpack('<i', v['numberOfFloatTracks'])[0])
        elif o.cls == 'hkaSkeleton':
            extra = '  %r, %d bones' % (v['name'].raw.decode('latin-1') if v['name'] else None,
                                       len(v['bones'].items or []))
        elif o.cls == 'hkaAnimationBinding':
            extra = '  skeleton %r, %d track->bone entries' % (
                v['originalSkeletonName'].raw.decode('latin-1') if v['originalSkeletonName'] else None,
                len(v['transformTrackToBoneIndices'].raw or b'') // 2)
        print('  %6x %s%s' % (o.src_off, o.cls, extra))


def convert_tree(src_dir, out_dir, to):
    """Convert every .hkx under src_dir into the same relative path under out_dir."""
    ok = same = 0
    fails = []
    for dp, _, fs in os.walk(src_dir):
        for f in sorted(fs):
            if not f.lower().endswith('.hkx'):
                continue
            p = os.path.join(dp, f)
            rel = os.path.relpath(p, src_dir)
            dst = os.path.join(out_dir, rel)
            try:
                buf = open(p, 'rb').read()
                out, src = convert_checked(buf, to)
            except Exception as e:  # noqa: BLE001 - keep going, report at the end
                fails.append((rel, '%s: %s' % (type(e).__name__, e)))
                continue
            os.makedirs(os.path.dirname(dst), exist_ok=True)
            open(dst, 'wb').write(out)
            ok += 1
            same += (src == to)
    rep = os.path.join(out_dir, 'hkxconv-report.txt')
    os.makedirs(out_dir, exist_ok=True)
    with open(rep, 'w') as fo:
        fo.write('converted %d files to %s (%d were already %s), %d failed\n'
                 % (ok, to, same, to, len(fails)))
        for rel, why in fails:
            fo.write('FAILED %s  %s\n' % (rel, why))
    print(open(rep).read().rstrip())
    return 1 if fails else 0


def main(argv):
    if not argv or argv[0] in ('-h', '--help'):
        print(__doc__)
        return 0
    cmd = argv[0]
    to = 'ps5'
    if '--to' in argv:
        i = argv.index('--to')
        to = argv[i + 1]
        argv = argv[:i] + argv[i + 2:]
    if to not in RULES:
        raise SystemExit('--to must be ps5 or pc')
    if cmd == 'info':
        for p in argv[1:]:
            describe(p)
    elif cmd == 'convert':
        out, src = convert_checked(open(argv[1], 'rb').read(), to)
        open(argv[2], 'wb').write(out)
        print('%s -> %s: %s layout -> %s layout, %d bytes' % (argv[1], argv[2], src, to, len(out)))
    elif cmd == 'tree':
        return convert_tree(argv[1], argv[2], to)
    elif cmd == 'roundtrip':
        bad = 0
        for p in argv[1:]:
            buf = open(p, 'rb').read()
            pf = Packfile(buf)
            same = 'ps5' if pf.rules[2] else 'pc'
            out = convert_bytes(buf, same)
            if out != buf:
                bad += 1
                n = min(len(out), len(buf))
                d = next((i for i in range(n) if out[i] != buf[i]), n)
                print('DIFF %s at %#x (len %d vs %d)' % (p, d, len(out), len(buf)))
        print(len(argv) - 1 - bad, 'of', len(argv) - 1, 'identical')
        return 1 if bad else 0
    else:
        print(__doc__)
        return 2
    return 0


if __name__ == '__main__':
    sys.exit(main(sys.argv[1:]))
