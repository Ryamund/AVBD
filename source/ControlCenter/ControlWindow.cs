using System.Diagnostics;
using System.Drawing;
using System.Text.Json;

namespace Avbd;

internal sealed class ControlWindow : Form
{
    internal const string DefaultLog = @"D:\Applications\AVBD-ControlCenter\state\logs";
    private readonly IControl backend;
    private readonly CheckBox workbench = new() { Text = "开启 A", Appearance = Appearance.Button, TextAlign = ContentAlignment.MiddleCenter, AutoSize = true };
    private readonly CheckBox viewing = new() { Text = "开启 B", Appearance = Appearance.Button, TextAlign = ContentAlignment.MiddleCenter, AutoSize = true };
    private readonly Label workbenchStatus = NewLabel("正在检测…");
    private readonly Label viewingStatus = NewLabel("正在检测…");
    private readonly Label workbenchServices = NewLabel("Ubuntu · Docker · AVdb · Windows 迅雷 · Amane · 字幕任务");
    private readonly Label viewingServices = NewLabel("Emby Server");
    private readonly Label notices = NewLabel("");
    private readonly Label refreshStatus = NewLabel("");
    private readonly Button shutdown = NewButton("关闭全部服务并退出");
    private readonly Button logs = NewButton("打开日志");
    private readonly Button confirm = NewButton("打开 Emby 控制台");
    private readonly Button cancel = NewButton("取消等待");
    private readonly Button refresh = NewButton("重试片库刷新");
    private readonly Button thunderTasks = NewButton("处理任务");
    private Form? tasksWindow;
    private readonly Button thunderPair = NewButton("复制迅雷配对码");
    private readonly Button stopPartialA = NewButton("停止 A 剩余服务");
    private readonly Button stopPartialB = NewButton("停止 B 剩余服务");
    private readonly NotifyIcon tray;
    private readonly ToolStripMenuItem trayStop = new("关闭全部服务并退出");
    private readonly System.Windows.Forms.Timer poll = new() { Interval = 9000 };
    private readonly ModeQueue a;
    private readonly ModeQueue b;
    private Snapshot? snapshot;
    private bool syncing;
    private bool exiting;
    private bool canClose;
    private bool reading;
    private bool changingWindow;
    private bool tuckedAway;
    private Rectangle lastVisibleBounds;
    private string logPath = DefaultLog;
    private const int SystemCommand = 0x0112;
    private const int MinimizeCommand = 0xF020;
    private const int RestoreCommand = 0xF120;

