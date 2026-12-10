using System;
using System.Collections;
using System.Collections.Generic;
using System.ComponentModel;
using System.IO;
using System.Runtime.InteropServices;
using System.Text;
using System.Text.RegularExpressions;

public static class AvbdDetachedProcess
{
    [StructLayout(LayoutKind.Sequential)]
    private struct StartupInfo
    {
        public int cb;
        public IntPtr reserved, desktop, title;
        public int x, y, xSize, ySize, xChars, yChars, fill, flags;
        public short show, reservedSize;
        public IntPtr reserved2, stdin, stdout, stderr;
    }

    [StructLayout(LayoutKind.Sequential)]
    private struct ProcessInfo
    {
        public IntPtr process, thread;
        public int processId, threadId;
    }

    [DllImport("kernel32.dll", CharSet = CharSet.Unicode, SetLastError = true)]
    private static extern bool CreateProcessW(string app, StringBuilder command, IntPtr processAttributes,
        IntPtr threadAttributes, bool inheritHandles, uint flags, IntPtr environment, string cwd,
        ref StartupInfo startup, out ProcessInfo result);

    [DllImport("kernel32.dll")]
    private static extern bool CloseHandle(IntPtr handle);

    public static int Start(string exe, string[] args, Hashtable overrides)
    {
        var cmd = new StringBuilder(Quote(exe));
        foreach (var arg in args) cmd.Append(' ').Append(Quote(arg));
        var vars = new SortedDictionary<string, string>(StringComparer.OrdinalIgnoreCase);
        foreach (DictionaryEntry entry in Environment.GetEnvironmentVariables())
            vars[(string)entry.Key] = (string)entry.Value;
        foreach (DictionaryEntry entry in overrides)
            vars[(string)entry.Key] = (string)entry.Value;
        var block = new StringBuilder();
        foreach (var entry in vars) block.Append(entry.Key).Append('=').Append(entry.Value).Append('\0');
        block.Append('\0');
        var memory = Marshal.StringToHGlobalUni(block.ToString());
        var startup = new StartupInfo { cb = Marshal.SizeOf<StartupInfo>(), flags = 1, show = 0 };
        try
        {
            // CREATE_NO_WINDOW | CREATE_UNICODE_ENVIRONMENT, with no inherited caller pipes.
            if (!CreateProcessW(exe, cmd, IntPtr.Zero, IntPtr.Zero, false, 0x08000400,
                memory, Path.GetDirectoryName(exe), ref startup, out var child))
                throw new Win32Exception(Marshal.GetLastWin32Error());
            CloseHandle(child.thread);
            CloseHandle(child.process);
            return child.processId;
        }
        finally { Marshal.FreeHGlobal(memory); }
    }

    private static string Quote(string value)
    {
        if (value.Length > 0 && value.IndexOfAny(new[] { ' ', '\t', '"' }) < 0) return value;
        return "\"" + Regex.Replace(Regex.Replace(value, "(\\\\*)\"", "$1$1\\\""), "(\\\\+)$", "$1$1") + "\"";
    }
}
