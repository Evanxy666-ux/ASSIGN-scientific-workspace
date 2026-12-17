"""Budget-limited subprocess for a single frozen structure traversal."""
import json
import os
from pathlib import Path
import sys


def limit_memory():
    limit=1024**3
    if os.name!="nt":
        import resource
        resource.setrlimit(resource.RLIMIT_AS,(limit,limit))
        return
    import ctypes as c
    from ctypes import wintypes as w

    class Basic(c.Structure):
        _fields_=[("process_time",c.c_int64),("job_time",c.c_int64),("flags",w.DWORD),
                  ("min_ws",c.c_size_t),("max_ws",c.c_size_t),("processes",w.DWORD),
                  ("affinity",c.c_size_t),("priority",w.DWORD),("scheduling",w.DWORD)]

    class Extended(c.Structure):
        _fields_=[("basic",Basic),("io",c.c_uint64*6),("process_memory",c.c_size_t),
                  ("job_memory",c.c_size_t),("peak_process",c.c_size_t),("peak_job",c.c_size_t)]
    win=c.WinDLL("kernel32",use_last_error=True)
    win.CreateJobObjectW.argtypes=[c.c_void_p,w.LPCWSTR]
    win.CreateJobObjectW.restype=w.HANDLE
    win.SetInformationJobObject.argtypes=[w.HANDLE,c.c_int,c.c_void_p,w.DWORD]
    win.GetCurrentProcess.restype=w.HANDLE
    win.AssignProcessToJobObject.argtypes=[w.HANDLE,w.HANDLE]
    job=win.CreateJobObjectW(None,None)
    caps=Extended()
    caps.basic.flags=0x100
    caps.process_memory=limit
    if not (job and win.SetInformationJobObject(job,9,c.byref(caps),c.sizeof(caps))
            and win.AssignProcessToJobObject(job,win.GetCurrentProcess())):
        raise ValueError("DISTANCE_MEMORY_LIMIT_UNAVAILABLE")


def main():
    from .geometry_contacts import distance_analysis
    limit_memory()
    directory=Path(sys.argv[1])
    source,contract=directory/"structure",directory/"review.json"
    if source.stat().st_size>10_000_000 or contract.stat().st_size>2_000_000:
        raise ValueError("DISTANCE_INPUT_LIMIT")
    result=distance_analysis(source.read_bytes(),sys.argv[2],json.loads(contract.read_bytes()))
    raw=json.dumps(result,sort_keys=True,allow_nan=False).encode()
    if len(raw)>16*1024**2:
        raise ValueError("DISTANCE_RESULT_LIMIT")
    (directory/"result.json").write_bytes(raw)


if __name__=="__main__":
    try:
        main()
    except (ValueError,MemoryError,KeyError,IndexError) as exc:
        reason=str(exc)
        print(reason if reason.isascii() and reason.replace("_","").isalnum() and reason.isupper()
              else "DISTANCE_INVALID_INPUT_OR_LIMIT",file=sys.stderr)
        sys.exit(1)
