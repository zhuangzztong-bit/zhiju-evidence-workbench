"""Run one native Windows child with bounded logs and controlled recovery."""
from __future__ import annotations

import argparse
import ctypes
from ctypes import wintypes
import logging
from logging.handlers import RotatingFileHandler
import os
from pathlib import Path
import subprocess
import sys
import threading
import time

from operations import InstanceLock, load_config


def bind_job_lifetime():
    """Children die with this supervisor, including a forced Task Scheduler stop."""
    if sys.platform != "win32":
        raise RuntimeError("This supervisor requires native Windows")

    class BasicLimits(ctypes.Structure):
        _fields_ = [("PerProcessUserTimeLimit", ctypes.c_longlong),
                    ("PerJobUserTimeLimit", ctypes.c_longlong), ("LimitFlags", wintypes.DWORD),
                    ("MinimumWorkingSetSize", ctypes.c_size_t), ("MaximumWorkingSetSize", ctypes.c_size_t),
                    ("ActiveProcessLimit", wintypes.DWORD), ("Affinity", ctypes.c_size_t),
                    ("PriorityClass", wintypes.DWORD), ("SchedulingClass", wintypes.DWORD)]

    class IOCounters(ctypes.Structure):
        _fields_ = [(name, ctypes.c_ulonglong) for name in
                    ("ReadOperationCount", "WriteOperationCount", "OtherOperationCount",
                     "ReadTransferCount", "WriteTransferCount", "OtherTransferCount")]

    class ExtendedLimits(ctypes.Structure):
        _fields_ = [("BasicLimitInformation", BasicLimits), ("IoInfo", IOCounters),
                    ("ProcessMemoryLimit", ctypes.c_size_t), ("JobMemoryLimit", ctypes.c_size_t),
                    ("PeakProcessMemoryUsed", ctypes.c_size_t), ("PeakJobMemoryUsed", ctypes.c_size_t)]

    kernel = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel.CreateJobObjectW.argtypes = [ctypes.c_void_p, wintypes.LPCWSTR]
    kernel.CreateJobObjectW.restype = wintypes.HANDLE
    kernel.GetCurrentProcess.restype = wintypes.HANDLE
    kernel.SetInformationJobObject.argtypes = [wintypes.HANDLE, ctypes.c_int, ctypes.c_void_p, wintypes.DWORD]
    kernel.AssignProcessToJobObject.argtypes = [wintypes.HANDLE, wintypes.HANDLE]
    job = kernel.CreateJobObjectW(None, None)
    limits = ExtendedLimits()
    limits.BasicLimitInformation.LimitFlags = 0x2000  # JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE
    if not job or not kernel.SetInformationJobObject(job, 9, ctypes.byref(limits), ctypes.sizeof(limits)):
        raise ctypes.WinError(ctypes.get_last_error())
    if not kernel.AssignProcessToJobObject(job, kernel.GetCurrentProcess()):
        raise ctypes.WinError(ctypes.get_last_error())
    # Deliberately retain the non-inheritable handle until process termination.
    return job


def run(config_path: Path, role: str) -> None:
    config = load_config(config_path)
    root, state = Path(config["project_root"]), Path(config["instance_root"])
    stop_file = state / "control" / (role + ".stop")
    logger = logging.getLogger(role)
    logger.setLevel(logging.INFO)
    handler = RotatingFileHandler(state / "logs" / (role + ".log"), maxBytes=10 * 1024 * 1024,
                                  backupCount=5, encoding="utf-8")
    handler.setFormatter(logging.Formatter("%(asctime)s %(levelname)s %(message)s"))
    logger.addHandler(handler)
    job_handle = bind_job_lifetime()
    assert job_handle
    environment = os.environ.copy()
    environment.update(config["environment"])
    environment.update(PYTHONUTF8="1", PYTHONUNBUFFERED="1", SITE_STOP_FILE=str(stop_file),
                       CADDY_DATA_DIR=str(state / "caddy-data"))
    command = ([str(root / ".venv" / "Scripts" / "python.exe"), "-X", "utf8", "-m", "website.serve",
                "--host", "127.0.0.1", "--port", "8767"] if role == "website" else
               [config["caddy_path"], "run", "--config", str(state / "Caddyfile"), "--adapter", "caddyfile"])
    with InstanceLock(state / "control" / (role + ".lock")):
        while not stop_file.exists():
            logger.info("Starting %s", role)
            process = subprocess.Popen(command, cwd=root, env=environment, stdout=subprocess.PIPE,
                                       stderr=subprocess.STDOUT, encoding="utf-8", errors="replace",
                                       creationflags=subprocess.CREATE_NO_WINDOW)

            def collect():
                for line in process.stdout:
                    logger.info("%s", line.rstrip())

            output = threading.Thread(target=collect, daemon=True)
            output.start()
            requested = False
            while process.poll() is None:
                if stop_file.exists() and not requested:
                    requested = True
                    logger.info("Graceful shutdown requested")
                    if role == "caddy":
                        try:
                            stopped = subprocess.run([config["caddy_path"], "stop", "--address", "127.0.0.1:2019"],
                                                     cwd=root, env=environment, capture_output=True,
                                                     timeout=15, creationflags=subprocess.CREATE_NO_WINDOW)
                            if stopped.returncode:
                                logger.error("Caddy stop failed; inspect Caddy logs; backup stays blocked")
                        except subprocess.TimeoutExpired:
                            logger.error("Caddy stop timed out; backup stays blocked")
                    # website.serve watches SITE_STOP_FILE and drains HTTP requests.
                time.sleep(0.25)
            output.join(timeout=5)
            logger.info("%s exited with code %s", role, process.returncode)
            if stop_file.exists():
                break
            logger.warning("Unexpected exit; retrying in 15 seconds")
            for _ in range(60):
                if stop_file.exists():
                    break
                time.sleep(0.25)
    logger.info("Supervisor stopped")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--config", type=Path, required=True)
    parser.add_argument("--role", choices=("website", "caddy"), required=True)
    args = parser.parse_args()
    run(args.config, args.role)
