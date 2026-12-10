"""Check ownership of the live workbench worker before taking another GPU batch."""
import ctypes
import json
from ctypes import wintypes
from pathlib import Path


def processes(win):
    class Entry(ctypes.Structure):
        _fields_=[("size",wintypes.DWORD),("usage",wintypes.DWORD),("pid",wintypes.DWORD),
                  ("heap",ctypes.c_size_t),("module",wintypes.DWORD),("threads",wintypes.DWORD),
                  ("parent",wintypes.DWORD),("priority",wintypes.LONG),("flags",wintypes.DWORD),
                  ("name",wintypes.WCHAR*260)]
    win.CreateToolhelp32Snapshot.argtypes=[wintypes.DWORD,wintypes.DWORD]
    win.CreateToolhelp32Snapshot.restype=wintypes.HANDLE
    for func in (win.Process32FirstW, win.Process32NextW):
        func.argtypes=[wintypes.HANDLE,ctypes.POINTER(Entry)]
    snapshot=win.CreateToolhelp32Snapshot(2,0)
    if snapshot==wintypes.HANDLE(-1).value:
        raise ctypes.WinError(ctypes.get_last_error())
    try:
        entry=Entry()
        entry.size=ctypes.sizeof(entry)
        ok=win.Process32FirstW(snapshot,ctypes.byref(entry))
        while ok:
            yield entry.name,entry.pid
            ok=win.Process32NextW(snapshot,ctypes.byref(entry))
        if ctypes.get_last_error()!=18:
            raise ctypes.WinError(ctypes.get_last_error())
    finally:
        win.CloseHandle(snapshot)


def require_game_idle(root):
    if (root/"pause-subtitles.flag").exists():
        raise RuntimeError("Subtitle experiment paused")
    if (root/"skip-subtitle-trial.flag").exists():
        raise RuntimeError("Subtitle experiment skipped")
    names={"fm.exe","fm26.exe","fm27.exe","wow.exe","wowclassic.exe"}
    custom=root/"game-processes.json"
    if custom.is_file():names.update(n.casefold() for n in json.loads(custom.read_text(encoding="utf-8-sig")) if isinstance(n,str))
    win=ctypes.WinDLL("kernel32",use_last_error=True)
    win.OpenProcess.argtypes=[wintypes.DWORD,wintypes.BOOL,wintypes.DWORD]
    win.OpenProcess.restype=wintypes.HANDLE
    win.CloseHandle.argtypes=[wintypes.HANDLE]
    win.QueryFullProcessImageNameW.argtypes=[wintypes.HANDLE,wintypes.DWORD,wintypes.LPWSTR,ctypes.POINTER(wintypes.DWORD)]
    for name,pid in processes(win):
        if name.casefold() in names:
            raise RuntimeError("Game running; subtitle experiment deferred")
        proc=win.OpenProcess(0x1000,False,pid)
        if proc:
            try:
                buf=ctypes.create_unicode_buffer(2048);size=wintypes.DWORD(len(buf))
                if win.QueryFullProcessImageNameW(proc,0,buf,ctypes.byref(size)):
                    path=buf.value.casefold()
                    if path.endswith(("\\steamapps\\common\\wallpaper_engine\\wallpaper32.exe",
                                      "\\steamapps\\common\\wallpaper_engine\\wallpaper64.exe")):
                        continue
                    if "\\steamapps\\common\\" in path or "\\xboxgames\\" in path:
                        raise RuntimeError("Game running; subtitle experiment deferred")
            finally:win.CloseHandle(proc)


def require_workbench(root):
    require_game_idle(root)
    state=Path(r"D:\Applications\AVBD-ControlCenter\state")
    def read(path):
        return json.loads(path.read_text(encoding="utf-8-sig"))
    worker=read(state/"library-worker.json")
    stop=state/"library-worker-stop.json"
    if stop.exists() and read(stop).get("instance")==worker.get("instance"):
        raise RuntimeError("Workbench is stopping")
    win=ctypes.WinDLL("kernel32",use_last_error=True)
    win.OpenProcess.argtypes=[wintypes.DWORD,wintypes.BOOL,wintypes.DWORD]
    win.OpenProcess.restype=wintypes.HANDLE
    win.GetProcessTimes.argtypes=[wintypes.HANDLE]+[ctypes.POINTER(wintypes.FILETIME)]*4
    win.CloseHandle.argtypes=[wintypes.HANDLE]
    handle=win.OpenProcess(0x1000,False,worker["pid"])
    if not handle:raise RuntimeError("Workbench worker has exited")
    creation,exit_time,kernel,user=[wintypes.FILETIME() for _ in range(4)]
    try:
        if not win.GetProcessTimes(handle,*[ctypes.byref(t) for t in (creation,exit_time,kernel,user)]):
            raise RuntimeError("Worker identity unavailable")
        ticks=(creation.dwHighDateTime<<32)+creation.dwLowDateTime+504911232000000000
        if ticks!=worker.get("started") or exit_time.dwLowDateTime or exit_time.dwHighDateTime:
            raise RuntimeError("Workbench worker identity changed")
    finally:win.CloseHandle(handle)


if __name__=="__main__":
    import sys
    try:require_workbench(Path(sys.argv[1]))
    except (RuntimeError,OSError,ValueError) as exc:
        print("因游戏运行暂缓" if "Game running" in str(exc) else "工作台或字幕任务尚未就绪")
        sys.exit(20)
