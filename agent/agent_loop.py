import sys
import os
import json
import anthropic
from run_tests import run_tests

client = anthropic.Anthropic()
MAX_STEPS = 8

tools = [
    {
        "name": "read_file",
        "description": "Read the contents of a file in the lab folder.",
        "input_schema": {
            "type": "object",
            "properties": {
                "filename": {"type": "string", "description": "Name of the file to read, e.g. Fruit.java"}
            },
            "required": ["filename"]
        }
    },
    {
        "name": "run_tests",
        "description": "Compile and run the Java test class. Returns compiler/runtime output.",
        "input_schema": {
            "type": "object",
            "properties": {
                "test_class": {"type": "string", "description": "Name of the test class, e.g. FruitTest"}
            },
            "required": ["test_class"]
        }
    }
]

def execute_tool(name, tool_input, folder):
    if name == "read_file":
        path = os.path.join(folder, tool_input["filename"])
        try:
            with open(path, "r") as f:
                return f.read()
        except FileNotFoundError:
            return f"ERROR: file not found: {tool_input['filename']}"
    elif name == "run_tests":
        return run_tests(folder, tool_input["test_class"])
    return f"ERROR: unknown tool {name}"


def run_agent(folder: str, goal: str):
    system_prompt = """You are a tutor helping a software engineering student debug their Java lab.
You have tools to read files and run tests in their lab folder.

Rules:
- Investigate using your tools before concluding anything.
- NEVER write or output corrected code, and never give the exact fixed line.
- Give hints that point to the concept or location of the bug, not the solution.
- When you're confident you've identified the issue (or confirmed there isn't one), say so clearly and STOP calling tools.
"""

    messages = [{"role": "user", "content": goal}]

    for step in range(MAX_STEPS):
        response = client.messages.create(
            model="claude-sonnet-5",
            max_tokens=1000,
            system=system_prompt,
            tools=tools,
            messages=messages,
        )

        messages.append({"role": "assistant", "content": response.content})

        if response.stop_reason != "tool_use":
            # Model is done, print its final text and exit
            for block in response.content:
                if block.type == "text":
                    print(block.text)
            return

        # Handle tool call(s)
        tool_results = []
        for block in response.content:
            if block.type == "tool_use":
                print(f"[step {step+1}] calling {block.name}({block.input})")
                result = execute_tool(block.name, block.input, folder)
                tool_results.append({
                    "type": "tool_result",
                    "tool_use_id": block.id,
                    "content": result
                })

        messages.append({"role": "user", "content": tool_results})

    print("Reached max steps without a final answer.")


if __name__ == "__main__":
    folder = sys.argv[1] if len(sys.argv) > 1 else "."
    goal = "Investigate Fruit.java and FruitTest.java. Run the tests, read the source if needed, and tell me if there's a bug. If there is one, give a hint only, never the fix."
    run_agent(folder, goal)