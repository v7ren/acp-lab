"""probe_options.py: find the settings a chat client can switch (model, effort) from a CLI's help text. Lab only.

scan_options(tokens, helps, run_guarded) -> list of shim option dicts (id, name, category, values, default, skip, args).
The model list comes from the CLI's own list command when it has one (`--list-models`, `models`, `model list`);
no model call is made. The first value is always "default", which adds no arguments, so a change is opt-in.
"""
import re

HEADERS = {"MODEL", "MODELS", "NAME", "ID", "NAMES", "AVAILABLE MODELS"}
LISTS = (["--list-models"], ["models"], ["model", "list"], ["models", "list"])


def model_flag(text):
    if re.search(r"^\s*(?:-\w,\s*)?--model\b", text, re.M):
        return "--model"
    if re.search(r"^\s*-m,?\s+(?:--model\b)?", text, re.M) and re.search(r"-m[, ].*model", text, re.I):
        return "-m"
    return None


def parse_models(out):
    values = []
    for ln in out.splitlines():
        ln = ln.strip().lstrip("-*• ").strip()
        if not ln or len(ln) > 70 or ln.upper() in HEADERS or set(ln) <= set("-=_ "):
            continue
        tok = ln.split()[0] if len(ln.split()) <= 3 else None
        if tok and re.match(r"^[\w./:@+-]+$", tok):
            values.append(tok)
    return list(dict.fromkeys(values))[:80]


def scan_options(tokens, helps, run_guarded):
    text = "\n".join(helps)
    opts = []
    mflag = model_flag(text)
    if mflag:
        values = []
        for lst in LISTS:
            if not re.search(r"(^|\s)" + re.escape(lst[0]) + r"(\s|$)", text):
                continue
            out, reason = run_guarded(tokens + lst)
            if reason:
                continue
            values = parse_models(out)
            if len(values) >= 2:
                break
        if len(values) >= 2:
            opts.append({"id": "model", "name": "Model", "category": "model", "values": ["default"] + values,
                         "default": "default", "skip": "default", "args": [mflag, "{value}"]})
    m = re.search(r"(--reasoning-effort|--effort|--thinking-effort)\b[^\n]*", text)
    if m:
        vals = re.findall(r"\b(minimal|low|medium|high|xhigh|max)\b", m.group(0) + " " + text[m.end():m.end() + 160])
        vals = list(dict.fromkeys(vals))
        if len(vals) >= 2:
            opts.append({"id": "effort", "name": "Effort", "category": "thought_level", "values": ["default"] + vals,
                         "default": "default", "skip": "default", "args": [m.group(1), "{value}"]})
    return opts
