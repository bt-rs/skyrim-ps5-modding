"""Havok hk_2010.2.0-r1 class layouts for 64-bit targets.

Two rule sets (packfile header bytes 0x10..0x13 = bytesInPointer, littleEndian,
reusePaddingOptimization, emptyBaseClassOptimization):

  PC  (MSVC x64)       08 01 00 01   a derived class starts after sizeof(base)
  PS5 (clang, Itanium) 08 01 01 01   a derived class starts after dsize(base), the end of the
                                     base's last member, so it can reuse the base's tail padding

Example: hkReferencedObject is vptr(8) + memSizeAndFlags(2) + referenceCount(2): dsize 12,
sizeof 16. hkaAnimation's first member (an int32 enum) sits at 16 on PC and at 12 on PS5.
"""
import json, os

PRIM = {  # vtype: (size, align) on a 64-bit target
    'TYPE_VOID': (0, 1), 'TYPE_BOOL': (1, 1), 'TYPE_CHAR': (1, 1), 'TYPE_INT8': (1, 1),
    'TYPE_UINT8': (1, 1), 'TYPE_INT16': (2, 2), 'TYPE_UINT16': (2, 2), 'TYPE_HALF': (2, 2),
    'TYPE_INT32': (4, 4), 'TYPE_UINT32': (4, 4), 'TYPE_REAL': (4, 4),
    'TYPE_INT64': (8, 8), 'TYPE_UINT64': (8, 8), 'TYPE_ULONG': (8, 8),
    'TYPE_VECTOR4': (16, 16), 'TYPE_QUATERNION': (16, 16),
    'TYPE_MATRIX3': (48, 16), 'TYPE_ROTATION': (48, 16), 'TYPE_QSTRANSFORM': (48, 16),
    'TYPE_MATRIX4': (64, 16), 'TYPE_TRANSFORM': (64, 16),
    'TYPE_POINTER': (8, 8), 'TYPE_FUNCTIONPOINTER': (8, 8), 'TYPE_CSTRING': (8, 8),
    'TYPE_STRINGPTR': (8, 8), 'TYPE_ARRAY': (16, 8), 'TYPE_VARIANT': (16, 8),
    'TYPE_SIMPLEARRAY': (12, 8),  # T* + int: 12 bytes, pointer-aligned (two plain C++ members)
}
STORAGE = ('TYPE_ENUM', 'TYPE_FLAGS')  # stored as their vsubtype

RULES = {'pc': bytes([8, 1, 0, 1]), 'ps5': bytes([8, 1, 1, 1])}

# Secondary base classes that are only a vtable pointer (interfaces such as hkpShapeContainer or
# hkpContactListener). The reflection data leaves them out, so they are added here: each one is
# 8 bytes placed after the primary base. Counts come from the gaps in the PC offset dump.
HIDDEN_BASES = {
    'hkpShapeCollection': 1,            # hkpShapeContainer
    'hkpConvexListShape': 1,            # hkpShapeContainer
    'hkpCollisionFilter': 4,            # 4 filter interfaces
    'hkpConstrainedSystemFilter': 1,    # hkpConstraintListener
    'hkpConstraintCollisionFilter': 1,  # hkpConstraintListener
    'hkpDisableEntityCollisionFilter': 1,  # hkpEntityListener
    'hkpRemoveTerminalsMoppModifier': 1,   # hkpMoppModifier
    'hkpTriggerVolume': 3,              # listener interfaces
    'BSRagdollContactListenerModifier': 1,  # hkpContactListener
}
# Classes whose reflection data is known to be incomplete: refuse to convert them.
UNSUPPORTED = {'hkpWorld', 'hkpCompressedMeshShape'}  # trailing members missing


def rup(x, a):
    return (x + a - 1) // a * a


class Member:
    __slots__ = ('name', 'vtype', 'vsubtype', 'cls', 'arrsize', 'flags', 'ignored', 'offset',
                 'size', 'align', 'elem_size', 'pc_offset', 'ctype')

    def __repr__(self):
        return '<%s %s @%d +%d>' % (self.name, self.vtype, self.offset, self.size)


class Layout:
    """One class's layout under one rule set. members includes inherited ones, in memory order."""
    __slots__ = ('name', 'members', 'size', 'align', 'dsize', 'vtable', 'signature', 'parent')


class ClassDB:
    def __init__(self, path=None, reuse_padding=True):
        path = path or os.path.join(os.path.dirname(os.path.abspath(__file__)), 'hkclasses.json')
        with open(path) as f:
            self.raw = json.load(f)
        self.reuse = reuse_padding
        self.cache = {}

    def __contains__(self, name):
        return name in self.raw

    def type_info(self, m):
        """(size, align) of one element of member m (before arrsize)."""
        vt = m['vtype']
        if vt == 'TYPE_STRUCT':
            l = self.layout(m['class_ref'])
            return l.size, l.align
        if vt in STORAGE:
            return PRIM[m['vsubtype']]
        if vt in PRIM:
            return PRIM[vt]
        raise KeyError('no size for %s (%s)' % (vt, m.get('ctype')))

    def layout(self, name):
        if name in self.cache:
            return self.cache[name]
        c = self.raw[name]
        L = Layout()
        L.name, L.vtable, L.signature, L.parent = name, c['vtable'], c['signature'], c.get('parent')
        members, align = [], 1
        if L.parent:
            P = self.layout(L.parent)
            members = list(P.members)
            align = P.align
            off = P.dsize if self.reuse else P.size
        elif c['vtable']:
            off, align = 8, 8
        else:
            off = 0
        for _ in range(HIDDEN_BASES.get(name, 0)):
            off = rup(off, 8) + 8
            align = max(align, 8)
        for jm in c['members']:
            m = Member()
            m.name, m.vtype, m.vsubtype = jm['name'], jm['vtype'], jm['vsubtype']
            m.cls, m.ctype = jm.get('class_ref'), jm.get('ctype')
            m.arrsize, m.flags = jm['arrsize'], jm['flags']
            m.ignored = 'SERIALIZE_IGNORED' in m.flags
            m.pc_offset = jm['offset_x86_64']
            es, al = self.type_info(jm)
            if 'ALIGN_16' in m.flags:
                al = max(al, 16)
            elif 'ALIGN_8' in m.flags:
                al = max(al, 8)
            off = rup(off, al)
            m.offset, m.elem_size, m.align = off, es, al
            m.size = es * max(1, m.arrsize)
            off += m.size
            align = max(align, al)
            members.append(m)
        L.members = members
        L.dsize = off
        L.align = align
        L.size = rup(max(off, 1), align)
        self.cache[name] = L
        return L


def check_against_pc(dbpath=None):
    """Compute the MSVC layout of every class and compare with the dumped PC offsets."""
    db = ClassDB(dbpath, reuse_padding=False)
    bad = []
    for name in sorted(db.raw):
        L = db.layout(name)
        own = {m['name'] for m in db.raw[name]['members']}
        errs = [(m.name, m.offset, m.pc_offset) for m in L.members
                if m.name in own and m.offset != m.pc_offset]
        if L.size != db.raw[name]['size_x86_64'] or errs:
            bad.append((name, L.size, db.raw[name]['size_x86_64'], errs[:4]))
    return db, bad


if __name__ == '__main__':
    db, bad = check_against_pc()
    print(len(db.raw), 'classes,', len(bad), 'differ from the PC dump')
    for b in bad:
        print(' ', b)
