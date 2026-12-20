"""Short-lived, read-only native protection for physical file observations."""

from contextlib import contextmanager
import os
import select
import stat
import sys


class PhysicalReadChanged(Exception):
    """The native read window cannot establish continuous observation."""


def _path_identity(path, validate_entry):
    def details(entry):
        node = entry.st_dev, entry.st_ino, entry.st_mode
        return node if stat.S_ISDIR(entry.st_mode) else (*node, entry.st_size, entry.st_mtime_ns, entry.st_ctime_ns)

    try:
        entry = path.lstat()
    except FileNotFoundError:
        return None
    if validate_entry is not None:
        validate_entry(entry)
    try:
        return details(entry), details(path.stat())
    except FileNotFoundError as exc:
        if validate_entry is not None:
            raise PhysicalReadChanged() from exc
        return details(entry), None


def observe_path_identity(path, *, validate_entry=None):
    """Identify the current named input, including native change time for Windows files."""
    before = _path_identity(path, validate_entry)
    if before is None or before[1] is None or os.name != "nt" or not stat.S_ISREG(before[1][2]):
        return before
    # The name's ctime can be creation time. Ask the OS about the opened file
    # and verify it is still the admitted physical input.
    with path.open("rb") as stream:
        opened = os.fstat(stream.fileno())
        changed = windows_file_change_time(stream.fileno())
        if not os.path.samestat(path.stat(), opened) or _path_identity(path, validate_entry) != before:
            raise PhysicalReadChanged()
        return (*before, changed)


def _windows_path(path):
    name = str(path)
    if not name.startswith("\\\\?\\"):
        return "\\\\?\\UNC\\" + name[2:] if name.startswith("\\\\") else "\\\\?\\" + name
    return name


def _require_windows_handle(handle, ctypes):
    if handle in (None, ctypes.c_void_p(-1).value):
        error = ctypes.get_last_error()
        if error in (32, 33):  # Sharing or lock violation.
            raise PhysicalReadChanged()
        raise ctypes.WinError(error)


def _open_windows(path, access, share, flags):
    import ctypes
    from ctypes import wintypes

    kernel = ctypes.WinDLL("kernel32", use_last_error=True)
    create = kernel.CreateFileW
    create.argtypes = (wintypes.LPCWSTR, wintypes.DWORD, wintypes.DWORD, ctypes.c_void_p,
                       wintypes.DWORD, wintypes.DWORD, wintypes.HANDLE)
    create.restype = wintypes.HANDLE
    close = kernel.CloseHandle
    close.argtypes = (wintypes.HANDLE,)
    close.restype = wintypes.BOOL
    handle = create(_windows_path(path), access, share, None, 3, flags, None)
    _require_windows_handle(handle, ctypes)
    return handle, close


@contextmanager
def _windows_read_descriptor(path, share):
    import msvcrt

    handle, close = _open_windows(path, 0x80000000, share, 0x00200000)
    try:
        descriptor = msvcrt.open_osfhandle(handle, os.O_RDONLY | os.O_BINARY)
    except OSError:
        close(handle)
        raise
    try:
        yield descriptor
    finally:
        os.close(descriptor)


def windows_shared_read(path):
    # Reads and replacement remain possible. Conflicting writes through this
    # physical file fail while the descriptor is retained.
    return _windows_read_descriptor(path, 0x01 | 0x04)


def windows_read_input(path):
    """Open a named input with the read, write and delete sharing used by Git."""
    return _windows_read_descriptor(path, 0x01 | 0x02 | 0x04)


def windows_file_change_time(descriptor):
    """Read NTFS-style ChangeTime from an already admitted file handle."""
    import ctypes
    import msvcrt
    from ctypes import wintypes

    class BasicInfo(ctypes.Structure):
        _fields_ = [("CreationTime", ctypes.c_longlong), ("LastAccessTime", ctypes.c_longlong),
                    ("LastWriteTime", ctypes.c_longlong), ("ChangeTime", ctypes.c_longlong),
                    ("FileAttributes", wintypes.DWORD)]

    query = ctypes.WinDLL("kernel32", use_last_error=True).GetFileInformationByHandleEx
    query.argtypes = (wintypes.HANDLE, ctypes.c_int, ctypes.c_void_p, wintypes.DWORD)
    query.restype = wintypes.BOOL
    info = BasicInfo()
    if not query(msvcrt.get_osfhandle(descriptor), 0, ctypes.byref(info), ctypes.sizeof(info)):  # FileBasicInfo
        raise ctypes.WinError(ctypes.get_last_error())
    return info.ChangeTime


@contextmanager
def _kqueue_window(descriptor, notes):
    with select.kqueue() as channel:
        event = select.kevent(descriptor, filter=select.KQ_FILTER_VNODE, flags=select.KQ_EV_ADD, fflags=notes)
        channel.control([event], 0, 0)
        yield
        if channel.control(None, 1, 0):
            raise PhysicalReadChanged()


