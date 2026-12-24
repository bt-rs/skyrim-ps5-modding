# Getting mods into PS5 Skyrim

What we measured on PS5 Skyrim 01.001.010 (`PPSA03747`). It assumes a console that already runs homebrew, with an FTP
server on it.

## Where files go

The game has a folder for Creations, and it reads plain PC mods from it.

- Inside the game the folder is `/download0/`. Over FTP it's `/mnt/sandbox/PPSA03747_000/download0/`, **and only while
  the game is running**.
- Plugins and archives go in `download0/data/`.
- `download0/Plugins.txt` works like the PC file. Keep its two header lines, then one `*Name.esp` per active plugin, in
  load order. The game keeps lines you add.

**The upload trap.** When the game closes, that sandbox path disappears. A client told to create missing folders
(`curl --ftp-create-dirs`, for example) then builds an empty copy in the console's memory and reports success: one of
our archives "uploaded" and wasn't there. Check that a file you know is in `data/` is still visible before each upload,
and compare sizes after.

Changes take effect at the next start of the game.

## Archives

- **One `<Plugin>.bsa` per plugin**, with meshes, textures, scripts and everything else mixed together. The engine
  contains the string for `<Plugin> - textures.bsa`, but never opened ours, and Bethesda's own add-ons on the console use
  one mixed archive.
- We split anything over about 1.9 GB into extra archives, each loaded by its own empty plugin.
- LZ4-compressed meshes, animations and textures work. **Sounds that are compressed inside an archive don't play.**
  `bsasplit.py` makes that split for you.
- **Use archives, not loose files.** The mod area is case-sensitive, so a loose file must match the exact case the engine
  asks for (it wants `STRINGS/..._ENGLISH.DLSTRINGS`, not `Strings/...`). Lookups inside an archive ignore case.
- Loose files also waste space. 4,105 small ones cost about 314 MB more than their size, because each takes a whole
  cluster.

## Which archive wins

When two plugins' archives hold the same file, the PS5 behaves as if it loads **all full plugins' archives in list order,
then all light plugins' archives in list order**, and the last one wins. A light (ESL-flagged) plugin early in the list
beats a full plugin after it. That surprised us: patches near the end of the list were being ignored.

So make a plugin that must override others **light, and put it last**.

We worked this out from which of several conflicting files showed up in the game, not from the engine's code.

## Space

- The mod area's size comes from `downloadDataSize` in the game's `param.json` when the title is registered. 16384
  (16 GiB) works. 32768 stops the game from launching with error `0x80a40087`. We didn't try sizes in between.
- Deleting a file the running game has open frees nothing until the game restarts.

## Meshes made for the 2011 game

If the game crashes when you walk into an area with modded NPCs, look for LE-format meshes. We caught one crash in the
loader for NPC faces (`FaceGenData\FaceGeom`): it read a 2011-format face as if it were an SE one and followed a garbage
pointer. Thirteen of our mods, published as SE, shipped 355 such files. Converting them all fixed the crash.

```bash
nifconv info FILE.nif            # stream 83 = LE, 100 = SE
nifconv conv IN.nif OUT.nif --head     # --head for faces and other head parts
```

## Animation mods

FNIS and Nemesis mods need their animations registered in the behavior graphs. [Pandora](https://github.com/Monitor221hz/Pandora-Behaviour-Engine-Plus)
does that, and its output is PC layout, so run it through `hkxconv` afterwards. [`behaviors/`](../behaviors) has a small
program that runs Pandora without its window, on a Mac or Linux.

- **One missing or unreadable behavior file leaves every character in a T-pose.** That's the first thing to check.
- `hkbBehaviorGraph::numStaticNodes` is a 16-bit count, and this build reads it back as *signed*. By our reading of the
  code, a character whose graph passes 32,767 nodes makes the size negative and crashes on load. It's the same limit that
  SSE Engine Fixes removes on PC. We stay under it, so we haven't seen that crash ourselves.

## Saves

- A save remembers the load order it was made with. If yours has changed, the game asks which to use. Pick
  **Current**. Picking the save's own list rewrites `Plugins.txt` and switches your newer mods off.
- Inside a decrypted PS5 save, `SAVEDATA.DAT` is a plain Skyrim SE `.ess` (version 12, LZ4).
- Raw PS4 saves imported with their key files showed as corrupted. The PS5 couldn't open them.
- An active plugin whose archive is missing can hang New Game.

## What doesn't work

- **SKSE plugins.** They're Windows DLLs. A mod that needs one loads, and the parts that call it do nothing.
- **Physics hair and cloth (SMP).** There's no physics plugin to move it. It needs a version with a normal skinned rig.
