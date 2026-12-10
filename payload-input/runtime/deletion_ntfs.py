"""Open a specific NTFS name, validate its handle and unlink only that name."""
import ctypes as c
from ctypes import wintypes as w
from contextlib import contextmanager, ExitStack
import hashlib
import re
import time
from pathlib import Path
import stat

api = c.WinDLL("kernel32", use_last_error=True)
def bind(name, result, *args):
    fn = getattr(api, name)
    fn.restype, fn.argtypes = result, args
    return fn

open_file = bind("CreateFileW", w.HANDLE, w.LPCWSTR, w.DWORD, w.DWORD, w.LPVOID, w.DWORD, w.DWORD, w.HANDLE)
info = bind("GetFileInformationByHandleEx", w.BOOL, w.HANDLE, c.c_int, w.LPVOID, w.DWORD)
dispose = bind("SetFileInformationByHandle", w.BOOL, w.HANDLE, c.c_int, w.LPVOID, w.DWORD)
close = bind("CloseHandle", w.BOOL, w.HANDLE)
final_path = bind("GetFinalPathNameByHandleW", w.DWORD, w.HANDLE, w.LPWSTR, w.DWORD, w.DWORD)
read_file = bind("ReadFile", w.BOOL, w.HANDLE, w.LPVOID, w.DWORD, c.POINTER(w.DWORD), w.LPVOID)
volume_info = bind("GetVolumeInformationByHandleW", w.BOOL, w.HANDLE, w.LPWSTR, w.DWORD,
                   w.LPVOID, w.LPVOID, w.LPVOID, w.LPWSTR, w.DWORD)
CONTENT_CHUNK = 4 * 1024 * 1024
MAX_CONTENT_BYTES = 256 * 1024**3
CONTENT_SECONDS = 180

class Standard(c.Structure):
    _fields_ = [("allocated", c.c_longlong), ("size", c.c_longlong), ("links", w.DWORD),
                ("pending", c.c_ubyte), ("directory", c.c_ubyte)]
class Identity(c.Structure):
    _fields_ = [("volume", c.c_ulonglong), ("id", c.c_ubyte * 16)]
class Basic(c.Structure):
    _fields_ = [(k,c.c_longlong) for k in ("created","accessed","written","changed")] + [("attrs",w.DWORD)]

def safe(path):
    p = Path(path)
    if not p.is_absolute() or not p.drive or p.drive.startswith("\\\\") or ":" in str(p)[2:] or ".." in p.parts:
        raise ValueError("无法确认本地绝对路径")
    for f in (*reversed(p.parents),p):
        if f.lstat().st_file_attributes & stat.FILE_ATTRIBUTE_REPARSE_POINT:
            raise ValueError("路径包含重解析点：" + str(f))
    return p

def require_final_path(handle, path):
    buffer = c.create_unicode_buffer(32768)
    result = final_path(handle, buffer, len(buffer), 0)
    if not 0 < result < len(buffer) or Path(buffer.value.removeprefix(chr(92)*2+"?"+chr(92))) != path:
        raise ValueError("打开文件的最终路径已变化")


@contextmanager
def fixed_parents(path):
    # Prevent a directory rename from moving the authorized name while it
    # is being read. Parent handles allow ordinary child reads and writes.
    with ExitStack() as handles:
        for parent in reversed(path.parents):
            if parent == Path(path.anchor):
                continue
            handle = open_file(str(parent), 0x80, 3, None, 3, 0x02200000, None)
            if handle == w.HANDLE(-1).value:
                raise c.WinError(c.get_last_error())
            handles.callback(close, handle)
            basic = Basic()
            if not info(handle,0,c.byref(basic),c.sizeof(basic)):
                raise c.WinError(c.get_last_error())
            if basic.attrs & stat.FILE_ATTRIBUTE_REPARSE_POINT:
                raise ValueError("路径包含重解析点："+str(parent))
            require_final_path(handle, parent)
        yield