    internal ControlWindow(IControl backend)
    {
        this.backend = backend;
        a = new(target => backend.Run(target ? "start-workbench" : "stop-workbench"), Render);
        b = new(target => backend.Run(target ? "start-viewing" : "stop-viewing"), Render);
        Text = "AVBD 影视控制中心";
        Icon = SystemIcons.Application;
        Font = new Font("Microsoft YaHei UI", 10);
        AutoScaleMode = AutoScaleMode.Dpi;
        StartPosition = FormStartPosition.CenterScreen;
        ClientSize = new Size(700, 420);
        MinimumSize = new Size(610, 390);
        MaximizeBox = false;
        var body = new TableLayoutPanel { Dock = DockStyle.Fill, Padding = new Padding(18), ColumnCount = 1, AutoScroll = true };
        body.ColumnStyles.Add(new ColumnStyle(SizeType.Percent, 100));
        foreach (var control in new Control[] {
            ModePanel("影视工作台 A", workbench, workbenchStatus, workbenchServices,
                Link("AVdb", "http://127.0.0.1:8000/"), Link("Amane", "http://127.0.0.1:18000/"), thunderTasks, thunderPair, stopPartialA),
            ModePanel("观影模式 B", viewing, viewingStatus, viewingServices,
                Link("Emby", "http://127.0.0.1:8096/"), stopPartialB),
            Bar(refreshStatus, refresh), notices, Bar(shutdown, logs, confirm, cancel) })
        {
            body.RowStyles.Add(new RowStyle(SizeType.AutoSize));
            body.Controls.Add(control);
        }
        Controls.Add(body);
        var menu = new ContextMenuStrip();
        menu.Items.Add("打开控制中心", null, (_, _) => RestoreWindow("tray-menu"));
        menu.Items.Add("打开日志", null, (_, _) => Open(logPath));
        menu.Items.Add(new ToolStripSeparator());
        menu.Items.Add(trayStop);
        tray = new NotifyIcon { Icon = Icon, Text = Text, Visible = true, ContextMenuStrip = menu };
        tray.MouseClick += OnTrayClick;
        tray.MouseDoubleClick += OnTrayClick;
        trayStop.Click += async (_, _) => await StopAndExit();
        shutdown.Click += async (_, _) => await StopAndExit();
        logs.Click += (_, _) => Open(logPath);
        thunderTasks.Click += (_, _) => ShowProcessingTasks(backend);
        thunderPair.Click += async (_, _) => notices.Text = (await backend.Run("thunder-pair")).Message;
        confirm.Click += (_, _) => Open("http://localhost:8096/web/index.html#!/dashboard");
        cancel.Click += async (_, _) => { await backend.Run("cancel-confirmation", "-Mode", "B"); await ReadStatus(); };
        refresh.Click += async (_, _) =>
        {
            refresh.Enabled = false;
            var reply = await backend.Run("retry-refresh");
            if (!reply.Success) notices.Text = reply.Message;
            await ReadStatus();
        };
        workbench.CheckedChanged += (_, _) => Toggle(a, workbench, "A");
        viewing.CheckedChanged += (_, _) => Toggle(b, viewing, "B");
        stopPartialA.Click += async (_, _) =>
        {
            if (snapshot?.Modes.GetValueOrDefault("A")?.FailedComponents is not { Length: > 0 } failed)
            {
                await RunMode(a, false);
                return;
            }
            var choices = new ContextMenuStrip();
            foreach (var component in failed)
                choices.Items.Add("重试停止 " + component, null, async (_, _) =>
                {
                    stopPartialA.Enabled = false;
                    try {
                        var reply = await backend.Run("stop-workbench", "-StopComponent", component);
                        notices.Text = reply.Message;
                        await ReadStatus();
                    }
                    finally { stopPartialA.Enabled = true; }
                });
            choices.Items.Add("停止 A 剩余服务", null, async (_, _) => await RunMode(a, false));
            choices.Closed += (_, _) => BeginInvoke(new Action(choices.Dispose));
            choices.Show(stopPartialA, 0, stopPartialA.Height);
        };
        stopPartialB.Click += async (_, _) => await RunMode(b, false);
        Shown += async (_, _) => { poll.Start(); await ReadStatus(); };
        Resize += (_, _) =>
        {
            if (WindowState == FormWindowState.Minimized) TuckAway("minimize-state");
        };
        FormClosing += (_, args) =>
        {
            if (canClose || args.CloseReason == CloseReason.WindowsShutDown) return;
            args.Cancel = true;
            TuckAway("close");
        };
        poll.Tick += async (_, _) => await ReadStatus();
        Render();
    }

    internal void StartTrayPolling() => poll.Start();

    private static Label NewLabel(string value) => new()
    {
        Text = value, AutoSize = true, MaximumSize = new Size(610, 0),
        Margin = new Padding(4, 5, 4, 5)
    };

    private static Button NewButton(string text) => new()
    {
        Text = text, AutoSize = true, AutoSizeMode = AutoSizeMode.GrowAndShrink, Padding = new Padding(7, 3, 7, 3)
    };

    private Control Link(string text, string url)
    {
        var link = new LinkLabel { Text = text, AutoSize = true, Margin = new Padding(5, 8, 5, 4) };
        link.LinkClicked += (_, _) => Open(url);
        return link;
    }

    private static FlowLayoutPanel Bar(params Control[] children)
    {
        var panel = new FlowLayoutPanel { AutoSize = true, Dock = DockStyle.Fill, WrapContents = true };
        panel.Controls.AddRange(children);
        return panel;
    }

