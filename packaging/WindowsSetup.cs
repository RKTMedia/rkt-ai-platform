using System;
using System.IO;
using System.IO.Compression;
using System.Diagnostics;
using System.Reflection;

class WindowsSetup {
    static int Main(string[] args) {
        try {
            string component = typeof(WindowsSetup).Assembly.GetName().Name.Split('-')[2];
            string dir = Path.Combine(Environment.GetFolderPath(Environment.SpecialFolder.LocalApplicationData),
                                      "RKT AI", component);
            if (args.Length != 0 && !(args.Length == 1 && args[0] == "--silent"))
                throw new ArgumentException("Expected --silent or no arguments");
            if (args.Length == 0) {
                Console.WriteLine("Install to " + dir + "? Requires Python 3.10+ and internet for pip.");
                if (component == "Client") Console.WriteLine("Adds Desktop, Start menu and Startup shortcuts.");
                Console.Write("Enter yes to install: ");
                if (Console.ReadLine() != "yes") return 2;
            }
            if (Directory.Exists(dir) && Directory.GetFileSystemEntries(dir).Length > 0)
                throw new IOException("Destination is not empty. No files replaced: " + dir);
            Directory.CreateDirectory(dir);
            using (Stream stream = Assembly.GetExecutingAssembly().GetManifestResourceStream("payload"))
            using (ZipArchive archive = new ZipArchive(stream)) {
                foreach (ZipArchiveEntry entry in archive.Entries) {
                    string path = Path.GetFullPath(Path.Combine(dir, entry.FullName));
                    if (!path.StartsWith(dir + Path.DirectorySeparatorChar, StringComparison.OrdinalIgnoreCase))
                        throw new IOException("Invalid package path");
                    Directory.CreateDirectory(Path.GetDirectoryName(path));
                    using (var file = new FileStream(path, FileMode.CreateNew, FileAccess.Write))
                    using (var input = entry.Open()) input.CopyTo(file);
                }
            }
            string flags = component == "Server" ? " -NoLaunch -AgentRoot .\\Agent" :
                           component == "Client" ? " -NoLaunch" : "";
            string shell = Path.Combine(Environment.SystemDirectory, @"WindowsPowerShell\v1.0\powershell.exe");
            var start = new ProcessStartInfo(shell, "-NoProfile -NonInteractive -ExecutionPolicy RemoteSigned -File .\\Install.ps1" + flags);
            start.WorkingDirectory = dir;
            start.UseShellExecute = false;
            using (var p = Process.Start(start)) {
                p.WaitForExit();
                if (p.ExitCode != 0) throw new Exception("Install.ps1 failed. Review the error above.");
            }
            Console.WriteLine("Installed: " + dir);
            return 0;
        } catch (Exception e) {
            Console.Error.WriteLine(e.Message);
            if (args.Length == 0) Console.ReadLine();
            return 1;
        }
    }
}