@contextmanager
def opened(path, remove=False, content=False):
    p = safe(path)
    # DELETE stays exclusive so sharing conflicts are waited out, not bypassed.
    access = 0x80 | (0x80000000 if content or remove else 0) | (0x10000 if remove else 0)
    share = 0 if remove else 1 if content else 7
    h = open_file(str(p), access, share, None, 3, 0x00200000, None)
    if h == w.HANDLE(-1).value: raise c.WinError(c.get_last_error())
    try:
        require_final_path(h, p)
        if content or remove:
            filesystem = c.create_unicode_buffer(32)
            if not volume_info(h, None, 0, None, None, None, filesystem, len(filesystem)):
                raise c.WinError(c.get_last_error())
            if filesystem.value.upper() != "NTFS":
                raise ValueError("IDENTITY_UNPROVEN：无法确认本地 NTFS 对象")
        standard, ident, basic = Standard(), Identity(), Basic()
        for kind,data in ((1,standard),(18,ident),(0,basic)):
            if not info(h,kind,c.byref(data),c.sizeof(data)):raise c.WinError(c.get_last_error())
        if standard.directory or basic.attrs & stat.FILE_ATTRIBUTE_REPARSE_POINT:raise ValueError("目标不是普通文件")
        yield h, dict(path=str(p),fileId=f"{ident.volume:x}:{bytes(ident.id).hex()}",size=standard.size,
                      allocated=standard.allocated,links=standard.links,written=basic.written,created=basic.created)
    finally:close(h)

def inspect(path):
    with opened(path) as (_,data):return data

class ContentVersionError(ValueError):
    """Content could not be established from the authorized handle."""


def content_sha(handle, size):
    if not 0 <= size <= MAX_CONTENT_BYTES:
        raise ContentVersionError("IDENTITY_UNPROVEN：超出内容核验读取预算")
    deadline = time.monotonic() + CONTENT_SECONDS
    digest = hashlib.sha256()
    buffer = c.create_string_buffer(min(CONTENT_CHUNK, max(1, size)))
    count = w.DWORD()
    remaining = size
    while remaining:
        if time.monotonic() >= deadline:
            raise ContentVersionError("IDENTITY_UNPROVEN：内容核验超时")
        if not read_file(handle, buffer, min(remaining, len(buffer)), c.byref(count), None):
            raise c.WinError(c.get_last_error())
        if not count.value:
            raise ContentVersionError("IDENTITY_UNPROVEN：内容核验提前读到文件结束")
        digest.update(memoryview(buffer)[:count.value])
        remaining -= count.value
    if time.monotonic() >= deadline:
        raise ContentVersionError("IDENTITY_UNPROVEN：内容核验超时")
    return digest.hexdigest()


def snapshot(path):
    with opened(path, content=True) as (handle, observed):
        return {**observed, "contentSha256": content_sha(handle, observed["size"])}


def require_content_grant(expected):
    if not re.fullmatch(r"[a-f0-9]{64}", expected.get("contentSha256") or ""):
        raise ContentVersionError("IDENTITY_UNPROVEN：缺少已确认的内容版本 "+expected["path"])


def verify_handle(handle, observed, expected):
    if any(observed[key] != expected[key] for key in ("fileId", "size", "written", "created")):
        raise ValueError("文件身份已变化："+expected["path"])
    if content_sha(handle, observed["size"]) != expected["contentSha256"]:
        raise ContentVersionError("CONTENT_VERSION_MISMATCH：内容版本已变化 "+expected["path"])


def verify_content(expected):
    require_content_grant(expected)
    with opened(expected["path"], content=True) as (handle, observed):
        verify_handle(handle, observed, expected)


def unlink(expected):
    require_content_grant(expected)
    path = safe(expected["path"])
    with fixed_parents(path), opened(path, remove=True) as (h,now):
        verify_handle(h, now, expected)
        require_final_path(h, path)
        flag=c.c_ubyte(1)
        if not dispose(h,4,c.byref(flag),1):raise c.WinError(c.get_last_error())
    if present(expected["path"]):raise ValueError("目标路径仍存在")
    return now["allocated"] if now["links"]==1 else 0
