"""Limit only the process group created for this task's repair and self-test."""
from contextlib import contextmanager
from contextvars import ContextVar
import os
import signal
import subprocess
import time

from core import require


_current = ContextVar('repair', default=None)


@contextmanager
def repair(item, nonce):
    from scheduler.queueing import lease
    from rework import guard
    bound = lease(None, item['id'], nonce)
    deadline = min(bound['deadline'], guard(None, bound))
    token = _current.set((bound['id'], nonce, deadline, time.monotonic() + deadline - time.time()))
    try:
        yield
    finally:
        _current.reset(token)


def check():
    from scheduler.queueing import lease
    current = _current.get()
    if current:
        t, nonce, deadline, end = current
        lease(None, t, nonce)
        require(time.time() < deadline and time.monotonic() < end, 'reworkExpired')


def run(args, *, timeout, **kwargs):
    current = _current.get()
    if not current:
        return subprocess.run(args, timeout=timeout, **kwargs)
    check()
    _, _, deadline, end = current
    end = min(end, time.monotonic() + timeout)
    payload = kwargs.pop('input', None)
    if payload is not None:
        kwargs['stdin'] = subprocess.PIPE
    if kwargs.pop('capture_output', False):
        kwargs.update(stdout=subprocess.PIPE, stderr=subprocess.PIPE)
    checked = kwargs.pop('check', False)
    with subprocess.Popen(args, start_new_session=True, **kwargs) as child:
        try:
            while True:
                remaining = min(deadline - time.time(), end - time.monotonic())
                require(remaining > 0, 'reworkExpired')
                try:
                    stdout, stderr = child.communicate(payload, timeout=min(remaining, 0.25))
                    break
                except subprocess.TimeoutExpired:
                    payload = None
                    check()
        except BaseException:
            try:
                os.killpg(child.pid, signal.SIGKILL)
            except ProcessLookupError:
                pass
            child.wait()
            raise
        check()
        result = subprocess.CompletedProcess(args, child.returncode, stdout, stderr)
        if checked:
            result.check_returncode()
        return result


def self_test(path, contract, folder):
    """Keep the installed driver and all its children in the same cancellable group."""
    import json
    from pathlib import Path
    require(_current.get(), 'reworkLeaseRequired')
    driver = Path(__file__).resolve().parent
    script = """import json, sys
from pathlib import Path
sys.path.insert(0,sys.argv[1])
from gates import web
from gates.driver import verify_code
source, target = Path(sys.argv[2]), Path(sys.argv[3])
contract = json.load(sys.stdin)
result = web.verify_ui(source, contract, target) if contract['verification_profile']==web.PROFILE else verify_code(source, contract)
print(json.dumps(result, allow_nan=False))
"""
    output = run(['/usr/bin/python3', '-I', '-B', '-c', script, str(driver), str(path), str(folder)],
                 input=json.dumps(contract), capture_output=True, text=True, check=True, timeout=3600)
    return json.loads(output.stdout)
