using System.Diagnostics;
using System.Text;
using System.Text.Json;

namespace Avbd;

internal sealed record ServiceMode(string State, string Message, bool ActualOff, bool Healthy, string[]? FailedComponents = null);
internal sealed record RefreshStatus(bool Pending, int Count, string? Error);
internal sealed record Snapshot(Dictionary<string, ServiceMode> Modes, JsonElement Services, RefreshStatus Refresh);
internal sealed record Reply(bool Success, string Message, string Log, Snapshot? Status = null);

internal interface IControl
{
    Task<Reply> Run(string action, params string[] options);
}

internal sealed class PowerShellControl(string script, string shell) : IControl
{
    private static readonly JsonSerializerOptions Json = new() { PropertyNameCaseInsensitive = true };

    public async Task<Reply> Run(string action, params string[] options)
    {
        var start = new ProcessStartInfo(shell)
        {
            CreateNoWindow = true,
            UseShellExecute = false,
            RedirectStandardOutput = true,
            RedirectStandardError = true,
            StandardOutputEncoding = Encoding.UTF8,
            StandardErrorEncoding = Encoding.UTF8,
            WorkingDirectory = Path.GetDirectoryName(script)!
        };
        foreach (var argument in new[] { "-NoLogo", "-NoProfile", "-NonInteractive", "-File", script, "-Action", action }.Concat(options))
            start.ArgumentList.Add(argument);
        try
        {
            using var process = Process.Start(start)!;
            var stdout = process.StandardOutput.ReadToEndAsync();
            var stderr = process.StandardError.ReadToEndAsync();
            var deadline = action == "get-status" ? 28 : action is "recover-film" or "film-deletion" ? 3650 : 270;
            await process.WaitForExitAsync().WaitAsync(TimeSpan.FromSeconds(deadline));
            await Task.WhenAll(stdout, stderr).WaitAsync(TimeSpan.FromSeconds(5));
            var response = await stdout;
            using var doc = JsonDocument.Parse(response);
            var root = doc.RootElement;
            var ok = root.GetProperty("success").GetBoolean() && process.ExitCode == 0;
            return new Reply(ok, root.GetProperty("message").GetString() ?? "",
                root.GetProperty("log").GetString() ?? "",
                ok && action == "get-status" ? root.GetProperty("data").Deserialize<Snapshot>(Json) : null);
        }
        catch (TimeoutException)
        {
            return new Reply(false, "控制接口等待超时。可稍后复查真实状态和日志。", "");
        }
        catch (System.ComponentModel.Win32Exception ex)
        {
            return new Reply(false, $"无法打开 PowerShell 控制接口（Windows {ex.NativeErrorCode}）。", "");
        }
        catch (JsonException)
        {
            return new Reply(false, "控制接口没有返回可识别的状态。请检查 PowerShell、项目路径和日志。", "");
        }
    }
}

internal sealed class ModeQueue(Func<bool, Task<Reply>> perform, Action changed)
{
    private bool? pending;
    internal bool? Active { get; private set; }
    internal bool? Target => pending ?? Active;
    internal Reply? Last { get; private set; }
    internal Task Completion { get; private set; } = Task.CompletedTask;

    internal void Request(bool target)
    {
        if (Active == target) pending = null;
        else pending = target;
        if (Active is null) Completion = Drain();
        changed();
    }

    private async Task Drain()
    {
        while (pending is bool target)
        {
            pending = null;
            Active = target;
            Last = null;
            changed();
            try { Last = await perform(target); }
            catch (InvalidOperationException) { Last = new Reply(false, "操作未能完成。请查看实际服务状态。", ""); }
            Active = null;
            changed();
        }
    }
}
