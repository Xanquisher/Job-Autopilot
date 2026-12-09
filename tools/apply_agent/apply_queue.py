import os, sys

HERE = os.path.dirname(os.path.abspath(__file__))
TARGET = os.path.join(os.path.dirname(HERE), "jobs_v2", "apply_queue.py")

with open(TARGET, "rb") as f:
    code = compile(f.read(), TARGET, "exec")
exec(code, {"__name__": "__main__", "__file__": TARGET})

