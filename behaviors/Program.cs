// pandora-cli: run Pandora's Skyrim SE/AE behavior patcher without its window (Mac/Linux).
// Usage: pandora-cli DATA_DIR OUT_DIR [--debug-xml]
//   DATA_DIR: a Skyrim Data-style folder holding Nemesis_Engine/mod/*, Pandora_Engine/mod/* and
//             meshes/actors/**/FNIS_*_List.txt from the animation mods.
//   OUT_DIR:  receives meshes/** (patched behaviors, animationdatasinglefile.txt, ...) and Pandora_Engine/.
// SPDX-License-Identifier: GPL-3.0-only
// Templates come from Pandora's own Pandora_Engine/Skyrim/Template (copied next to the executable).
using System.Reactive.Linq;
using Microsoft.Extensions.DependencyInjection;
using Pandora.API.Patch.Config;
using Pandora.API.Patch.Engine.Config;
using Pandora.API.Patch.IOManagers;
using Pandora.API.Patch.Skyrim64;
using Pandora.API.Patch.Skyrim64.AnimData;
using Pandora.API.Patch.Skyrim64.AnimSetData;
using Pandora.Core.Configuration;
using Pandora.Core.Engine;
using Pandora.Core.Mods;
using Pandora.Core.Mods.Abstractions;
using Pandora.Core.Mods.Providers;
using Pandora.Core.Patch;
using Pandora.Core.Patch.Configs;
using Pandora.Core.Paths;
using Pandora.Core.Paths.Abstractions;
using Pandora.Core.Platform.CreationEngine;
using Pandora.Skyrim;
using Pandora.Skyrim.AnimData;
using Pandora.Skyrim.AnimSetData;
using Pandora.Skyrim.Configuration;
using Pandora.Skyrim.Format.FNIS;
using Pandora.Skyrim.Format.Nemesis;
using Pandora.Skyrim.Format.Pandora;
using Pandora.Skyrim.Patch.IO;
using Pandora.Skyrim.Platform;

sealed class UserPaths(DirectoryInfo data, DirectoryInfo output) : IUserPaths
{
    public DirectoryInfo GameData { get; private set; } = data;
    public DirectoryInfo Output { get; private set; } = output;
    public IObservable<DirectoryInfo> GameDataChanged => Observable.Never<DirectoryInfo>();
    public IObservable<DirectoryInfo> OutputChanged => Observable.Never<DirectoryInfo>();
    public void SetGameData(DirectoryInfo dir) => GameData = dir;
    public void SetOutput(DirectoryInfo dir) => Output = dir;
}
sealed class AppPaths(DirectoryInfo root) : IApplicationPaths
{
    public DirectoryInfo AppDataDirectory => root;
    public DirectoryInfo AssemblyDirectory => root;
    public DirectoryInfo EngineDirectory => new(Path.Join(root.FullName, "Pandora_Engine"));
    public DirectoryInfo TemplateDirectory => new(Path.Join(root.FullName, "Pandora_Engine", "Skyrim", "Template"));
    public FileInfo ConfigFile => new(Path.Join(root.FullName, "Settings.json"));
}
sealed class OutPaths(DirectoryInfo output) : IOutputPaths
{
    public DirectoryInfo PandoraEngineDirectory => output.CreateSubdirectory("Pandora_Engine");
    public DirectoryInfo MeshesDirectory => output.CreateSubdirectory("meshes");
    public FileInfo ActiveModsFile => new(Path.Join(PandoraEngineDirectory.FullName, "ActiveMods.json"));
    public FileInfo PreviousOutputFile => new(Path.Join(PandoraEngineDirectory.FullName, "PreviousOutput.txt"));
}

