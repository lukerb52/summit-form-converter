"""Bounded, cancellable subprocess execution (no shell involved)."""
import os
import signal
import subprocess
import time


class ProcessCancelled(RuntimeError):
    """A requested cancellation, not a worker failure."""


def _descendant_groups(pid):
    # Linux workers may start their own sessions (e.g. per-region Tesseract).
    # Snapshot before signalling the parent, while ancestry is still available.
    parents = {}
    try:
        for name in os.listdir('/proc'):
            if not name.isdigit():
                continue
            try:
                with open('/proc/' + name + '/stat') as source:
                    fields = source.read().rsplit(')', 1)[1].split()
                parents[int(name)] = (int(fields[1]), int(fields[2]))
            except (OSError, ValueError, IndexError):
                continue
    except OSError:
        return set()
    descendants = {pid}
    while True:
        found = {child for child, (parent, _) in parents.items() if parent in descendants}
        if found <= descendants:
            break
        descendants.update(found)
    return {parents[child][1] for child in descendants if child in parents
            and parents[child][1] != os.getpgrp()}


def terminate_tree(process, grace=0.5):
    """Stop an isolated process and its children; all waits are bounded.

    Call even if the leader has exited: descendants may still hold its pipes.
    """
    if os.name == 'nt':
        try:
            subprocess.run(['taskkill', '/PID', str(process.pid), '/T', '/F'],
                           stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                           timeout=grace + 1, check=False)
        except (OSError, subprocess.TimeoutExpired):
            pass
        try:
            process.kill()
        except OSError:
            pass
    else:
        groups = _descendant_groups(process.pid) | {process.pid}
        for sig in (signal.SIGTERM, signal.SIGKILL):
            for group in groups:
                try:
                    os.killpg(group, sig)
                except ProcessLookupError:
                    pass
            if sig == signal.SIGTERM:
                # The leader can exit before its children; retain the grace period.
                time.sleep(grace)
    try:
        process.communicate(timeout=grace)
    except (subprocess.TimeoutExpired, OSError):
        # An escaped/reparented descendant can keep a pipe open indefinitely.
        # Never use Popen's context manager here: __exit__ waits without a limit.
        for stream in (process.stdout, process.stderr):
            if stream is not None:
                stream.close()
        try:
            process.wait(timeout=grace)
        except subprocess.TimeoutExpired:
            pass


def run_process(command, *, cancel=None, timeout=None, label='Operation', env=None):
    """Return CompletedProcess; raise ProcessCancelled or RuntimeError on limits."""
    def check(deadline):
        if cancel and cancel():
            raise ProcessCancelled(f'{label} cancelled. You can retry when ready.')
        if deadline is not None and time.monotonic() >= deadline:
            raise RuntimeError(f'{label} timeout exceeded')

    deadline = None if timeout is None else time.monotonic() + timeout
    check(deadline)
    options = ({'creationflags': subprocess.CREATE_NEW_PROCESS_GROUP}
               if os.name == 'nt' else {'start_new_session': True})
    import sys
    if getattr(sys, 'frozen', False) and str(command[0]) != sys.executable:
        from appinfo import external_environment
        env = external_environment(env)
    process = subprocess.Popen(command, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                               text=True, env=env, **options)
    try:
        while True:
            check(deadline)
            try:
                stdout, stderr = process.communicate(timeout=0.1)
                check(deadline)
                return subprocess.CompletedProcess(command, process.returncode, stdout, stderr)
            except subprocess.TimeoutExpired:
                continue
    except BaseException:
        terminate_tree(process)
        raise
    finally:
        for stream in (process.stdout, process.stderr):
            if stream is not None:
                stream.close()
