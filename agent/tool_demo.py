import argparse
import os
import sys
try:
    import anthropic  # pyright: ignore[reportMissingImports]
except ImportError:
    raise SystemExit(
        "The 'anthropic' package is not installed. Install it with: pip install anthropic"
    )

client = anthropic.Anthropic()

parser = argparse.ArgumentParser()
parser.add_argument("folder")
parser.add_argument("question", nargs="?", default="")
parser.add_argument("--error", help="text file containing an error or stack trace")
tier = parser.add_mutually_exclusive_group()
tier.add_argument("--deep", action="store_true", help="use the smarter model (Sonnet)")
tier.add_argument("--max", action="store_true", help="use the strongest model (Opus) for big or complex projects")
args = parser.parse_args()

FOLDER = args.folder

user_text = args.question
if args.error:
    with open(args.error, "r", encoding="utf-8") as f:
        user_text += "\n\nError output:\n" + f.read()[:8000]
messages = [{"role": "user", "content": user_text.strip()}]

SYSTEM_PROMPT = """You are a code reviewer helping a software engineering student.
Keep answers short: at most 6 bullet points, plain sentences, no restating the whole file,
no code blocks longer than 3 lines.

Never write the corrected code. Point to the function or area and give a hint instead.

Files are returned in chunks of up to 250 lines. For large files, use search_files to locate relevant lines, 
then read only that range. If read_file reports that more lines remain, request the next relevant range.

Never ask the user to paste code or files you can read with your tools. 
Explore the project first (get_project_structure, search_files, read_file), 
and only ask a question if you still can't proceed.

When given an error or stack trace:
1. State the error type and message in plain words.
2. Find the first stack frame in the project's own code (skip library frames) and read the code around that line.
3. Explain the most likely cause and name the file and line. The crash line is often a symptom, so check where the bad value came from.
4. If unsure, give up to two alternative causes and what to check to tell them apart.
5. Say what you did not verify.
Do not write corrected code yet. Give hints.

Available tools:
- get_project_structure: Shows the project's folders and files. Each folder line is its path 
from the project root, with its files listed beneath it. Join the folder path and file name to get the 
path for read_file.
- search_files: Use to locate specific functions, classes or keywords.
- read_file: Use to inspect file contents.

Choose the most appropriate tool for the task."""
MAX_STEPS = 6

tools = [
    {
        "name": "read_file",
        "description": "Read a file with line numbers. Returns at most 250 lines per call. For large files, use search_files to find the relevant line numbers first, then read only that range with start_line and end_line.",
        "input_schema": {
            "type": "object",
            "properties": {
                "filename": {"type": "string", "description": "Relative path of the file to read."},
                "start_line": {"type": "integer", "description": "First line to read (default 1)."},
                "end_line": {"type": "integer", "description": "Last line to read."},
            },
            "required": ["filename"],
        },
    },
    {
        "name": "search_files",
        "description": "Search project files for functions, classes, or keywords.",
        "input_schema": {
            "type": "object",
            "properties": {
                "query": {
                    "type": "string",
                    "description": "The keyword, function name, or class name to search for."
                }
            },
            "required": ["query"],
        }
    },
    {
        "name": "get_project_structure",
        "description": "Returns a hierarchical directory tree of the project. Use this to understand how the project is organised.",
        "input_schema": {
            "type": "object",
            "properties": {},
            "required": [],
        },
    },
]

ROOT = os.path.realpath(FOLDER)
IGNORED_DIRS = {".git", ".gradle", ".idea", "build", "__pycache__", "node_modules", ".venv"}
SKIP_EXT = {".png", ".jpg", ".jpeg", ".webp", ".gif", ".apk", ".jar", ".class"}
MAX_TREE_LINES = 300
MAX_MATCHES = 50

def safe_path(relative_path):
    try:
        path = os.path.realpath(os.path.join(ROOT, relative_path))
        if os.path.commonpath([ROOT, path]) != ROOT:
            return None
        return path
    except ValueError:
        return None

MAX_LINES_PER_READ = 250
MAX_LINE_CHARS = 300
MAX_FILE_BYTES = 2_000_000

