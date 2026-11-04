"""test_generator.py: a scripted generator for toy_agent.py. Lab only, no model.

Usage (as acp_creator's --generator): python test_generator.py <prompt_file> <answer_file>

Without feedback in the prompt it writes a deliberately wrong definition (bad event keys:
the say event's text field is "text", the toy emits "body"; the hello event's thread is read as "id").
With the "Feedback from the last check" section it writes the right one.
"""
import sys
from pathlib import Path

WRONG = '''[agent]
id = "toy-wrong"
label = "Toy agent, first try (lab)"

[shim]
argv = ["python", "{dir}/../toy_agent.py", "talk", "--events"]
prompt_args = ["--say", "{prompt}"]
resume_args = ["--thread", "{session}"]
permission = "ask"

[[shim.rule]]
when = {kind = "hello"}
emit = "session_id"
id = "session"

[[shim.rule]]
when = {kind = "say"}
emit = "text"
text = "text"

[[shim.rule]]
when = {kind = "work", phase = "begin"}
emit = "tool_start"
id = "ref"
name = "what"
input = "args"

[[shim.rule]]
when = {kind = "work", phase = "end"}
emit = "tool_end"
id = "ref"
output = "result"

[[shim.rule]]
when = {kind = "need"}
emit = "ask"
id = "ref"
question = "text"
answer_yes = "go\\n"
answer_no = "stop\\n"

[[shim.rule]]
when = {kind = "bye"}
emit = "done"

[[shim.fail_rule]]
match = '"kind":\\s*"oops"'

[[shim.option]]
id = "brain"
name = "Brain"
category = "model"
values = ["fast", "smart"]
default = "fast"
args = ["--brain", "{value}"]

[[shim.option]]
id = "depth"
name = "Depth"
category = "thought_level"
values = ["1", "2", "3"]
default = "1"
args = ["--depth", "{value}"]
'''

RIGHT = WRONG.replace('id = "toy-wrong"', 'id = "toy"') \
    .replace('Toy agent, first try (lab)', 'Toy agent (lab)') \
    .replace('id = "session"', 'id = "thread"') \
    .replace('text = "text"', 'text = "body"')


def main():
    if len(sys.argv) != 3:
        print("usage: test_generator.py <prompt_file> <answer_file>")
        return 2
    prompt = Path(sys.argv[1]).read_text(encoding="utf-8")
    answer = Path(sys.argv[2])
    corrected = "## Feedback from the last check" in prompt
    answer.write_text(RIGHT if corrected else WRONG, encoding="utf-8")
    print(f"test_generator: wrote {'corrected' if corrected else 'first'} definition to {answer}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
