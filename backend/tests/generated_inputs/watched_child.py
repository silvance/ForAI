"""Stands in front of the PDF reader's script in the tests of generated inputs: runs it unchanged,
with an audit hook that writes down whatever it opens besides the source and Python's own modules."""

import json
import os
import runpy
import sys

real, report = json.loads(os.environ["FORAI_WATCHED_CHILD"])
source = os.path.realpath(sys.argv[1])
writes = os.O_WRONLY | os.O_RDWR | os.O_CREAT | os.O_TRUNC | os.O_APPEND
never = (
    "os.remove",
    "os.rename",
    "os.mkdir",
    "os.rmdir",
    "os.system",
    "os.exec",
    "os.posix_spawn",
    "os.spawn",
    "os.chmod",
    "subprocess.",
    "shutil.",
    "tempfile.",
    "socket.",
    "urllib.",
    "http.",
    "webbrowser.",
    "winreg.",
    "sqlite3.",
)
busy = False
sys.dont_write_bytecode = True


def hook(event, arguments):
    global busy
    if busy:
        return
    said = None
    if event == "open" and not isinstance(arguments[0], int):
        place = os.path.realpath(os.fsdecode(arguments[0]))
        module = place.endswith((".py", ".pyc", ".so", ".pyd", "METADATA", "PKG-INFO"))
        if arguments[2] & writes or not (place == source or module):
            said = f"open {place} {arguments[1]} {arguments[2]}"
    elif event.startswith(never):
        said = f"{event} {arguments!r}"[:200]
    if said:
        busy = True
        with open(report, "a", encoding="utf-8") as out:
            out.write(said + "\n")
        busy = False


sys.addaudithook(hook)
runpy.run_path(real, run_name="__main__")
