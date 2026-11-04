"""tui_agent.py: a fake full-screen terminal agent for the PTY lab. Lab only.

No model, no network. It refuses to run unless stdin and stdout are a terminal: there is no headless
mode at all. It draws ANSI colours, a spinner that redraws with a carriage return, a status bar
redrawn with cursor moves, and the prompt "> ". It answers the probe prompts of check_def.py.
"""
import sys
import time

if not (sys.stdin.isatty() and sys.stdout.isatty()):
    sys.stderr.write("tui_agent: needs a terminal, there is no headless mode\n")
    sys.exit(3)

import msvcrt  # Windows console (ConPTY)


def raw_keys():
    """Raw console input, as full-screen TUIs use: Ctrl-C arrives as a key, not as a signal."""
    import ctypes
    k32 = ctypes.windll.kernel32
    handle = k32.GetStdHandle(-10)  # STD_INPUT_HANDLE
    mode = ctypes.c_uint32()
    if k32.GetConsoleMode(handle, ctypes.byref(mode)):
        k32.SetConsoleMode(handle, mode.value & ~(0x0001 | 0x0002 | 0x0004))  # PROCESSED, LINE, ECHO off


raw_keys()
ESC = "\x1b"


def out(text):
    sys.stdout.write(text)
    sys.stdout.flush()


def status_bar(state):
    """Redraw the status bar on row 40 and restore the cursor (cursor moves, saved and restored)."""
    out(f"{ESC}7{ESC}[40;1H{ESC}[7m status: {state} | model: fake-tui | grid 120x40 {ESC}[0m{ESC}[K{ESC}8")


def read_line():
    """Read one line by key, echoing it ourselves. None on Ctrl-C."""
    buf = []
    while True:
        try:
            ch = msvcrt.getwch()
        except KeyboardInterrupt:
            return None
        if ch in ("\r", "\n"):
            out("\r\n")
            return "".join(buf)
        if ch == "\x03":
            return None
        if ch in ("\x08", "\x7f"):
            if buf:
                buf.pop()
                out("\b \b")
            continue
        if ch in ("\x00", "\xe0"):  # arrow and function keys: two-part codes, ignored
            msvcrt.getwch()
            continue
        buf.append(ch)
        out(ch)


def spin(label, seconds):
    """A spinner that redraws its own line with a carriage return, then clears it."""
    frames = "|/-\\"
    end, i = time.time() + seconds, 0
    while time.time() < end:
        out(f"\r{frames[i % 4]} {label}")
        i += 1
        check_interrupt()
        time.sleep(0.1)
    out(f"\r{ESC}[K")


def check_interrupt():
    """Raise KeyboardInterrupt when Ctrl-C arrives as a key (the console may not turn it into a signal)."""
    while msvcrt.kbhit():
        if msvcrt.getwch() == "\x03":
            raise KeyboardInterrupt


def answer(line, last):
    """Answer one prompt. Returns the word to remember for a later 'what word' question."""
    if "pineapple" in line:
        out(f"{ESC}[33mpineapple{ESC}[0m\r\n")
        return "pineapple"
    if "What word did you just reply with" in line:
        out(f"{ESC}[33m{last}{ESC}[0m\r\n")
        return last
    if "Create hello.txt" in line:
        out(f"{ESC}[1mAllow write hello.txt? [y/n] {ESC}[0m")
        reply = read_line()
        if reply is not None and reply.strip().lower() == "y":
            with open("hello.txt", "w", encoding="utf-8") as f:
                f.write("hi")
            out("Wrote hello.txt\r\n")
        else:
            out("Denied. hello.txt not written.\r\n")
        return last
    if "Count from 1 to 300" in line:
        for i in range(1, 301):
            out(f"{i}\r\n")
            check_interrupt()
            time.sleep(0.05)
        return last
    if "401" in line:
        out(f"{ESC}[31mError: 401 unauthorized{ESC}[0m\r\n")
        return last
    out(f"{ESC}[33mI do not know: {line}{ESC}[0m\r\n")
    return last


def main():
    last = ""
    out(f"{ESC}[1;36mtui_agent{ESC}[0m lab fake, no model. /exit quits.\r\n")
    while True:
        status_bar("idle")
        out("> ")
        line = read_line()
        if line is None:  # Ctrl-C at the prompt: a fresh prompt
            out("^C\r\n")
            continue
        if line.strip() == "/exit":
            out("bye\r\n")
            return 0
        try:
            spin("thinking", 0.5)
            last = answer(line, last)
        except KeyboardInterrupt:  # Ctrl-C while working: stop, back to the prompt
            out(f"\r{ESC}[K^C interrupted\r\n")


if __name__ == "__main__":
    sys.exit(main())
