using System.Reflection;
using System.Runtime.InteropServices;
using System.Text.Json;

namespace Avbd;

internal static class LegacyWindowReplay
{
    [DllImport("user32.dll")]
    private static extern nint SendMessage(nint window, uint message, nint wParam, nint lParam);

    [STAThread]
    private static void Main(string[] args)
    {
        ApplicationConfiguration.Initialize();
        using var app = new ControlWindow(new IdleControl());
        app.Shown += (_, _) =>
        {
            var tray = (NotifyIcon)typeof(ControlWindow).GetField("tray", BindingFlags.Instance | BindingFlags.NonPublic)!
                .GetValue(app)!;
            var hwnd = ((NativeWindow)typeof(NotifyIcon).GetField("_window", BindingFlags.Instance | BindingFlags.NonPublic)!
                .GetValue(tray)!).Handle;
            var shown = app.Handle;
            SendMessage(shown, 0x0010, 0, 0);
            var tucked = app.Handle;
            SendMessage(hwnd, 0x0800, 0, 0x0202);
            var singleRestored = app.Visible;
            SendMessage(hwnd, 0x0800, 0, 0x0203);
            SendMessage(hwnd, 0x0800, 0, 0x0202);
            File.WriteAllText(args[0], JsonSerializer.Serialize(new
            {
                initialHwnd = shown.ToInt64(), hiddenHwnd = tucked.ToInt64(), finalHwnd = app.Handle.ToInt64(),
                singleRestored, doubleRestored = app.Visible && app.WindowState == FormWindowState.Normal
            }));
            Application.ExitThread();
        };
        Application.Run(app);
    }

    private sealed class IdleControl : IControl
    {
        public Task<Reply> Run(string action, params string[] options) =>
            Task.FromResult(new Reply(true, "", "", new Snapshot(new Dictionary<string, ServiceMode>(),
                default, new(false, 0, null))));
    }
}
