#!/usr/bin/env python3
"""Check a folder of your own .hkx files: read each one and write it back in its own layout.

  python3 -I check_folder.py DIR [--cross]

Pass = byte-identical output. That proves the layout rules for every class in those files:
the writer only emits values it understood (pointers, padding and SERIALIZE_IGNORED members are
regenerated, not copied), so a wrong member offset or class size shows up as a difference.

--cross also converts each file to the other platform and back (PS5 -> PC -> PS5) and checks
that the result is identical again.
"""
import collections, os, sys, time

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import hkxconv  # noqa: E402


def main(root, cross):
    t = time.time()
    n = ok = 0
    errs = collections.Counter()
    first = {}
    classes = collections.Counter()
    for dp, _, fs in os.walk(root):
        for f in sorted(fs):
            if not f.lower().endswith('.hkx'):
                continue
            p = os.path.join(dp, f)
            n += 1
            buf = open(p, 'rb').read()
            try:
                pf, r = hkxconv.load(buf, hkxconv._dbs)
                for o in r.objs:
                    classes[o.cls] += 1
                own = 'ps5' if pf.rules[2] else 'pc'
                out = hkxconv.convert_bytes(buf, own)
                if out != buf:
                    raise hkxconv.HkxError('round trip differs')
                if cross:
                    other = 'pc' if own == 'ps5' else 'ps5'
                    back = hkxconv.convert_bytes(hkxconv.convert_bytes(buf, other), own)
                    if back != buf:
                        raise hkxconv.HkxError('cross round trip differs')
                ok += 1
            except Exception as e:  # noqa: BLE001 - report every failure kind
                k = '%s: %s' % (type(e).__name__, str(e)[:100])
                errs[k] += 1
                first.setdefault(k, p)
    print('%d files, %d identical, %d failed, %.1fs' % (n, ok, n - ok, time.time() - t))
    for k, c in errs.most_common():
        print('  %5d  %s\n         e.g. %s' % (c, k, first[k]))
    print('%d classes seen' % len(classes))
    return 0 if ok == n else 1


if __name__ == '__main__':
    args = [a for a in sys.argv[1:] if not a.startswith('--')]
    sys.exit(main(args[0], '--cross' in sys.argv))
