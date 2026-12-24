# Pandora without its window

[Pandora Behaviour Engine+](https://github.com/Monitor221hz/Pandora-Behaviour-Engine-Plus) adds FNIS and Nemesis
animation mods to Skyrim's behavior graphs. It's a Windows program. This runs its engine from the command line on a Mac
(Linux should work too, but we haven't tried it).

```bash
./build.sh                    # needs git and the .NET 10 SDK
bin/Release/net10.0/PandoraCli DATA_DIR OUT_DIR [--verbose] [--debug-xml]
python3 ../hkx/hkxconv.py tree OUT_DIR/meshes PS5_DIR/meshes      # Pandora writes PC layout
```

`DATA_DIR` is a Skyrim `Data`-style folder with your mods' `Nemesis_Engine/mod/*`, `Pandora_Engine/mod/*`, and for FNIS
mods both `FNIS_<mod>_List.txt` and the mod's own `FNIS_<mod>_Behavior.hkx`. Every mod it finds is switched on. Leave
FNIS itself out, since Pandora replaces it.

- **Start the `PandoraCli` program, not `dotnet PandoraCli.dll`.** Pandora looks for its templates beside the running
  program.
- **Two runs on the same input give different files.** Pandora reads FNIS lists in parallel, so animations and events
  come out in a different order each time. Compare builds by their contents, not byte for byte.

The patch is needed because Pandora's data holds Windows paths (`actors\character\...`), and .NET only treats `\` as a
separator on Windows. A version of that fix for the current code is
[on a branch here](https://github.com/bt-rs/Pandora-Behaviour-Engine-Plus/tree/fix/unix-path-separators).

GPL-3.0, like Pandora.