    private static Control ModePanel(string title, CheckBox toggle, Label status, Label services, params Control[] links)
    {
        var box = new GroupBox { Text = title, Dock = DockStyle.Top, AutoSize = true, Padding = new Padding(10) };
        var grid = new TableLayoutPanel { ColumnCount = 1, Dock = DockStyle.Fill, AutoSize = true };
        grid.Controls.Add(Bar(toggle, status));
        grid.Controls.Add(services);
        grid.Controls.Add(Bar(links));
        box.Controls.Add(grid);
        return box;
    }

    private void ShowProcessingTasks(IControl control)
    {
        if (tasksWindow is { IsDisposed: false }) { tasksWindow.Activate(); return; }
        tasksWindow = new ProcessingWindow(control, Open);
        tasksWindow.FormClosed += (_, _) => tasksWindow = null;
        tasksWindow.Show(this);
    }

    private void Open(string target)
    {
        try { Process.Start(new ProcessStartInfo(target) { UseShellExecute = true }); }
        catch (System.ComponentModel.Win32Exception) { notices.Text = "无法打开目标。请核对地址或日志目录。"; }
    }

    private void OnTrayClick(object? sender, MouseEventArgs e)
    {
        if (e.Button == MouseButtons.Left)
            RestoreWindow(e.Clicks == 2 ? "tray-double-click" : "tray-click");
    }

    protected override void WndProc(ref Message message)
    {
        if (message.Msg == SystemCommand && !canClose)
        {
            var command = message.WParam.ToInt64() & 0xFFF0;
            if (command == MinimizeCommand)
            {
                TuckAway("minimize-command");
                return;
            }
            if (command == RestoreCommand && tuckedAway)
            {
                RestoreWindow("taskbar-restore");
                return;
            }
        }
        base.WndProc(ref message);
    }

    internal void RestoreWindow(string source)
    {
        if (changingWindow || canClose || IsDisposed) return;
        changingWindow = true;
        try
        {
            var bounds = tuckedAway && !lastVisibleBounds.IsEmpty ? lastVisibleBounds : Bounds;
            var screen = Screen.FromRectangle(bounds);
            if (!screen.WorkingArea.IntersectsWith(bounds)) screen = Screen.FromPoint(Cursor.Position);
            WindowState = FormWindowState.Normal;
            Bounds = FitToWorkArea(bounds, screen.WorkingArea);
            if (!Visible) Show();
            tuckedAway = false;
            Activate();
            BringToFront();
            LogPresentation(source);
        }
        finally { changingWindow = false; }
    }

    internal static Rectangle FitToWorkArea(Rectangle bounds, Rectangle workArea)
    {
        var width = Math.Min(bounds.Width, workArea.Width);
        var height = Math.Min(bounds.Height, workArea.Height);
        return new Rectangle(
            Math.Clamp(bounds.Left, workArea.Left, workArea.Right - width),
            Math.Clamp(bounds.Top, workArea.Top, workArea.Bottom - height),
            width, height);
    }

    private void TuckAway(string source)
    {
        if (changingWindow || tuckedAway || canClose || IsDisposed) return;
        changingWindow = true;
        try
        {
            lastVisibleBounds = WindowState == FormWindowState.Normal ? Bounds : RestoreBounds;
            tuckedAway = true;
            // Changing ShowInTaskbar recreates the HWND in WinForms. Keep the handle for shell activation.
            Hide();
            LogPresentation(source);
        }
        finally { changingWindow = false; }
    }

    private void LogPresentation(string source)
    {
        try
        {
            if (!Directory.Exists(logPath)) return;
            var row = JsonSerializer.Serialize(new
            {
                utc = DateTimeOffset.UtcNow,
                source,
                pid = Environment.ProcessId,
                hwnd = IsHandleCreated ? Handle.ToInt64() : 0,
                tray = tray.Visible,
                visible = Visible,
                windowState = WindowState.ToString(),
                taskbarStyle = ShowInTaskbar,
                bounds = Bounds,
                dpi = DeviceDpi,
                screens = Screen.AllScreens.Length
            });
            File.AppendAllText(Path.Combine(logPath, "window-restore.jsonl"), row + Environment.NewLine);
        }
        catch (IOException) { }
        catch (UnauthorizedAccessException) { }
    }

    private async void Toggle(ModeQueue queue, CheckBox button, string mode)
    {
        if (syncing || exiting) return;
        var target = button.Checked;
        await RunMode(queue, target);
    }

