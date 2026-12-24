#!/usr/bin/env python3
"""Make xWMA voice files decodable by ffmpeg when it fails with "next_block_len_bits out of range".

    python3 xwma2wav.py IN(.xwm|.fuz) OUT.wav        then: ffmpeg -i OUT.wav ...

Nothing is re-encoded. An xWMA file doesn't carry the WMA v2 decoder settings (its "extradata"), so ffmpeg's xwma
reader has to make them up and always uses flags2 = 0x1f. Bits 3-4 of flags2 say how many block sizes the stream
switches between. 0x1f is right often enough to go unnoticed: at higher bitrates a cap on the frame length hides the
difference. Low-bitrate speech (32 kHz at 20 kb/s, common in Skyrim voice archives) hits it and decodes to nothing.

This puts the same audio data in a WAV header that says flags2 = 0x17. On one Skyrim mod's archive that took
27,471 of 30,584 voice lines from failing to decoding, each to the exact sample count in the file's own dpds table.
On files where 0x1f already worked, the output was bit-identical.
"""
import struct
import sys

FLAGS2 = 0x17
WMAV2 = 0x161


def fuz_audio(d):
    """The audio part of a .fuz (FUZE v1: magic, version, lip size, lip data, audio)."""
    lip = struct.unpack_from('<I', d, 8)[0]
    return d[12 + lip:]


def xwma_to_wav(d):
    """RIFF WAVE bytes holding the same WMA v2 stream, or ValueError if this isn't WMA v2 xWMA."""
    if d[:4] == b'FUZE':
        d = fuz_audio(d)
    if d[:4] != b'RIFF' or d[8:12] != b'XWMA':
        raise ValueError('not an xWMA file')
    o, chunks = 12, {}
    while o + 8 <= len(d):
        cid, n = d[o:o + 4], struct.unpack_from('<I', d, o + 4)[0]
        chunks[cid] = d[o + 8:o + 8 + n]
        o += 8 + n + (n & 1)
    fmt, data = chunks.get(b'fmt '), chunks.get(b'data')
    if not fmt or data is None or len(fmt) < 16:
        raise ValueError('no fmt or data chunk')
    if struct.unpack_from('<H', fmt, 0)[0] != WMAV2:
        raise ValueError('not WMA v2 (format tag %#x)' % struct.unpack_from('<H', fmt, 0)[0])
    # WAVEFORMATEX with 6 bytes of WMA v2 extradata: dwSamplesPerBlock (unused), wEncodeOptions = flags2
    f = fmt[:16] + struct.pack('<HIH', 6, 0, FLAGS2)
    body = b'WAVE' + b'fmt ' + struct.pack('<I', len(f)) + f + b'data' + struct.pack('<I', len(data)) + data
    body += b'\0' * (len(data) & 1)
    return b'RIFF' + struct.pack('<I', len(body)) + body


def main():
    if len(sys.argv) != 3:
        sys.exit(__doc__)
    with open(sys.argv[1], 'rb') as f:
        out = xwma_to_wav(f.read())
    with open(sys.argv[2], 'wb') as f:
        f.write(out)


if __name__ == '__main__':
    main()