static class Program
{
    static async Task<int> Main(string[] args)
    {
        if (args.Length < 2) { Console.Error.WriteLine("usage: pandora-cli DATA_DIR OUT_DIR [--debug-xml]"); return 2; }
        var logCfg = new NLog.Config.LoggingConfiguration();
        var logTarget = new NLog.Targets.ConsoleTarget("console") { Layout = "${level:uppercase=true} ${logger:shortName=true}: ${message}${onexception:inner= EXC ${exception:format=tostring}}" };
        logCfg.AddRule(args.Contains("--verbose") ? NLog.LogLevel.Debug : NLog.LogLevel.Info, NLog.LogLevel.Fatal, logTarget);
        NLog.LogManager.Configuration = logCfg;
        var data = new DirectoryInfo(Path.GetFullPath(args[0]));
        var output = new DirectoryInfo(Path.GetFullPath(args[1]));
        bool xml = args.Contains("--debug-xml");
        if (!data.Exists) { Console.Error.WriteLine($"no such folder: {data}"); return 2; }
        output.Create();
        var root = new DirectoryInfo(AppContext.BaseDirectory);
        Environment.CurrentDirectory = root.FullName;   // PackFile.TemplateRootPath is relative to the working directory

        var s = new ServiceCollection();
        s.AddSingleton<IUserPaths>(new UserPaths(data, output));
        s.AddSingleton<IApplicationPaths>(new AppPaths(root));
        s.AddSingleton<IOutputPaths>(new OutPaths(output));
        s.AddSingleton<IEnginePathsFacade, EnginePathsFacade>();

        s.AddSingleton<IModLoaderService, ModLoaderService>();
        s.AddSingleton<IModSettingsService, ModSettingsService>();
        s.AddSingleton<IModInfoProvider, NemesisModInfoProvider>();
        s.AddSingleton<IModInfoProvider, PandoraModInfoProvider>();

        s.AddSingleton<IEngineRunner, EngineRunner>();
        s.AddSingleton<IEngineStateMachine, EngineStateMachine>();
        s.AddSingleton<IPatcherFactory, PatcherFactory>();
        s.AddSingleton<IBehaviourEngine, BehaviourEngine>();
        s.AddSingleton<IEngineConfigurationService, EngineConfigurationService>();
        s.AddSingleton<SkyrimConfiguration>();
        s.AddTransient<IEngineConfiguration>(sp => sp.GetRequiredService<SkyrimConfiguration>());
        s.AddSingleton<Func<SkyrimConfiguration>>(sp => () => sp.GetRequiredService<SkyrimConfiguration>());
        s.AddSingleton<IEngineConfigurationFactory<SkyrimConfiguration>, ConstEngineConfigurationFactory<SkyrimConfiguration>>();
        s.AddSingleton<IGameDescriptor, SkyrimDescriptor>();

        s.AddScoped<IFNISParser, FNISParser>();
        s.AddScoped<IProjectManager, ProjectManager>();
        s.AddScoped<IAnimDataManager, AnimDataManager>();
        s.AddScoped<IAnimSetDataManager, AnimSetDataManager>();
        s.AddScoped<NemesisAssembler>();
        s.AddScoped<PandoraAssembler>();
        s.AddScoped<PandoraBridgedAssembler>();
        s.AddScoped<SkyrimPatcher>();
        s.AddScoped<IPatchAssembler>(sp => sp.GetRequiredService<NemesisAssembler>());
        if (xml) s.AddSingleton<IMetaDataExporter<IPackFile>, DebugPackFileExporter>();
        else s.AddSingleton<IMetaDataExporter<IPackFile>, PackFileExporter>();

        var sp = s.BuildServiceProvider();
        var mods = await sp.GetRequiredService<IModLoaderService>().LoadModsAsync([root, data]);
        foreach (var m in mods) m.Active = true;
        Console.WriteLine($"mods found: {mods.Count}");
        foreach (var m in mods) Console.WriteLine($"  {m.Format,-8} {m.Code,-24} {m.Name}");
        var engine = sp.GetRequiredService<IBehaviourEngine>();
        await engine.SwitchConfigurationAsync(sp.GetRequiredService<IEngineConfigurationFactory<SkyrimConfiguration>>().Create());
        await engine.InitializeAsync();
        var t0 = DateTime.Now;
        var result = await engine.RunAsync(mods.ToList());
        Console.WriteLine($"result: {(result.IsSuccess ? "OK" : "FAILED")} in {(DateTime.Now - t0).TotalSeconds:F1} s: {result.Message}");
        return result.IsSuccess ? 0 : 1;
    }
}