first_link=bind("FindFirstFileNameW",w.HANDLE,w.LPCWSTR,w.DWORD,c.POINTER(w.DWORD),w.LPWSTR)
next_link=bind("FindNextFileNameW",w.BOOL,w.HANDLE,c.POINTER(w.DWORD),w.LPWSTR)
end_links=bind("FindClose",w.BOOL,w.HANDLE)
def names(path):
    p=safe(path);buf=c.create_unicode_buffer(32768);n=w.DWORD(len(buf))
    h=first_link(str(p),0,c.byref(n),buf)
    if h==w.HANDLE(-1).value:raise c.WinError(c.get_last_error())
    try:
        result=[str(Path(p.drive+buf.value))]
        while True:
            n.value=len(buf)
            if not next_link(h,c.byref(n),buf):
                if c.get_last_error()!=38:raise c.WinError(c.get_last_error())
                return sorted(result)
            result.append(str(Path(p.drive+buf.value)))
    finally:end_links(h)

SHARING_ERRORS = {32, 33, 1224}  # Sharing violation, lock violation, user-mapped file.
WAIT_DELAYS = (0.25, 0.5, 1.0, 2.0)
nt = c.WinDLL("ntdll")

class IoStatusBlock(c.Structure):
    _fields_ = [("status", c.c_void_p), ("information", c.c_size_t)]

query_file = nt.NtQueryInformationFile
query_file.argtypes = [w.HANDLE, c.POINTER(IoStatusBlock), w.LPVOID, w.ULONG, c.c_int]
query_file.restype = c.c_long
open_process = bind("OpenProcess", w.HANDLE, w.DWORD, w.BOOL, w.DWORD)
process_image = bind("QueryFullProcessImageNameW", w.BOOL, w.HANDLE, w.DWORD, w.LPWSTR, c.POINTER(w.DWORD))

def present(path):
    try:
        Path(path).lstat()
        return True
    except FileNotFoundError:
        return False

def use_details(path, error):
    """Read-only PID snapshot. Keep error codes even when attribution is unavailable."""
    result = dict(path=str(path), winerror=error.winerror, message=error.strerror or str(error),
                  pids=[], processes=[], diagnostic="unavailable")
    try:
        with opened(path) as (handle, _):
            width = c.sizeof(c.c_size_t)
            io = IoStatusBlock()
            for capacity in (64, 256, 1024):
                buf = (c.c_size_t * capacity)()
                code = query_file(handle, c.byref(io), c.byref(buf), c.sizeof(buf), 47) & 0xffffffff
                if code == 0:
                    count = c.c_uint.from_buffer(buf).value
                    if count < capacity and io.information >= (count + 1) * width:
                        result["pids"] = sorted({int(buf[i]) for i in range(1, count + 1) if buf[i]})
                        result["diagnostic"] = "NTFS FileProcessIdsUsingFileInformation"
                    break
                result["diagnostic"] = f"NTSTATUS 0x{code:08x}"
                if code not in (0x80000005, 0xc0000004, 0xc0000023):
                    break
    except (OSError, ValueError) as ex:
        result["diagnostic"] = str(ex)
    for pid in result["pids"]:
        name = ""
        handle = open_process(0x1000, False, pid)  # PROCESS_QUERY_LIMITED_INFORMATION
        if handle:
            try:
                chars = w.DWORD(32768)
                image = c.create_unicode_buffer(chars.value)
                if process_image(handle, 0, image, c.byref(chars)):
                    name = Path(image.value).name
            finally:
                close(handle)
        result["processes"].append(dict(pid=pid, name=name))
    return result

class FileInUse(OSError):
    def __init__(self, details):
        self.details = details
        holders = ", ".join(f"{p['name'] or 'PID'} {p['pid']}" for p in details["processes"]) or "未确认进程"
        super().__init__(f"等待文件释放超时，Win32 {details['winerror']}，占用候选 {holders}：{details['path']}（{details['message']}）")

def retry_sharing(path, operation, on_wait):
    """Rerun the identity-protected operation after a bounded sharing wait."""
    for delay in (*WAIT_DELAYS, None):
        try:
            return operation()
        except OSError as ex:
            if getattr(ex, "winerror", None) not in SHARING_ERRORS:
                raise
            if delay == WAIT_DELAYS[0] or delay is None:
                details = use_details(path, ex)
                on_wait(details)
            if delay is None:
                raise FileInUse(details) from ex
            time.sleep(delay)
