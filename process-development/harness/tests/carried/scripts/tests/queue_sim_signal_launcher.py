"""Instrument the actual wrapper's interpreter at a real allocation boundary, without changing queue-sim."""
import os
import runpy
import sys
import tempfile

target = sys.argv[-1]
boundary = os.environ["QUEUE_SIM_BOUNDARY"]
signum = int(os.environ["QUEUE_SIM_SIGNAL"])
real_mkdtemp = tempfile.mkdtemp
sent = False


def send_signal(path):
    global sent
    assert os.path.isdir(path), "the signal must follow a real directory allocation"
    sent = True
    with open(os.environ["QUEUE_SIM_MARK"], "w") as mark:
        mark.write(path)
    os.kill(os.getpid(), signum)


def allocate(*args, **kwargs):
    path = real_mkdtemp(*args, **kwargs)
    if kwargs.get("prefix") == "queue-sim-" and boundary == "before-return":
        send_signal(path)
    return path


def after_assignment(frame, event, arg):
    if (not sent and event == "line" and frame.f_code.co_filename == target
            and frame.f_code.co_name == "simulate" and frame.f_locals.get("scratch") is not None):
        send_signal(frame.f_locals["scratch"])
    return after_assignment


tempfile.mkdtemp = allocate
if boundary == "after-return":
    sys.settrace(after_assignment)
sys.argv = [target]
runpy.run_path(target, run_name="__main__")
