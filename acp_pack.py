"""acp_pack.py: bundle the adapter into one file and write the Potato Workspace agent definition. Lab only.

    python acp_pack.py            builds dist/acp_adapter.pyz (core, drivers, shim, Windows pipe launcher) and prints its SHA-256
    definition(name, spec)        returns the text of an agent definition (`[agent]` + `[acp]`) for that adapter

The .pyz is one file, so Potato Workspace can pin its SHA-256 (`[[acp.pins]]`). Modes (first argument):
    native [--init-file f] [--name n] [--title t] -- <native agent command>   core + ACP client driver (L0)
    shim <definition.toml>                                                     definition shim (L2/L3)
    driver-client -- <native agent command>                                    the driver itself (started by the core)
    winpipe <module> <function>                                                run a Python console script on Windows pipes
"""
import hashlib
import json
import re
import shutil
import sys
import tempfile
import zipapp
from pathlib import Path

HERE = Path(__file__).resolve().parent
DIST = HERE / "dist"
GEN = HERE / "gen"

MAIN = '''import os, runpy, sys

def _pyz():
    return os.path.abspath(sys.argv[0])

def main():
    mode = sys.argv[1] if len(sys.argv) > 1 else ""
    rest = sys.argv[2:]
    if mode == "native":
        os.environ["ACP_ADAPTER_PYZ"] = _pyz()
        sys.argv = ["launch_native_pair.py"] + rest
        runpy.run_module("launch_native_pair", run_name="__main__")
    elif mode == "driver-client":
        sys.argv = ["acp_client_driver.py"] + rest
        runpy.run_module("acp_client_driver", run_name="__main__")
    elif mode == "shim":
        sys.argv = ["acp_shim.py"] + rest
        runpy.run_module("acp_shim", run_name="__main__")
    elif mode == "winpipe":
        sys.argv = ["acp_winpipe.py"] + rest
        runpy.run_module("acp_winpipe", run_name="__main__")
    else:
        sys.stderr.write("usage: acp_adapter.pyz native|shim|driver-client|winpipe ...\\n")
        sys.exit(2)

main()
'''


def build():
    DIST.mkdir(exist_ok=True)
    with tempfile.TemporaryDirectory() as t:
        root = Path(t)
        for f in ("core/acp_core.py", "core/driver_kit.py", "drivers/acp_client_driver.py", "launch_native_pair.py",
                  "acp_shim.py", "acp_winpipe.py"):
            shutil.copy(HERE / f, root / Path(f).name)
        (root / "__main__.py").write_text(MAIN, encoding="utf-8")
        import os
        for f in root.iterdir():                       # fixed timestamps: the same sources always give the same SHA-256
            os.utime(f, (315619200, 315619200))
        out = DIST / "acp_adapter.pyz"
        zipapp.create_archive(root, out, interpreter=None, compressed=True)
    return out


def sha256(path):
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


def agent_id(name):
    s = re.sub(r"[^a-z0-9_]", "_", name.lower())
    if not re.match(r"[a-z]", s):
        s = "a" + s
    return (s + "_acp")[:32] if len(s) < 2 else s[:32]


def portable(arg, i):
    """An absolute program path becomes the bare name when PATH finds the same file, so the file moves between machines."""
    import shutil
    try:
        if re.match(r"^[A-Za-z]:[/\\]", arg) and Path(arg).suffix.lower() in (".exe", ".cmd", ".bat", ".com"):
            found = shutil.which(Path(arg).stem)
            if found and Path(found).resolve() == Path(arg).resolve():
                return Path(arg).stem
    except OSError:
        pass
    return arg


