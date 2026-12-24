// Part of pandora-unix-paths.patch. Pandora's data uses Windows paths ("actors\character\..."), and .NET on
// macOS/Linux does not treat '\' as a separator. Every filesystem path Pandora builds goes through here.
using System.IO;
using System.Linq;

public static class PathX
{
    static readonly bool Nix = Path.DirectorySeparatorChar == '/';
    public static string N(string p) => Nix && p != null ? p.Replace('\\', '/') : p;
    public static string Join(params string[] p) => Path.Join(p.Select(N).ToArray());
    public static string Join(string a, string b) => Path.Join(N(a), N(b));
    public static string Join(string a, string b, string c) => Path.Join(N(a), N(b), N(c));
    public static string Join(string a, string b, string c, string d) => Path.Join(N(a), N(b), N(c), N(d));
    public static string Combine(params string[] p) => Path.Combine(p.Select(N).ToArray());
    public static string Combine(string a, string b) => Path.Combine(N(a), N(b));
    public static string Combine(string a, string b, string c) => Path.Combine(N(a), N(b), N(c));
    public static string GetFileName(string p) => Path.GetFileName(N(p));
    public static string GetFileNameWithoutExtension(string p) => Path.GetFileNameWithoutExtension(N(p));
    public static string GetDirectoryName(string p) => Path.GetDirectoryName(N(p));
    public static string GetFullPath(string p) => Path.GetFullPath(N(p));
    public static string GetRelativePath(string a, string b) => Path.GetRelativePath(N(a), N(b));
    public static FileInfo File(string p) => new FileInfo(N(p));
    public static DirectoryInfo Dir(string p) => new DirectoryInfo(N(p));
}