@contextmanager
def shared_read_protection(descriptor):
    if sys.platform == "linux":
        import fcntl
        import signal

        # A read lease also conflicts with an existing shared writable mapping.
        # SIGURG retains its default ignored disposition.
        if signal.getsignal(signal.SIGURG) not in (signal.SIG_DFL, signal.SIG_IGN):
            raise PhysicalReadChanged()
        fcntl.fcntl(descriptor, fcntl.F_SETSIG, signal.SIGURG)
        fcntl.fcntl(descriptor, fcntl.F_SETLEASE, fcntl.F_RDLCK)
        yield
        # Descriptor cleanup belongs to the caller.
        if fcntl.fcntl(descriptor, fcntl.F_GETLEASE) != fcntl.F_RDLCK:
            raise PhysicalReadChanged()
    elif hasattr(select, "kqueue"):
        notes = (select.KQ_NOTE_WRITE | select.KQ_NOTE_EXTEND | select.KQ_NOTE_DELETE
                 | select.KQ_NOTE_RENAME | select.KQ_NOTE_REVOKE)
        with _kqueue_window(descriptor, notes):
            yield
    else:
        raise PhysicalReadChanged()


@contextmanager
def pin_windows_directory(path):
    # FILE_LIST_DIRECTORY with no DELETE sharing, plus backup semantics and
    # open-reparse-point. The caller checks the admitted path chain separately.
    handle, close = _open_windows(path, 0x01, 0x01 | 0x02, 0x02000000 | 0x00200000)
    try:
        yield
    finally:
        close(handle)


@contextmanager
def _windows_directory_changes(path):
    import ctypes
    from ctypes import wintypes

    kernel = ctypes.WinDLL("kernel32", use_last_error=True)
    begin = kernel.FindFirstChangeNotificationW
    begin.argtypes = (wintypes.LPCWSTR, wintypes.BOOL, wintypes.DWORD)
    begin.restype = wintypes.HANDLE
    finish = kernel.FindCloseChangeNotification
    finish.argtypes = (wintypes.HANDLE,)
    finish.restype = wintypes.BOOL
    wait = kernel.WaitForSingleObject
    wait.argtypes = (wintypes.HANDLE, wintypes.DWORD)
    wait.restype = wintypes.DWORD
    # File names, directory names, attributes and security. Use the separate
    # file reader protection for content, which can be buffered by the OS.
    handle = begin(_windows_path(path), False, 0x01 | 0x02 | 0x04 | 0x100)
    _require_windows_handle(handle, ctypes)
    try:
        yield
        outcome = wait(handle, 0)
        if outcome != 0x102:  # WAIT_TIMEOUT means the watch remains unsignaled.
            raise PhysicalReadChanged()
    finally:
        finish(handle)


@contextmanager
def _linux_directory_changes(descriptor):
    import ctypes

    library = ctypes.CDLL(None, use_errno=True)
    init = library.inotify_init1
    init.argtypes = (ctypes.c_int,)
    init.restype = ctypes.c_int
    add = library.inotify_add_watch
    add.argtypes = (ctypes.c_int, ctypes.c_char_p, ctypes.c_uint32)
    add.restype = ctypes.c_int
    # ATTRIB, MOVED_FROM, MOVED_TO, CREATE, DELETE, DELETE_SELF, MOVE_SELF,
    # ONLYDIR. An overflow or a removed watch also delivers a readable event.
    events = 0x04 | 0x40 | 0x80 | 0x100 | 0x200 | 0x400 | 0x800 | 0x01000000
    watcher = init(os.O_CLOEXEC | os.O_NONBLOCK)
    if watcher < 0:
        code = ctypes.get_errno()
        raise OSError(code, os.strerror(code))
    try:
        # Subscribe to the inode already opened by the reader.
        if add(watcher, os.fsencode(f"/proc/self/fd/{descriptor}"), events) < 0:
            code = ctypes.get_errno()
            raise OSError(code, os.strerror(code))
        yield
        try:
            os.read(watcher, 4096)
        except BlockingIOError:
            pass
        else:
            raise PhysicalReadChanged()
    finally:
        os.close(watcher)


@contextmanager
def directory_changes(path, descriptor):
    """Raise if the bounded namespace observation changes or cannot be read."""
    if os.name == "nt":
        with _windows_directory_changes(path):
            yield
    elif sys.platform == "linux":
        with _linux_directory_changes(descriptor):
            yield
    elif hasattr(select, "kqueue"):
        notes = (select.KQ_NOTE_WRITE | select.KQ_NOTE_ATTRIB | select.KQ_NOTE_DELETE
                 | select.KQ_NOTE_RENAME | select.KQ_NOTE_REVOKE)
        with _kqueue_window(descriptor, notes):
            yield
    else:
        raise PhysicalReadChanged()