def export(name, spec):
    """Write dist/<name>/ (companion files) and dist/<name>.agent.toml; returns the folder."""
    folder = DIST / name
    folder.mkdir(parents=True, exist_ok=True)
    text = definition(name, spec)
    (DIST / f"{name}.agent.toml").write_text(text, encoding="utf-8")
    init = GEN / f"{name}.init.json"
    if init.is_file():
        shutil.copy(init, folder / "init.json")
    if spec.get("level") in ("L2", "L3"):
        t = Path(spec["command"][-1])
        if t.is_file():
            body = t.read_text(encoding="utf-8")
            def swap(m):
                return m.group(1) + portable(m.group(2), 0).replace("\\", "/") + m.group(3)
            body = re.sub(r'(argv = \[")([^"]+)(")', swap, body, count=1)
            (folder / t.name).write_text(body, encoding="utf-8")
    return folder


def definition(name, spec):
    """The text of a Potato Workspace agent definition that runs this adapter as a chat over ACP."""
    level = spec["level"]
    if level == "L5":
        aid = agent_id(name)
        exe = Path(spec.get("agent_exe") or name).stem
        return "\n".join([
            f"# Made by acp_pack.py for '{name}': no chat adapter is possible (level L5), so this is a terminal-only agent.",
            "schema_version = 1", "", "[agent]", f'id = "{aid}"', f'label = "{name}"', f'icon = "{aid[:2].upper()}"',
            "experimental = true", "", "[binary]", f'names = ["{exe}"]', "", "[tui]", "argv = []", ""])
    pyz = build()
    digest = sha256(pyz)
    cmd = spec["command"]
    # recover what comes after the launcher: for L0 the native command after "--", for L2/L3 the definition path
    if level == "L0":
        i = cmd.index("--")
        mode_args = ["native", "--name", name, "--"] + cmd[i + 1:]
        init = Path(cmd[cmd.index("--init-file") + 1]) if "--init-file" in cmd else None
        if init and init.is_file():
            mode_args = ["native", "--init-file", "{adapters}/" + name + "/init.json", "--name", name, "--"] + cmd[i + 1:]
    else:
        mode_args = ["shim", "{adapters}/" + name + "/" + Path(cmd[-1]).name]
    aid = agent_id(name)
    init_p = GEN / f"{name}.init.json"
    ai = {}
    if init_p.is_file():
        try:
            ai = (json.loads(init_p.read_text(encoding="utf-8")).get("agentInfo") or {})
        except ValueError:
            ai = {}
    label = (spec.get("label") or ai.get("title") or ai.get("name") or name).replace('"', "'")
    fixed = []
    for a in mode_args:                      # the Windows pipe launcher lives inside the .pyz too
        if a.replace("\\", "/").endswith("/acp_winpipe.py"):
            fixed += ["{adapters}/acp-any/acp_adapter.pyz", "winpipe"]
        else:
            fixed.append(a)
    mode_args = [portable(a, i) for i, a in enumerate(fixed)]
    args = ["{adapters}/acp-any/acp_adapter.pyz"] + [a.replace("\\", "/") for a in mode_args]
    lines = [
        f"# Made by acp_pack.py for '{name}' (ACP level {level}). Copy to <app data>/agents/{aid}.toml and approve it.",
        "# Copy dist/acp_adapter.pyz to {adapters}/acp-any/ (and the files listed under 'Companion files' next to it).",
        "schema_version = 1", "",
        "[agent]", f'id = "{aid}"', f'label = "{label}"', f'icon = "{aid[:2].upper()}"',
        f'description = "{name} as a chat over ACP, through acp-any ({level})."',
        "allow_interpreter = true", "experimental = true", "",
        "[binary]", f'names = ["{Path(spec.get("agent_exe") or name).stem}"]', "",
        "[tui]", "argv = []", "",
        "[acp]", 'command = "python"', "args = " + json.dumps(args), "env_allow = []",
        'pin_policy = "enforce"', "",
        "[acp.env]", 'PYTHONUTF8 = "1"', "",
        "[acp.mcp_config]", 'mode = "agent_default"', "",
        "[[acp.pins]]", 'package = "acp-any"', 'version = "0.1.0"',
        'entry = "{adapters}/acp-any/acp_adapter.pyz"', f'sha256 = "{digest}"', "",
    ]
    return "\n".join(lines)


if __name__ == "__main__":
    p = build()
    print(p, p.stat().st_size, "bytes", sha256(p))
