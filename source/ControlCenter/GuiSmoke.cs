using System.Text.Json;
using System.Drawing;
using System.Reflection;
using System.Runtime.InteropServices;

namespace Avbd;

internal static class GuiSmoke
{
    [DllImport("user32.dll")]
    private static extern nint SendMessage(nint window, uint message, nint wParam, nint lParam);
    [DllImport("user32.dll")]
    private static extern bool IsWindowVisible(nint window);
    [DllImport("user32.dll")]
    private static extern bool IsIconic(nint window);

    private static NotifyIcon GetTray(ControlWindow app) =>
        (NotifyIcon)typeof(ControlWindow).GetField("tray", BindingFlags.Instance | BindingFlags.NonPublic)!.GetValue(app)!;

    private static nint NotifyHandle(NotifyIcon tray) =>
        ((NativeWindow)typeof(NotifyIcon).GetField("_window", BindingFlags.Instance | BindingFlags.NonPublic)!
            .GetValue(tray)!).Handle;

    private static bool IsRestored(ControlWindow app, nint handle) =>
        app.Handle == handle && app.Visible && app.WindowState == FormWindowState.Normal &&
        app.ShowInTaskbar && IsWindowVisible(handle) && !IsIconic(handle) &&
        Screen.AllScreens.Any(screen => screen.WorkingArea.IntersectsWith(app.Bounds));

    private sealed class Fixture : IControl
    {
        internal int AllAttempts;
        internal bool A;
        internal bool B;
        internal bool Waiting;
        internal List<string> Commands { get; } = [];
        internal TaskCompletionSource PendingStart { get; } = new(TaskCreationOptions.RunContinuationsAsynchronously);

        public async Task<Reply> Run(string action, params string[] options)
        {
            Commands.Add(action);
            switch (action)
            {
                case "processing-tasks":
                    return new(true,"{\"films\":[{\"key\":\"case\",\"name\":\"fixture\",\"indexed\":true,\"item\":\"17\"}],\"filtered\":[{\"key\":\"extra\",\"name\":\"sample\"}],\"review\":[],\"tests\":[]}","");
                case "start-workbench": await PendingStart.Task; A = true; break;
                case "stop-workbench": A = false; break;
                case "start-viewing": B = true; break;
                case "stop-all":
                    AllAttempts++;
                    A = false;
                    if (AllAttempts == 1) return new(false, "Emby 停止确认超时", "");
                    B = false;
                    break;
                case "cancel-confirmation": Waiting = false; break;
            }
            var modes = new Dictionary<string, ServiceMode> {
                ["A"] = new(A ? "RUNNING" : "OFF", "", !A, A),
                ["B"] = new(Waiting ? "WAITING_FOR_USER_CONFIRMATION" : B ? "RUNNING" : "OFF", "", !B, B)
            };
            return new(true, "", "", new Snapshot(modes, default, new(false, 0, null)));
        }
    }

    private static void Require(bool condition, string test, List<string> checks)
    {
        if (!condition) throw new InvalidOperationException(test);
        checks.Add(test);
    }

