"""Ephemeral Verified checkout. Only repository contents and tool input enter Docker."""
from contextlib import contextmanager
import re
import shlex
import subprocess
import time
from uuid import uuid4

from .host import Unknown


@contextmanager
def repository(task, docker):
    image, revision = task["image"], task["base_commit"]
    if not re.fullmatch(r"swebench/sweb[.]eval[.]x86_64[.][a-z0-9_.-]+:latest", image):
        raise Unknown("expected official Verified image")
    if not re.fullmatch("[a-f0-9]{40}", revision):
        raise Unknown("invalid base commit")
    name = "pgm-" + uuid4().hex

    def invoke(*args, data=b"", timeout=120):
        try:
            return subprocess.run([*docker, *args], input=data, capture_output=True,
                                  timeout=timeout, check=True).stdout
        except subprocess.CalledProcessError as exc:
            raise Unknown(f"Docker {args[0]} failed: {exc.stderr[-400:].decode(errors='replace')}") from exc
        except subprocess.TimeoutExpired as exc:
            raise Unknown(f"Docker {args[0]} timeout") from exc

    archive = invoke("run", "--rm", "--network=none", "--entrypoint", "git", "-w", "/testbed",
                     image, "archive", revision)
    if archive[0:6] != b"pax_gl" or revision.encode() not in archive[:1024]:
        raise Unknown("archive revision mismatch")
    try:
        invoke("run", "--detach", "--rm", "--name", name, "--network=none", "--pids-limit=256",
               "--memory=3g", "--cpus=2", "--security-opt=no-new-privileges", "--tmpfs",
               "/testbed:exec,size=768m", "--entrypoint", "sleep", image, "900")
        invoke("exec", "-i", "-w", "/testbed", name, "bash", "-ec",
               "tar -xf - && git init -q && git add -f . && "
               "git -c user.name=PGM -c user.email=pgm@localhost commit -qm baseline", data=archive)
        deadline = time.monotonic() + 480

        def shell(command, *, patch=False):
            if not patch and time.monotonic() > deadline:
                raise Unknown("task time limit")
            env = 'export PATH=/opt/miniconda3/envs/testbed/bin:$PATH PYTHONPATH=/testbed/src:/testbed; '
            if patch:
                return invoke("exec", "-w", "/testbed", name, "bash", "-ec", command).decode()
            # Bound output inside the container, even when a tool prints an entire repository.
            script = env + 'timeout 35 bash -c "$1" 2>&1 | head -c 48000; echo; echo "exit=${PIPESTATUS[0]}"'
            return invoke("exec", "-w", "/testbed", name, "bash", "-c", script, "_", command,
                          timeout=48).decode(errors="replace")
        yield shell
    finally:
        invoke("rm", "-f", name, timeout=40)


TOOLS = {
    "search": "git grep literal. args: query, optional path",
    "read": "read numbered lines. args: path, optional start (1-based)",
    "edit": "replace one exact unique occurrence. args: path, old, new",
    "shell": "bash in repo for listing, exploration, editing, tests or git diff. args: cmd",
}


def tools_for(graph):
    tools = TOOLS.copy()
    if not graph.plugins["tool-fs"]["read"]:
        del tools["read"]
    return tools


def execute(graph, shell, name, args):
    if name not in tools_for(graph):
        raise Unknown("unregistered tool")
    config = graph.plugins
    try:
        path = shlex.quote(args.get("path", "."))
        if name == "shell":
            command = args["cmd"]
        elif name == "search":
            command = f"git grep -nIF -e {shlex.quote(args['query'])} -- {path} | head -n {config['search']['limit']}"
        elif name == "read":
            start = max(1, int(args.get("start", 1)))
            count = config["tool-fs"]["readLimit"]
            command = f"nl -ba -- {path} | sed -n '{start},{start + count - 1}p'"
        else:
            script = ("import sys; p,a,b=sys.argv[1:]; s=open(p).read(); "
                      "assert a and s.count(a)==1, 'expected unique match'; open(p,'w').write(s.replace(a,b))")
            command = f"python -c {shlex.quote(script)} {path} {shlex.quote(args['old'])} {shlex.quote(args['new'])}"
        if not isinstance(command, str) or "\0" in command:
            return "Invalid command"
    except (KeyError, ValueError, TypeError, AttributeError):
        return "Invalid arguments. Check the tool schema."
    result = shell(command)
    limit = config["context"]["chars"]
    if len(result) > limit:
        return result[:limit] + "\n[truncated]"
    return result
