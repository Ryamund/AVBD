using System.Reflection;
using System.Runtime.InteropServices;
using System.Text.Json;

namespace Avbd;

internal static class LiveGuiProgram
{
    [DllImport("user32.dll")]
    private static extern nint SendMessage(nint window, uint message, nint wParam, nint lParam);
    [DllImport("user32.dll")]
    private static extern bool IsWindowVisible(nint window);

    [STAThread]
    private static int Main(string[] args)
    {
        ApplicationConfiguration.Initialize();
        var backend = new PowerShellControl(args[0], args[1]);
        var checks = new List<object>();
        string? error = null;
        using var app = new ControlWindow(backend);
        app.Shown += async (_, _) =>
        {
            try
            {
                var initial = await WaitFor(backend, false, false);
                if (initial.Modes.Values.Any(m => !m.ActualOff))
                    throw new InvalidOperationException("The live test requires an already idle project.");
                await Task.Delay(200);
                await Roundtrip("off/off", false, false, 0);

                app.TestToggle("A");
                await WaitFor(backend, true, false);
                await Roundtrip("on/off", true, false, 1);

                app.TestToggle("B");
                await WaitFor(backend, true, true);
                await Roundtrip("on/on", true, true, 2);

                app.TestToggle("A");
                await WaitFor(backend, false, true);
                await Roundtrip("off/on", false, true, 3);

                app.TestExitFromTrayMenu();
                var deadline = DateTime.UtcNow.AddSeconds(80);
                while (!app.IsDisposed && DateTime.UtcNow < deadline) await Task.Delay(200);
                if (!app.IsDisposed) throw new InvalidOperationException("Live exit did not terminate the window after stopping services.");
            }
            catch (Exception ex)
            {
                error = ex.Message;
                Application.ExitThread();
            }
        };

        async Task Roundtrip(string label, bool a, bool b, int trigger)
        {
            var before = await WaitFor(backend, a, b);
            var hwnd = app.Handle;
            var tray = (NotifyIcon)typeof(ControlWindow).GetField("tray", BindingFlags.Instance | BindingFlags.NonPublic)!
                .GetValue(app)!;
            var callback = ((NativeWindow)typeof(NotifyIcon).GetField("_window", BindingFlags.Instance | BindingFlags.NonPublic)!
                .GetValue(tray)!).Handle;
            SendMessage(hwnd, trigger % 2 == 0 ? 0x0010u : 0x0112u, trigger % 2 == 0 ? 0 : 0xF020, 0);
            if (app.Visible || IsWindowVisible(hwnd)) throw new InvalidOperationException($"Window remained visible in {label}.");
            switch (trigger)
            {
                case 0:
                    SendMessage(callback, 0x0800, 0, 0x0203);
                    SendMessage(callback, 0x0800, 0, 0x0202);
                    break;
                case 1: SendMessage(hwnd, 0x0112, 0xF120, 0); break;
                case 2:
                    SendMessage(callback, 0x0800, 0, 0x0205);
                    if (tray.ContextMenuStrip?.Visible != true)
                        throw new InvalidOperationException("Native right-click did not open the tray menu.");
                    app.TestOpenFromTrayMenu();
                    tray.ContextMenuStrip.Close();
                    break;
                case 3: SendMessage(callback, 0x0800, 0, 0x0202); break;
            }
            if (!app.Visible || !IsWindowVisible(hwnd) || hwnd != app.Handle ||
                app.WindowState != FormWindowState.Normal || !tray.Visible)
                throw new InvalidOperationException($"Window was not restored in {label}.");
            var after = await WaitFor(backend, a, b);
            var services = new (string Name, string[] Properties)[]
            {
                ("qBittorrent", ["pids", "anonymousHttp"]), ("Amane", ["pids", "ready"]),
                ("LibraryWorker", ["pid", "ready"]), ("Emby", ["pids", "ready"])
            };
            var preserved = services.All(service => service.Properties.All(property =>
                before.Services.GetProperty(service.Name).GetProperty(property).GetRawText() ==
                after.Services.GetProperty(service.Name).GetProperty(property).GetRawText()));
            if (!preserved) throw new InvalidOperationException($"A service state changed while hiding the window in {label}.");
            checks.Add(new { label, hwnd = hwnd.ToInt64(), tray = callback.ToInt64(), preserved,
                visible = IsWindowVisible(hwnd), state = app.WindowState.ToString(), dpi = app.DeviceDpi,
                monitors = Screen.AllScreens.Length });
        }

        Application.Run(app);
        var ok = app.IsDisposed && error is null && checks.Count == 4;
        File.WriteAllText(args[2], JsonSerializer.Serialize(new { success = ok, checks, error, finalExit = app.IsDisposed }));
        return ok ? 0 : 1;
    }

    private static async Task<Snapshot> WaitFor(IControl control, bool a, bool b)
    {
        var until = DateTime.UtcNow.AddSeconds(60);
        do
        {
            var status = (await control.Run("get-status")).Status;
            if (status is not null && Matches(status.Modes["A"], a) && Matches(status.Modes["B"], b))
                return status;
            await Task.Delay(750);
        } while (DateTime.UtcNow < until);
        throw new InvalidOperationException($"Live mode did not reach A={a}, B={b} within 60 seconds.");
    }

    private static bool Matches(ServiceMode mode, bool on) =>
        on ? mode is { State: "RUNNING", Healthy: true } : mode is { State: "OFF", ActualOff: true };
}
