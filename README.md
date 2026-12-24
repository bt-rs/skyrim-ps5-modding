# Modding Skyrim on a PS5

Tools and notes for running PC Skyrim Special Edition mods on the PS5 version of the game. No game files, no exploit
and no mods are in here: you need your own copy of Skyrim, a console that already runs homebrew, and mods you're
allowed to use.

The short version of what we found: **the PS5 game loads ordinary PC plugins from its own Creations folder**, with a
`Plugins.txt` just like the PC. Scripts and SE meshes work untouched. The other file types load only after converting,
because Bethesda built them for a different compiler, GPU and audio chip:

| Mod file | On the PS5 | Tool here |
| --- | --- | --- |
| Plugins (`.esp`, `.esm`, `.esl`), Papyrus `.pex` | same as PC | none needed |
| SE meshes (`.nif`, stream 100) | same as PC | none needed |
| LE meshes (`.nif`, stream 83) | can crash the game | [`meshes/nifconv`](meshes) |
| Skeletons, animations, behavior graphs (`.hkx`) | same Havok version, different struct layout | [`hkx/hkxconv.py`](hkx) |
| Textures (`.dds`) | GNF inside, GFX10 tiling. A PC DDS renders black | [`textures/gnf.py`](textures) |
| Archives (`.bsa` v105) | same format, one per plugin | [`archives/`](archives) |
| Voices and sounds (`.fuz`, `.xwm`, `.wav`) | ATRAC9 only | [notes](docs/formats.md#audio), and [`audio/xwma2wav.py`](audio) for files ffmpeg can't read |
| SKSE plugins (`.dll`) | don't exist on PS5 | none |

- **[How to get mods into the game](docs/mod-route.md)**: where files go, load order, archive priority, saves, and
  the traps that cost us hours.
- **[File formats](docs/formats.md)**: what differs from PC, down to the bytes.

Everything was worked out on PS5 Skyrim **01.001.010** (engine 1.6.1158) in December 2026, on a load order of about
110 plugins. Other versions are untested.

## Convert a mod

You need [Python](https://www.python.org/downloads/) 3.9 or newer, and this repo: green **Code** button, **Download
ZIP**, unpack it. Then open a terminal in the unpacked folder.

**Windows** (in File Explorer, click the address bar of that folder, type `powershell`, press Enter):

```powershell
py -m pip install numpy lz4
py convert_mod.py "C:\Users\you\Downloads\Some Mod.7z"
```

**Mac and Linux:**

```bash
python3 -m venv .venv && . .venv/bin/activate
pip install numpy lz4
python3 convert_mod.py ~/Downloads/"Some Mod.7z"
```

It takes a `.zip`, `.7z`, `.rar` or an unpacked folder. (On Windows, `.7z` and `.rar` may need
[7-Zip](https://www.7-zip.org) installed.) You get a new folder, `Some Mod (PS5)`:

| File | What to do with it |
| --- | --- |
| `data/` | copy what's inside to the console's `download0/data/` |
| `add-to-Plugins.txt` | add these lines to the console's `Plugins.txt` |
| `report.txt` | what was converted, what was left out, and why |

[**Getting it onto the console, step by step**](docs/mod-route.md#your-first-mod)

If something in the mod can't work on a PS5 (SKSE plugins, mod voices, meshes from the 2011 game), it says so instead of
leaving you to find out in the game. Mods with an installer that asks questions need installing in Mod Organizer 2 or
Vortex first; then give it the installed mod's folder.

**What's been tested:** the output is identical on Windows, Linux and Mac, checked
[on every change](../../actions/workflows/tests.yml). On six real mods, all 2,326 files it had in common with our
original scripts came out the same, byte for byte, and those scripts built the setup we play on. We haven't yet loaded an
archive made by this exact command on a console.

**Do you need this at all?** Since the August 2026 update (1.001.011), mods on Bethesda's own Creations menu can reportedly
include new meshes, textures and sounds on PS5. If the mod you want is there, that's the easy way and needs no jailbreak.
This is for mods that aren't there. The reports we read don't mention animations either way. We haven't tested 1.001.011.

## The separate tools

`convert_mod.py` runs these for you. They also work alone:

```bash
python3 hkx/hkxconv.py tree MOD/meshes OUT/meshes                      # animations, PC layout to PS5 layout
python3 textures/gnf.py fromdds body_d.dds OUT/textures/body_d.dds --srgb   # one texture
python3 archives/bsa105w.py OUT MyMod.bsa                              # pack a folder
```

## Why the animations needed a converter

PC and PS5 Skyrim use the same Havok version, the same classes and the same class signatures. What differs is where the
C++ compiler puts a derived class's first member. Microsoft's compiler starts it after `sizeof(base)`. The PS5's clang
follows the Itanium ABI and reuses the base's tail padding:

```
hkReferencedObject     8-byte vtable pointer + two 16-bit fields = 12 bytes used, 16 with padding

hkaAnimation::type     PC: offset 16      PS5: offset 12
hkpConvexShape::radius PC: offset 32      PS5: offset 28     (every capsule in every ragdoll)
```

Four header bytes say which rules a file uses (`08 01 00 01` on PC, `08 01 01 01` on PS5), but changing them alone gives
garbage: every object after the first moves. So `hkxconv` works out both layouts from the class descriptions, reads each
object through one and writes it through the other, then converts the result back and compares it with the input. It
doesn't write a file that fails that check.

| Test | Files | Result |
| --- | --- | --- |
| Every `.hkx` in the PS5 game's animation archive, read and rewritten | 7,699 | byte-identical |
| The same files, PS5 to PC and back | 7,699 | byte-identical |
| PC mod files, round trip and PC to PS5 to PC | 2,982 | byte-identical |
| PC copies of vanilla files, converted, against Bethesda's own PS5 files | 8 | byte-identical |
| Every binary `.hkx` in 23 mods | 12,159 | all convert |

Converted skeletons, animations and patched behavior graphs then worked in the game.

## Tests

```bash
python3 tests/test_tools.py
python3 tests/test_convert_mod.py
```

They build their own inputs, so no game files are needed. `python3 hkx/check_folder.py DIR --cross` runs the byte-exact
check on a folder of your own `.hkx` files.

## Licence

MIT, except [`meshes/`](meshes), which is GPL-3.0 because it links [nifly](https://github.com/ousnius/nifly), and
[`behaviors/`](behaviors), which is GPL-3.0 because it drives
[Pandora](https://github.com/Monitor221hz/Pandora-Behaviour-Engine-Plus). Class data and tiling tables come from
serde-hkx and AMD's addrlib: see [THIRD_PARTY.md](THIRD_PARTY.md).

Not affiliated with Bethesda, Sony or Havok. Written with [Claude Code](https://claude.com/claude-code).
