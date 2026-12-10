"""Hard worker memory/CPU limits. Unsupported platforms fail closed."""
import os
import sys


def child_limits(memory_bytes,cpu_seconds,parent_pid):
    if sys.platform=='linux':
        import ctypes
        import math
        import resource
        import signal
        # Kill the worker if its supervisor disappears, including during startup.
        libc=ctypes.CDLL(None,use_errno=True)
        if libc.prctl(1,signal.SIGKILL,0,0,0)!=0:raise OSError(ctypes.get_errno(),'Parent-death guard failed')
        if os.getppid()!=parent_pid:raise RuntimeError('Supervisor disappeared')
        resource.setrlimit(resource.RLIMIT_AS,(memory_bytes,memory_bytes))
        cpu=max(1,math.ceil(cpu_seconds))
        resource.setrlimit(resource.RLIMIT_CPU,(cpu,cpu))
        resource.setrlimit(resource.RLIMIT_CORE,(0,0))
        resource.setrlimit(resource.RLIMIT_NOFILE,(64,64))
    elif os.name!='nt':raise ValueError('Hard soak limits support Windows and Linux only')


class ProcessLimits:
    def __init__(self,process,memory_bytes,cpu_seconds):
        self.process=process;self.job=None
        if os.name=='nt':self.windows(memory_bytes,cpu_seconds)
        elif sys.platform!='linux':raise ValueError('Hard soak limits support Windows and Linux only')

    def windows(self,memory_bytes,cpu_seconds):
        import ctypes as c
        from ctypes import wintypes as w
        class Basic(c.Structure):
            _fields_=[('PerProcessUserTimeLimit',c.c_longlong),('PerJobUserTimeLimit',c.c_longlong),
                ('LimitFlags',w.DWORD),('MinimumWorkingSetSize',c.c_size_t),('MaximumWorkingSetSize',c.c_size_t),
                ('ActiveProcessLimit',w.DWORD),('Affinity',c.c_size_t),('PriorityClass',w.DWORD),('SchedulingClass',w.DWORD)]
        class IO(c.Structure):
            _fields_=[(name,c.c_ulonglong) for name in ('ReadOperationCount','WriteOperationCount','OtherOperationCount','ReadTransferCount','WriteTransferCount','OtherTransferCount')]
        class Extended(c.Structure):
            _fields_=[('BasicLimitInformation',Basic),('IoInfo',IO),('ProcessMemoryLimit',c.c_size_t),
                ('JobMemoryLimit',c.c_size_t),('PeakProcessMemoryUsed',c.c_size_t),('PeakJobMemoryUsed',c.c_size_t)]
        class Accounting(c.Structure):
            _fields_=[(name,c.c_longlong) for name in ('TotalUserTime','TotalKernelTime','ThisPeriodTotalUserTime','ThisPeriodTotalKernelTime')]+[(name,w.DWORD) for name in ('TotalPageFaultCount','TotalProcesses','ActiveProcesses','TotalTerminatedProcesses')]
        kernel=c.WinDLL('kernel32',use_last_error=True)
        kernel.CreateJobObjectW.argtypes=[c.c_void_p,w.LPCWSTR];kernel.CreateJobObjectW.restype=w.HANDLE
        kernel.SetInformationJobObject.argtypes=[w.HANDLE,c.c_int,c.c_void_p,w.DWORD];kernel.SetInformationJobObject.restype=w.BOOL
        kernel.QueryInformationJobObject.argtypes=[w.HANDLE,c.c_int,c.c_void_p,w.DWORD,c.c_void_p];kernel.QueryInformationJobObject.restype=w.BOOL
        kernel.AssignProcessToJobObject.argtypes=[w.HANDLE,w.HANDLE];kernel.AssignProcessToJobObject.restype=w.BOOL
        kernel.TerminateJobObject.argtypes=[w.HANDLE,w.UINT];kernel.TerminateJobObject.restype=w.BOOL
        kernel.CloseHandle.argtypes=[w.HANDLE];kernel.CloseHandle.restype=w.BOOL
        job=kernel.CreateJobObjectW(None,None)
        if not job:raise c.WinError(c.get_last_error())
        self.kernel,self.job,self.Extended,self.Accounting=kernel,job,Extended,Accounting
        try:
            info=Extended()
            info.BasicLimitInformation.LimitFlags=0x2000|0x200|0x4|0x8
            info.BasicLimitInformation.PerJobUserTimeLimit=int(cpu_seconds*10000000)
            info.BasicLimitInformation.ActiveProcessLimit=1
            info.JobMemoryLimit=memory_bytes
            if not kernel.SetInformationJobObject(job,9,c.byref(info),c.sizeof(info)):raise c.WinError(c.get_last_error())
            if not kernel.AssignProcessToJobObject(job,w.HANDLE(int(self.process._handle))):raise c.WinError(c.get_last_error())
        except BaseException:self.close();raise

    def usage(self):
        if self.job:
            import ctypes as c
            info=self.Extended();account=self.Accounting()
            if not self.kernel.QueryInformationJobObject(self.job,9,c.byref(info),c.sizeof(info),None):raise c.WinError(c.get_last_error())
            if not self.kernel.QueryInformationJobObject(self.job,1,c.byref(account),c.sizeof(account),None):raise c.WinError(c.get_last_error())
            return dict(memory_peak_bytes=info.PeakJobMemoryUsed,cpu_seconds=(account.TotalUserTime+account.TotalKernelTime)/10000000)
        try:
            for attempt in range(10):
                status=(__import__('pathlib').Path('/proc')/str(self.process.pid)/'status').read_text()
                peak=next((v.split()[1] for v in status.splitlines() if v.startswith('VmPeak:')),None)
                stat=(__import__('pathlib').Path('/proc')/str(self.process.pid)/'stat').read_text().rsplit(')',1)[1].split()
                # Linux drops VmPeak on exit while /proc/stat still exposes final CPU ticks.
                # Preserve those ticks; the supervisor retains the maximum prior memory sample.
                if peak is None and stat[0] not in ('Z','X','x'):
                    if attempt==9:raise RuntimeError('Live worker memory accounting unavailable')
                    __import__('time').sleep(.001)
                    continue
                memory=0 if peak is None else int(peak)*1024
                return dict(memory_peak_bytes=memory,cpu_seconds=(int(stat[11])+int(stat[12]))/os.sysconf('SC_CLK_TCK'))
        except FileNotFoundError:return {}

    def stop(self):
        if self.job:self.kernel.TerminateJobObject(self.job,2)
        elif self.process.poll() is None:
            import signal
            try:os.killpg(self.process.pid,signal.SIGKILL)
            except ProcessLookupError:pass

    def close(self):
        if self.job:self.kernel.CloseHandle(self.job);self.job=None
