"""Windows kill-on-close jobs retain descendant ownership after a leader exits."""
import ctypes
from ctypes import wintypes
import os
import subprocess
import threading


class _ThreadEntry(ctypes.Structure):
    _fields_ = [('size', wintypes.DWORD), ('usage', wintypes.DWORD),
                ('thread_id', wintypes.DWORD), ('process_id', wintypes.DWORD),
                ('base_priority', wintypes.LONG), ('delta_priority', wintypes.LONG),
                ('flags', wintypes.DWORD)]


def _resume_initial_thread(kernel, pid):
    # Popen retains the process handle but closes its primary thread handle.
    # The process is suspended before user code begins, so exactly one
    # thread must match. Verify the owner again on the opened thread handle.
    snapshot = kernel.CreateToolhelp32Snapshot(0x00000004, 0)  # TH32CS_SNAPTHREAD
    if snapshot == ctypes.c_void_p(-1).value:
        raise ctypes.WinError(ctypes.get_last_error())
    try:
        entry = _ThreadEntry(size=ctypes.sizeof(_ThreadEntry))
        found = kernel.Thread32First(snapshot, ctypes.byref(entry))
        thread_id = None
        while found:
            if entry.size >= _ThreadEntry.process_id.offset + ctypes.sizeof(wintypes.DWORD) and entry.process_id == pid:
                if thread_id is not None:
                    raise OSError('Suspended process has more than one thread')
                thread_id = entry.thread_id
            entry.size = ctypes.sizeof(entry)
            found = kernel.Thread32Next(snapshot, ctypes.byref(entry))
        error = ctypes.get_last_error()
        if error != 18:  # ERROR_NO_MORE_FILES
            raise ctypes.WinError(error)
    finally:
        kernel.CloseHandle(snapshot)
    if thread_id is None:
        raise OSError('Cannot find initial thread of suspended process')
    # THREAD_SUSPEND_RESUME | THREAD_QUERY_LIMITED_INFORMATION
    thread = kernel.OpenThread(0x0002 | 0x0800, False, thread_id)
    if not thread:
        raise ctypes.WinError(ctypes.get_last_error())
    try:
        if kernel.GetProcessIdOfThread(thread) != pid:
            raise OSError('Initial thread no longer belongs to the new process')
        count = kernel.ResumeThread(thread)
        if count == 0xffffffff:
            raise ctypes.WinError(ctypes.get_last_error())
        if count != 1:
            raise OSError('Unexpected suspend count on initial thread')
    finally:
        kernel.CloseHandle(thread)


class ProcessJob:
    def __init__(self):
        self.handle = None
        self._lock = threading.RLock()
        if os.name != 'nt':
            return
        kernel = ctypes.WinDLL('kernel32', use_last_error=True)
        self.kernel = kernel
        kernel.CreateJobObjectW.argtypes = [ctypes.c_void_p, wintypes.LPCWSTR]
        kernel.CreateJobObjectW.restype = wintypes.HANDLE
        kernel.SetInformationJobObject.argtypes = [wintypes.HANDLE, ctypes.c_int, ctypes.c_void_p, wintypes.DWORD]
        kernel.AssignProcessToJobObject.argtypes = [wintypes.HANDLE, wintypes.HANDLE]
        kernel.CloseHandle.argtypes = [wintypes.HANDLE]
        kernel.CreateToolhelp32Snapshot.argtypes = [wintypes.DWORD, wintypes.DWORD]
        kernel.CreateToolhelp32Snapshot.restype = wintypes.HANDLE
        kernel.Thread32First.argtypes = kernel.Thread32Next.argtypes = [
            wintypes.HANDLE, ctypes.POINTER(_ThreadEntry)]
        kernel.OpenThread.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
        kernel.OpenThread.restype = wintypes.HANDLE
        kernel.GetProcessIdOfThread.argtypes = kernel.ResumeThread.argtypes = [wintypes.HANDLE]
        kernel.GetProcessIdOfThread.restype = kernel.ResumeThread.restype = wintypes.DWORD
        class BasicLimits(ctypes.Structure):
            _fields_ = [('process_time', ctypes.c_int64), ('job_time', ctypes.c_int64),
                        ('flags', wintypes.DWORD), ('minimum', ctypes.c_size_t),
                        ('maximum', ctypes.c_size_t), ('active', wintypes.DWORD),
                        ('affinity', ctypes.c_size_t), ('priority', wintypes.DWORD),
                        ('scheduling', wintypes.DWORD)]
        class IoCounters(ctypes.Structure):
            _fields_ = [(name, ctypes.c_uint64) for name in ('read', 'write', 'other', 'read_bytes', 'write_bytes', 'other_bytes')]
        class ExtendedLimits(ctypes.Structure):
            _fields_ = [('basic', BasicLimits), ('io', IoCounters),
                        ('process_memory', ctypes.c_size_t), ('job_memory', ctypes.c_size_t),
                        ('peak_process_memory', ctypes.c_size_t), ('peak_job_memory', ctypes.c_size_t)]
        handle = kernel.CreateJobObjectW(None, None)
        if not handle:
            raise ctypes.WinError(ctypes.get_last_error())
        limits = ExtendedLimits()
        limits.basic.flags = 0x2000  # JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE
        if not kernel.SetInformationJobObject(handle, 9, ctypes.byref(limits), ctypes.sizeof(limits)):
            error = ctypes.get_last_error()
            kernel.CloseHandle(handle)
            raise ctypes.WinError(error)
        self.handle = handle

    def add(self, process):
        if os.name == 'nt':
            with self._lock:
                if self.handle is None:
                    raise ValueError('Cannot add a process to a closed job')
                if not self.kernel.AssignProcessToJobObject(self.handle, int(process._handle)):
                    raise ctypes.WinError(ctypes.get_last_error())

    def popen(self, *args, **kwargs):
        if os.name != 'nt':
            return subprocess.Popen(*args, **kwargs)
        with self._lock:
            if self.handle is None:
                raise ValueError('Cannot launch a process in a closed job')
            kwargs['creationflags'] = kwargs.get('creationflags', 0) | 0x00000004  # CREATE_SUSPENDED
            process = subprocess.Popen(*args, **kwargs)
            try:
                self.add(process)
                _resume_initial_thread(self.kernel, process.pid)
            except BaseException:
                with process:
                    process.kill()
                raise
            return process

    def close(self):
        with self._lock:
            if self.handle:
                self.kernel.CloseHandle(self.handle)
                self.handle = None
