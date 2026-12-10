using System.Security.Principal;
using System.Diagnostics;

namespace Avbd;

internal static class Program
{
    [STAThread]
    private static int Main(string[] args)
    {
        ApplicationConfiguration.Initialize();
        if (args.Length == 2 && args[0] == "--gui-smoke")
            return GuiSmoke.Run(args[1]);

        var sid = WindowsIdentity.GetCurrent().User?.Value ?? Environment.UserName;
        var name = @"Local\AVBD.ControlCenter." + sid;
        using var singleton = new Mutex(true, name, out var first);
        using var activate = new EventWaitHandle(false, EventResetMode.AutoReset, name + ".Activate");
        if (!first)
        {
            using var current = Process.GetCurrentProcess();
            var ownerFound = false;
            foreach (var other in Process.GetProcessesByName(current.ProcessName))
            {
                using (other)
                {
                    if (other.Id == current.Id || other.SessionId != current.SessionId) continue;
                    try
                    {
                        if (string.Equals(other.MainModule?.FileName, Environment.ProcessPath,
                                          StringComparison.OrdinalIgnoreCase)) ownerFound = true;
                        else { ownerFound = false; break; }
                    }
                    catch (InvalidOperationException) { continue; }
                    catch (System.ComponentModel.Win32Exception) { ownerFound = false; break; }
                }
            }
            if (!ownerFound)
            {
                MessageBox.Show("桌面入口与正在运行的控制中心版本不同，或暂时无法核实。请从原窗口正常关闭全部服务并退出，再打开桌面入口。",
                    "AVBD 运行版本核对", MessageBoxButtons.OK, MessageBoxIcon.Warning);
                return 2;
            }
            activate.Set();
            return 0;
        }
        var dir = AppContext.BaseDirectory;
        var shell = Path.Combine(Environment.GetFolderPath(Environment.SpecialFolder.ProgramFiles), "PowerShell", "7", "pwsh.exe");
        if (!File.Exists(shell))
            shell = Path.Combine(Environment.GetFolderPath(Environment.SpecialFolder.UserProfile), ".cache", "codex-runtimes",
                "codex-primary-runtime", "dependencies", "native", "powershell", "pwsh.exe");
        if (!File.Exists(shell)) shell = "pwsh.exe";
        using var window = new ControlWindow(new PowerShellControl(Path.Combine(dir, "runtime", "Control.ps1"), shell));
        using var activationTimer = new System.Windows.Forms.Timer { Interval = 400 };
        activationTimer.Tick += (_, _) => { if (activate.WaitOne(0)) window.RestoreWindow("single-instance"); };
        activationTimer.Start();
        if (args.SequenceEqual(new[] { "--tray" }))
        {
            // Release handover must not bring a window to the foreground.
            _ = window.Handle;
            using var context = new ApplicationContext();
            window.FormClosed += (_, _) => context.ExitThread();
            window.StartTrayPolling();
            Application.Run(context);
        }
        else
        {
            Application.Run(window);
        }
        return 0;
    }
}