    internal static int Run(string report)
    {
        var service = new Fixture();
        var checks = new List<string>();
        var success = false;
        string? error = null;
        var iterations = 0;
        object? nativeState = null;
        using var app = new ControlWindow(service);
        app.Shown += async (_, _) =>
        {
            try
            {
                await Task.Delay(200);
                Require(app.Visible && app.TrayVisible, "window and tray initialized", checks);
                var main = app.Handle;
                var icon = GetTray(app);
                var trayHandle = NotifyHandle(icon);
                Require(trayHandle != 0, "native tray callback HWND exists", checks);
                for (var index = 0; index < 30; index++)
                {
                    if (index == 5)
                        app.Bounds = new Rectangle(30000, 30000, app.Width, app.Height);
                    if (index % 2 == 0)
                        SendMessage(main, 0x0010, 0, 0); // WM_CLOSE
                    else
                        SendMessage(main, 0x0112, 0xF020, 0); // SC_MINIMIZE
                    if (app.Visible || IsWindowVisible(main) || app.Handle != main || !app.TrayVisible)
                        throw new InvalidOperationException($"Hide failed at cycle {index + 1}");
                    if (index % 4 == 0)
                    {
                        SendMessage(trayHandle, 0x0800, 0, 0x0203); // The shell's left double-click notification
                        SendMessage(trayHandle, 0x0800, 0, 0x0202);
                    }
                    else if (index % 4 == 1)
                        SendMessage(trayHandle, 0x0800, 0, 0x0202); // The shell's left click notification
                    else if (index % 4 == 2)
                    {
                        SendMessage(trayHandle, 0x0800, 0, 0x0205); // The shell's right-click notification
                        if (icon.ContextMenuStrip?.Visible != true)
                            throw new InvalidOperationException("The real NotifyIcon did not open its menu");
                        app.TestOpenFromTrayMenu();
                        icon.ContextMenuStrip.Close();
                    }
                    else
                        SendMessage(main, 0x0112, 0xF120, 0); // SC_RESTORE
                    if (!IsRestored(app, main) || NotifyHandle(GetTray(app)) != trayHandle || !app.TrayVisible)
                        throw new InvalidOperationException($"Restore failed at cycle {index + 1}");
                    iterations++;
                }
                checks.Add("30 native hide/restore cycles with stable main and tray HWNDs");
                var tasks = (Button)typeof(ControlWindow).GetField("thunderTasks", BindingFlags.Instance | BindingFlags.NonPublic)!.GetValue(app)!;
                tasks.PerformClick();
                await Task.Delay(150);
                var window = app.OwnedForms.Single(f => f.Text == "处理任务");
                var tabs=window.Controls.OfType<TabControl>().Single();
                var grid=tabs.TabPages[0].Controls.OfType<DataGridView>().Single();
                Require(tabs.SelectedIndex==0 && tabs.TabPages.Count==3 && tabs.TabPages[1].Text.Contains("（1）"),"three tabs exclude accessory files from home",checks);
                Require(window.Visible && grid.Rows.Count == 1 && grid.Rows[0].Cells["item"].Value?.ToString()=="17",
                    "processing window renders exact verified item ID", checks);
                window.Close();
                Require(Screen.AllScreens.Any(screen => screen.WorkingArea.Contains(app.Bounds)),
                    "offscreen position restored inside a current monitor", checks);
                var leftMonitor = new Rectangle(-1600, -200, 1600, 900);
                var scaledWindow = new Rectangle(-2900, -700, 1600, 1000);
                Require(leftMonitor.Contains(ControlWindow.FitToWorkArea(scaledWindow, leftMonitor)),
                    "negative monitor coordinates and larger DPI-scaled bounds", checks);
                nativeState = new { main = main.ToInt64(), tray = trayHandle.ToInt64(), app.DeviceDpi,
                    monitors = Screen.AllScreens.Length, app.Bounds, app.Visible, state = app.WindowState.ToString() };
                app.TestToggle("A");
                await Task.Delay(100);
                app.TestToggle("A");
                app.TestToggle("B");
                Require(app.Visible && service.B, "B can start while A is starting", checks);
                service.PendingStart.SetResult();
                await Task.Delay(250);
                Require(!service.A && service.B && app.Visible, "stop requested during A start was applied", checks);
                Require(service.Commands.Count(c => c == "start-workbench") == 1, "only one A start dispatched", checks);
                await app.StopAndExit();
                Require(!app.IsDisposed && !app.Visible && app.TrayVisible, "failed all-stop stays in tray", checks);
                app.TestTrayDoubleClick();
                await app.StopAndExit();
                Require(!service.A && !service.B && !app.TrayVisible, "retry exits after A and B are both off", checks);
                success = true;
            }
            catch (InvalidOperationException ex)
            {
                error = ex.Message;
                Application.ExitThread();
            }
        };
        Application.Run(app);
        File.WriteAllText(report, JsonSerializer.Serialize(new { success, checks, error, iterations, nativeState,
            commands = service.Commands }));
        return success ? 0 : 1;
    }
}
