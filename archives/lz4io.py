"""LZ4 frames for the archive tools: the Python lz4 package if it's installed, else the lz4 command-line tool.

    python3 -m pip install lz4

Both write the same bytes with these options (level 12, 64 KB linked blocks, no checksum), which is what the PS5's own
Skyrim - Animations.bsa uses."""
import shutil
import subprocess
import sys

try:
    import lz4.frame as _frame
except ImportError:
    _frame = None

HELP = ('This needs LZ4. Install it with:  %s -m pip install lz4' % ('py' if sys.platform == 'win32' else 'python3'))


def available():
    return _frame is not None or shutil.which('lz4') is not None


def _tool(args, data):
    if not shutil.which('lz4'):
        raise SystemExit(HELP)
    return subprocess.run(['lz4'] + args, input=data, capture_output=True, check=True).stdout


def pack(raw):
    raw = bytes(raw)
    if _frame:
        return _frame.compress(raw, compression_level=12, block_size=_frame.BLOCKSIZE_MAX64KB, block_linked=True,
                               content_checksum=False, store_size=False)
    return _tool(['-12', '-B4', '-BD', '--no-frame-crc', '-c', '-q'], raw)


def unpack(frame):
    frame = bytes(frame)
    return _frame.decompress(frame) if _frame else _tool(['-d', '-c', '-q'], frame)