    private async Task RunMode(ModeQueue queue, bool target)
    {
        if (exiting) return;
        queue.Request(target);
        await queue.Completion;
        await ReadStatus();
    }

    private async Task ReadStatus()
    {
        if (reading || IsDisposed) return;
        reading = true;
        try
        {
            var reply = await backend.Run("get-status");
            if (IsDisposed) return;
            if (reply.Success) snapshot = reply.Status;
            else
            {
                snapshot = null;
                notices.Text = reply.Message;
            }
            if (!string.IsNullOrWhiteSpace(reply.Log)) logPath = reply.Log;
            Render();
        }
        finally { reading = false; }
    }

    private void RenderMode(string name, ModeQueue queue, CheckBox toggle, Label label)
    {
        ServiceMode? mode = null;
        snapshot?.Modes.TryGetValue(name, out mode);
        var state = mode?.State;
        if (queue.Active is bool active && state != "WAITING_FOR_USER_CONFIRMATION" &&
            !(name == "B" && active && state == "RUNNING"))
            state = active ? "STARTING" : "STOPPING";
        else if (queue.Active is null && queue.Last is { Success: false } && state is not ("OFF" or "RUNNING"))
            state = mode?.State ?? "START_FAILED";
        var caption = state switch
        {
            "RUNNING" => "已运行",
            "OFF" => "已关闭",
            "STARTING" => "正在启动",
            "STOPPING" => "正在停止",
            "WAITING_FOR_USER_CONFIRMATION" => "等待用户确认",
            "START_FAILED" => "启动失败或部分运行",
            "STOP_FAILED" => "停止失败",
            _ => "正在检测"
        };
        if (queue.Active is bool current && queue.Target is bool desired && current != desired)
            caption += desired ? " · 已排队启动" : " · 已排队停止";
        else if (name == "B" && state == "RUNNING" && queue.Active == true && snapshot?.Refresh.Pending == true)
            caption += " · 正在核对片库";
        var message = mode?.State == "STOP_FAILED" ? mode.Message :
            queue.Last is { Success: false } failed ? failed.Message : mode?.Message;
        if (state is "START_FAILED" or "STOP_FAILED" or "WAITING_FOR_USER_CONFIRMATION")
            caption += Environment.NewLine + message;
        label.Text = caption;
        label.ForeColor = state is "START_FAILED" or "STOP_FAILED" ? Color.Firebrick : SystemColors.ControlText;
        toggle.Checked = queue.Target ?? (state is "RUNNING" or "STOP_FAILED" or "STOPPING" or "WAITING_FOR_USER_CONFIRMATION");
        toggle.Text = (toggle.Checked ? "关闭 " : "开启 ") + name;
        toggle.AccessibleName = toggle.Text;
        toggle.Enabled = !exiting;
    }

    private void Render()
    {
        if (IsDisposed) return;
        syncing = true;
        try
        {
            RenderMode("A", a, workbench, workbenchStatus);
            RenderMode("B", b, viewing, viewingStatus);
            var waiting = snapshot?.Modes.GetValueOrDefault("B")?.State == "WAITING_FOR_USER_CONFIRMATION";
            confirm.Visible = waiting;
            cancel.Visible = waiting;
            shutdown.Enabled = !exiting;
            trayStop.Enabled = !exiting;
            stopPartialA.Visible = !exiting && a.Active is null &&
                snapshot?.Modes.GetValueOrDefault("A") is { State: "START_FAILED" or "STOP_FAILED", ActualOff: false };
            stopPartialB.Visible = !exiting && b.Active is null &&
                snapshot?.Modes.GetValueOrDefault("B") is { State: "START_FAILED", ActualOff: false };
            refresh.Visible = snapshot?.Refresh.Pending == true;
            refresh.Enabled = snapshot?.Modes.GetValueOrDefault("B")?.Healthy == true;
            refreshStatus.Text = snapshot?.Refresh.Pending == true
                ? $"片库待刷新 {snapshot.Refresh.Count} 项。{snapshot.Refresh.Error}" : "";
            if (snapshot is { } live)
            {
                var s = live.Services;
                workbenchServices.Text = string.Join(" · ", new[] {
                    Component(s, "Ubuntu", "running"), Component(s, "Docker", "state"),
                    Component(s, "AVdb", "healthy"),
                    Component(s, "Amane", "ready"), Component(s, "LibraryWorker", "ready", "入库监控"),
                    Component(s, "Thunder", "ready", "迅雷微应用") });
                if (s.ValueKind == JsonValueKind.Object && s.TryGetProperty("Thunder", out var thunder) && thunder.TryGetProperty("active", out var active)
                    && active.TryGetInt32(out var count) && count > 0)
                    workbenchServices.Text += $"（{count} 条未完成任务记录）";
                viewingServices.Text = Component(s, "Emby", "ready");
                if(s.ValueKind==JsonValueKind.Object && s.TryGetProperty("AVdb",out var avdb) &&
                   avdb.TryGetProperty("accessNotice",out var notice) && !string.IsNullOrWhiteSpace(notice.GetString()))
                    workbenchServices.Text+=Environment.NewLine+notice.GetString();
            }
            tray.Text = $"AVBD · A {TrayState("A")} · B {TrayState("B")}";
            poll.Interval = !exiting && a.Active is null && b.Active is null && snapshot?.Modes.Values.All(m => m.ActualOff) == true
                ? 30000 : 9000;
        }
        finally { syncing = false; }
    }