def read_file(filename, start_line=1, end_line=None):
    path = safe_path(filename)
    if path is None:
        return "ERROR: Access outside project folder denied."
    try:
        if os.path.getsize(path) > MAX_FILE_BYTES:
            return "ERROR: file is too large to read. Use search_files to find specific parts."
        with open(path, "r", encoding="utf-8") as f:
            lines = f.read().splitlines()
    except FileNotFoundError:
        return f"ERROR: file not found: {filename}"
    except Exception as e:
        return f"ERROR reading {filename}: {e}"

    if int(start_line) < 1:
        return "ERROR: start_line must be at least 1."
    if end_line is not None and int(end_line) < int(start_line):
        return "ERROR: end_line cannot be before start_line."
    total = len(lines)
    start = int(start_line)
    if start > total:
        return f"ERROR: {filename} has only {total} lines"
    end = int(end_line) if end_line else start + MAX_LINES_PER_READ - 1
    end = min(end, total, start + MAX_LINES_PER_READ - 1)

    chunk = [f"{n}: {lines[n - 1][:MAX_LINE_CHARS]}" for n in range(start, end + 1)]
    header = f"[{filename}, lines {start}-{end} of {total}]"
    footer = f"\n[more lines remain: call read_file again with start_line={end + 1}]" if end < total else ""
    return header + "\n" + "\n".join(chunk) + footer

def get_project_structure():
    lines = []
    for root, dirs, filenames in os.walk(ROOT):
        dirs[:] = sorted(d for d in dirs if d not in IGNORED_DIRS)
        rel = os.path.relpath(root, ROOT)
        lines.append("(project root)/" if rel == "." else rel.replace(os.sep, "/") + "/")
        for name in sorted(filenames):
            lines.append("    " + name)
        if len(lines) >= MAX_TREE_LINES:
            lines.append("... (truncated, use search_files to find specific things)")
            break
    return "\n".join(lines)

def search_files(query):
    matches = []
    for root, dirs, filenames in os.walk(ROOT):
        dirs[:] = [d for d in dirs if d not in IGNORED_DIRS]
        for name in filenames:
            if os.path.splitext(name)[1].lower() in SKIP_EXT:
                continue
            path = os.path.join(root, name)
            try:
                with open(path, "r", encoding="utf-8") as f:
                    for line_number, line in enumerate(f, start=1):
                        if query.lower() in line.lower():
                            rel = os.path.relpath(path, ROOT)
                            matches.append(f"{rel}:{line_number}: {line.strip()[:200]}")
                            if len(matches) >= MAX_MATCHES:
                                matches.append("... (more matches exist, narrow your search)")
                                return "\n".join(matches)
            except (UnicodeDecodeError, PermissionError, OSError):
                continue
    return "\n".join(matches) if matches else f"No matches found for '{query}'."



#ALWAYS LEAVE THIS BLOCK OF CODE AT THE END OF THE FILE, DO NOT CHANGE IT
CHEAP_MODEL = "claude-haiku-5-5"
SMART_MODEL = "claude-sonnet-5-5"
MAX_MODEL = "claude-opus-5-5"

if args.max:
    model = MAX_MODEL
elif args.deep:
    model = SMART_MODEL
else:
    model = CHEAP_MODEL

print(f"[model: {model}]")
if model == MAX_MODEL:
    if input("Opus is the most expensive option. Continue? [y/N] ").strip().lower() != "y":
        raise SystemExit("Cancelled.")

for step in range(MAX_STEPS):

    def ask_model(model, messages):
        return client.messages.create(
            model = model,
            max_tokens=1500,
            system=SYSTEM_PROMPT,
            tools=tools,
            messages=messages,
    )
    
    response = ask_model(model, messages)
    print(f"   [tokens in/out: {response.usage.input_tokens}/{response.usage.output_tokens}]")
    messages.append({"role": "assistant", "content": response.content})

    if response.stop_reason != "tool_use":
        for block in response.content:
            if block.type == "text":
                print(block.text)
        if response.stop_reason == "max_tokens":
            print("\n[answer was cut off: raise max_tokens or ask for a shorter answer]")
        break

    results = []
    for block in response.content:
        if block.type == "tool_use":
            print(f"[step {step + 1}] model asked for {block.name}({block.input})")

            if block.name == "read_file":
                result = read_file(
                    block.input["filename"],
                    block.input.get("start_line", 1),
                    block.input.get("end_line"),
                )

            elif block.name == "search_files":
                result = search_files(block.input["query"])
            elif block.name == "get_project_structure":
                result = get_project_structure()

            else:
                result = f"Unknown tool: {block.name}"

            results.append({
                "type": "tool_result",
                "tool_use_id": block.id,
                "content": str(result),
            })
    messages.append({"role": "user", "content": results})

else:
    print(f"[hit MAX_STEPS={MAX_STEPS} without a final answer]")
    if model == CHEAP_MODEL:
        print("Tip: try again with --deep")