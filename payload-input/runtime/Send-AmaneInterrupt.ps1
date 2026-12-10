#Requires -Version 7.4
param([Parameter(Mandatory)][int]$TargetId, [Parameter(Mandatory)][string]$Executable)
$ErrorActionPreference = 'Stop'
$p = Get-Process -Id $TargetId
if ($p.Path -ne $Executable -or $p.ProcessName -ne 'Amane.Server') { exit 2 }
$code = @'
using System;
using System.Runtime.InteropServices;
public static class AmaneConsole {
    [DllImport("kernel32.dll")] static extern bool FreeConsole();
    [DllImport("kernel32.dll")] static extern bool AttachConsole(uint id);
    [DllImport("kernel32.dll")] static extern uint GetConsoleProcessList(uint[] ids, uint capacity);
    [DllImport("kernel32.dll")] static extern bool SetConsoleCtrlHandler(IntPtr handler, bool add);
    [DllImport("kernel32.dll")] static extern bool GenerateConsoleCtrlEvent(uint evt, uint group);
    public static bool Interrupt(uint target, uint self) {
        FreeConsole();
        if (!AttachConsole(target)) return false;
        try {
            var ids = new uint[4];
            uint count = GetConsoleProcessList(ids, 4);
            if (count != 2 || Array.IndexOf(ids, target) < 0 || Array.IndexOf(ids, self) < 0) return false;
            if (!SetConsoleCtrlHandler(IntPtr.Zero, true)) return false;
            if (!GenerateConsoleCtrlEvent(0, 0)) return false;
            System.Threading.Thread.Sleep(250);
            return true;
        } finally { FreeConsole(); }
    }
}
'@
Add-Type -TypeDefinition $code
if (![AmaneConsole]::Interrupt($TargetId, $PID)) { exit 3 }