    private static string Component(JsonElement services, string name, string property, string? title = null)
    {
        title ??= name;
        if (services.ValueKind != JsonValueKind.Object || !services.TryGetProperty(name, out var component) ||
            !component.TryGetProperty(property, out var state)) return title + " 未知";
        var ready = state.ValueKind switch
        {
            JsonValueKind.True => true,
            JsonValueKind.String => state.GetString() == "active",
            JsonValueKind.Number => state.GetInt32() is 401 or 403,
            _ => false
        };
        return title + (ready ? " ✓" : " —");
    }

    private string TrayState(string name)
    {
        var s = snapshot?.Modes.GetValueOrDefault(name);
        return s?.Healthy == true ? "开" : s?.ActualOff == true ? "关" : "检查";
    }

    internal async Task StopAndExit()
    {
        if (exiting) return;
        exiting = true;
        notices.Text = "正在关闭项目服务，请等待实际退出核验。";
        Render();
        await Task.WhenAll(a.Completion, b.Completion);
        var reply = await backend.Run("stop-all");
        if (!string.IsNullOrWhiteSpace(reply.Log)) logPath = reply.Log;
        var verified = reply.Success ? await backend.Run("get-status") : reply;
        if (reply.Success && verified.Status?.Modes.GetValueOrDefault("A")?.ActualOff == true &&
            verified.Status.Modes.GetValueOrDefault("B")?.ActualOff == true)
        {
            AllowClose();
            return;
        }
        exiting = false;
        notices.Text = (reply.Success ? "还有项目服务未确认退出。" : reply.Message) + Environment.NewLine + "日志 " + logPath;
        shutdown.Text = "重试关闭全部服务并退出";
        trayStop.Text = "重试关闭全部服务并退出";
        TuckAway("shutdown-failed");
        tray.ShowBalloonTip(5000, "AVBD · 关闭尚未完成", "控制中心仍在托盘。打开可查看原因和重试。", ToolTipIcon.Warning);
        await ReadStatus();
        Render();
    }

    private void AllowClose()
    {
        canClose = true;
        poll.Stop();
        tray.Visible = false;
        Close();
    }

    internal void TestTrayDoubleClick() => OnTrayClick(tray, new MouseEventArgs(MouseButtons.Left, 2, 0, 0, 0));
    internal void TestOpenFromTrayMenu() => tray.ContextMenuStrip!.Items[0].PerformClick();
    internal void TestExitFromTrayMenu() => trayStop.PerformClick();
    internal void TestToggle(string mode) { var toggle = mode == "A" ? workbench : viewing; toggle.Checked = !toggle.Checked; }
    internal bool TrayVisible => tray.Visible;

    protected override void Dispose(bool disposing)
    {
        if (disposing) { poll.Dispose(); tray.Dispose(); }
        base.Dispose(disposing);
    }
}
