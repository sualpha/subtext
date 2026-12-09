import json
import sys

from backend.tests import backend_file


BOOTSTRAP = backend_file("engine_bootstrap.py").read_text(encoding="utf-8")


def engine_command(database):
    return (sys.executable, "-I", "-X", "utf8", "-c", BOOTSTRAP, str(database))


def engine_input(script, request):
    source = script.encode("utf-8")
    payload = json.dumps(request, ensure_ascii=False).encode("utf-8")
    return f"{len(source)}\n".encode("ascii") + source + payload + b"\n"
