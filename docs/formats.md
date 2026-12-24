# PS5 Skyrim file formats

## Havok `.hkx`

Binary packfiles, version `hk_2010.2.0-r1`, 64-bit little-endian, the same as PC SE. The layout rules are in header bytes
`0x10..0x13`: pointer size, little-endian flag, *reuse padding*, *empty base class optimisation*.

| | Bytes | A derived class's members start at |
| --- | --- | --- |
| PC (MSVC) | `08 01 00 01` | `sizeof(base)` |
| PS5 (clang, Itanium ABI) | `08 01 01 01` | the end of the base's last member |

`hklayout.py` computes both from the class descriptions. With the MSVC rule it reproduces the known PC offsets for 676 of
678 classes. The other two (`hkpWorld`, `hkpCompressedMeshShape`) have members missing from the descriptions, so the
converter refuses them. Some classes inherit from interfaces the descriptions leave out; those hidden vtable pointers are
listed in `HIDDEN_BASES`.

The rules for packing objects, strings, arrays and fixup tables are in the `Writer` docstring in `hkxconv.py`. They were
measured on the game's own files and checked by rewriting all 7,699 of them byte for byte.

Not converted: 32-bit files from the 2011 game (`04 01 00 01`), and Havok's text form (XML). XML has no layout to convert,
and the PS5 game contains Havok's `hkXmlPackfileReader`, so `convert_mod.py` keeps those files as they are. We haven't
confirmed that they play.

## Textures

Files named `.dds` in the console's archives are GNF:

| Offset | Content |
| --- | --- |
| 0x00 | `GNF `, then u32 `0xff8` (the data starts at 0x1000) |
| 0x08 | `04 01 0c 00`, then u32 file size |
| 0x10 | An RDNA image descriptor (T#), 8 dwords: format in dword 1, width and height in 1 and 2, last mip and tiling mode in 3, data size in 7 |
| 0x1000 | Pixels, tiled GFX10 `SW_4KB_S` |

- Tiling works on 4 KB blocks, and inside a block x and y bits interleave in a fixed pattern that depends on the
  element size.
- **Mips are stored smallest first.** The small ones share one 4 KB block at the start, and mip 0 is last. A texture with
  one level has no shared block.
- Cube maps are six complete mip chains, one after the other, with descriptor type 11.
- **Every GPU texture we checked in the game is sRGB**, including normal and specular maps. BC4 and BC5 have no sRGB
  form and stay as they are.
- **Tint masks are the exception: leave them as DDS.** The CPU reads those, and the game ships them that way.
- Uncompressed 24-bit, L8 and L8A8 textures have no matching format, so `gnf.py` widens them to RGBA8.
- For a texture whose sides aren't powers of two, `gnf.py` keeps the top level only.

`gnf.py` turned vanilla textures into DDS and back with every byte the same, header included.

## Meshes

NIF 20.2.0.7, user 12, stream 100: the PC SE format. Stream 83 is the 2011 game's.

## Audio

All of the game's own audio is **ATRAC9**. We found no PCM or xWMA in its archives.

- Sounds and music: `.at9`, 48 kHz.
- Voices: `.fuz`, laid out as on PC: `FUZE`, u32 1, u32 lip size, lip data, then the audio. The audio is a RIFF file with
  mono ATRAC9 at 48 kHz, 72 kb/s, 192-byte blocks.

Voice lines rebuilt that way play in the game, from any loaded archive. Mod audio left as xWMA or WAV is silent.

There's no tool for that step here. We made ours with the ATRAC9 encoder in
[PSGFX](https://github.com/elripalda/psgfx) (GPL-3.0), after decoding with ffmpeg.

### When ffmpeg can't read a mod's voices

ffmpeg fails on some xWMA speech with `next_block_len_bits out of range`. An xWMA file leaves out WMA v2's decoder
settings, so ffmpeg assumes `flags2 = 0x1f`. For low-bitrate speech that's wrong. With `0x17` every file we have decodes
to its exact length, and files that already worked come out bit-identical. In one archive of 30,584 lines, 27,471 failed
before and none after. `audio/xwma2wav.py` rewraps a file with the right setting, without re-encoding it.

## Archives

BSA version 105, as on PC. Compressed entries are a u32 original size and one LZ4 frame. The game's own animation archive
uses 64 KB linked blocks with no frame checksum, and `bsa105w.py --lz4` writes the same.
