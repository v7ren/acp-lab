"""gen_def.py: write the prompt that asks an agent for one shim definition. Lab only.

Usage:
  python gen_def.py --cli "<command>" --name x [--help-arg "talk --help"]... [--feedback report.json]
                    [--generator "<cmd with {prompt_file}>"]

Writes gen/x.prompt.md (the guide, the CLI help, an example, the rules). Runs an agent only when
--generator is given, and then only that command. The answer is expected at gen/x.toml.
"""
import shutil
import argparse
import json
import os
import subprocess
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
GEN = os.path.join(HERE, "gen")
NO_WINDOW = subprocess.CREATE_NO_WINDOW if sys.platform == "win32" else 0
HELP_TIMEOUT = 20  # seconds per help command
MAX_HELP = 40000    # characters of help kept per command


def read(name):
    with open(os.path.join(HERE, name), encoding="utf-8") as f:
        return f.read()


def resolve_cli(cli):
    """Bare names may be .cmd shims on Windows; give the full path so no shell is needed."""
    first, *rest = cli.split()
    found = shutil.which(first) or ""
    if found.lower().endswith((".cmd", ".bat")) and " " not in found:
        first = found.replace("\\", "/")
    return " ".join([first] + rest)


def run_help(cli, help_arg):
    """Run `<cli> <help_arg>` with no window and a timeout. Return its text, or why it failed."""
    argv = resolve_cli(cli).split() + help_arg.split()
    try:
        p = subprocess.run(argv, capture_output=True, text=True, encoding="utf-8", errors="replace",
                           stdin=subprocess.DEVNULL, timeout=HELP_TIMEOUT, creationflags=NO_WINDOW)
        text = (p.stdout or "") + (p.stderr or "")
        if not text.strip():
            text = f"(no output, exit code {p.returncode})"
    except subprocess.TimeoutExpired:
        text = f"(help timed out after {HELP_TIMEOUT}s)"
    except OSError as e:
        text = f"(could not run: {e})"
    return text[:MAX_HELP]


def feedback_section(path):
    with open(path, encoding="utf-8") as f:
        report = json.load(f)
    lines = ["## Feedback from the last check", "",
             "The previous definition was checked. Fix these, and keep the parts that passed.", ""]
    for row in report.get("probes", []):
        if row.get("status") != "FAIL":
            continue
        lines.append(f"- FAIL {row.get('name')}: {row.get('detail', '')}")
        tail = (row.get("output_tail") or "").strip()
        if tail:
            lines += ["  Output tail:", "  ```", "  " + tail[-800:].replace("\n", "\n  "), "  ```"]
    if len(lines) == 4:
        lines.append("- (no FAIL rows in the report)")
    return "\n".join(lines) + "\n"


def build_prompt(cli, name, help_args, feedback):
    gen_toml = os.path.join(GEN, f"{name}.toml")
    parts = [
        f"# Task: write one shim definition for the CLI `{cli}`",
        "",
        "You write a TOML definition for `acp_shim.py`. Output only one file, "
        f"`{gen_toml}`. Nothing else. No prose in the file.",
        "",
        "## Rules",
        "",
        f"- `shim.argv` must start with the CLI command exactly as given: `{cli}`. "
        "Use `{dir}` for the folder of the definition when the program lives next to it.",
        "- Claim only what the help text below says the CLI supports. Every claim becomes a probe.",
        "- Use `permission = \"none\"` if you are not sure the CLI asks for permission.",
        "- Do not run the CLI with a real model, a real key, or a real account. Do not write keys.",
        "- Use only keys listed in the guide.",
        "",
        "## Definition guide",
        "",
        read("DEFINITION-GUIDE.md"),
        "## CLI help",
        "",
    ]
    for arg in help_args:
        parts += [f"### `{cli} {arg}`", "", "````", run_help(cli, arg), "````", ""]
    parts += [
        "## Example definition (fake.toml)",
        "",
        "````toml",
        read("fake.toml").rstrip(),
        "````",
        "",
    ]
    if feedback:
        parts += [feedback_section(feedback), ""]
    parts += [f"Write the file now: `{gen_toml}`."]
    return "\n".join(parts) + "\n"


def main():
    ap = argparse.ArgumentParser(description="write the prompt for a shim definition (lab only)")
    ap.add_argument("--cli", required=True, help="the CLI command, for example 'python toy_agent.py'")
    ap.add_argument("--name", required=True, help="short name, used in file names")
    ap.add_argument("--help-arg", action="append", dest="help_args", default=None,
                    help="help command arguments, repeatable; default --help")
    ap.add_argument("--feedback", help="report.json from check_def.py to append")
    ap.add_argument("--generator", help="optional command run once; {prompt_file} is replaced")
    args = ap.parse_args()
    if not args.name.replace("-", "").replace("_", "").isalnum():
        sys.exit("--name must be letters, digits, - or _")

    help_args = args.help_args or ["--help"]
    os.makedirs(GEN, exist_ok=True)
    prompt_path = os.path.join(GEN, f"{args.name}.prompt.md")
    with open(prompt_path, "w", encoding="utf-8") as f:
        f.write(build_prompt(args.cli, args.name, help_args, args.feedback))
    print(f"wrote {prompt_path}")
    print(f"expected answer: {os.path.join(GEN, args.name + '.toml')}")

    if args.generator:
        cmd = args.generator.replace("{prompt_file}", prompt_path)
        print(f"running generator: {cmd}")
        rc = subprocess.run(cmd, shell=True, cwd=HERE, creationflags=NO_WINDOW).returncode
        print(f"generator exit code {rc}")
        return rc
    return 0


if __name__ == "__main__":
    sys.exit(main())
