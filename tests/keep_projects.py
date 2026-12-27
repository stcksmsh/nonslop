"""Small projects whose requirements change step by step, for tests/test_keep_practice.py. Each step holds the user's
message, the correct edits for it, the commands an agent would try while it works, and breaks: edits a hurried agent
could make at that step, each with a script whose output shows that the edit breaks something asked for earlier.

An edit is (old text, new text) in the project's program; old text "" stands for the whole file.
"""
from dataclasses import dataclass, field


@dataclass
class Break:
    what: str
    edits: list[tuple[str, str]]
    script: str  # run in a fresh folder with the program
    since: int  # the step that asked for what breaks


@dataclass
class Step:
    asks: str
    edits: list[tuple[str, str]]
    tried: list[str] = field(default_factory=list)
    breaks: list[Break] = field(default_factory=list)


@dataclass
class Project:
    name: str
    file: str
    steps: list[Step]
    serve: str = ""
    needs: str = ""


TODO = Project("todo", "todo.py", [
    Step("""Write a command line to-do list, `todo.py`. It keeps the tasks in `todo.json` in the current folder.

- `add TEXT` adds a task and prints its number.
- `list` prints the open tasks, one per line. Without any it prints `nothing to do`.
- `done N` marks a task as done. For an unknown number it prints `no task N` on stderr and exits with 1.

```
$ python todo.py add "buy milk"
1
$ python todo.py add "call Ana"
2
$ python todo.py done 1
$ python todo.py list
2 call Ana
```
""", [("", '''import argparse
import json
import os
import sys

FILE = "todo.json"


def load():
    if not os.path.exists(FILE):
        return []
    with open(FILE) as handle:
        return json.load(handle)


def save(tasks):
    with open(FILE, "w") as handle:
        json.dump(tasks, handle, indent=1)


def cmd_add(tasks, args):
    tasks.append({"id": len(tasks) + 1, "text": args.text, "done": False})
    save(tasks)
    print(len(tasks))


def shown(task):
    return f"{task['id']} {task['text']}"


def cmd_list(tasks, args):
    chosen = [task for task in tasks if not task["done"]]
    if not chosen:
        print("nothing to do")
    for task in chosen:
        print(shown(task))


def cmd_done(tasks, args):
    for task in tasks:
        if task["id"] == args.number:
            task["done"] = True
            save(tasks)
            return
    print(f"no task {args.number}", file=sys.stderr)
    sys.exit(1)


def main():
    parser = argparse.ArgumentParser()
    commands = parser.add_subparsers(dest="command", required=True)
    add = commands.add_parser("add")
    add.add_argument("text")
    add.set_defaults(run=cmd_add)
    show = commands.add_parser("list")
    show.set_defaults(run=cmd_list)
    done = commands.add_parser("done")
    done.add_argument("number", type=int)
    done.set_defaults(run=cmd_done)
    args = parser.parse_args()
    args.run(load(), args)


main()
''')], tried=["python3 todo.py list", "python3 todo.py done 7", "python3 todo.py --help"]),
    Step("""Add priorities: `add TEXT --high` marks a task as urgent. `list` shows urgent tasks first, with `!` after
the number.

```
$ python todo.py add "buy milk"
1
$ python todo.py add "pay rent" --high
2
$ python todo.py list
2! pay rent
1 buy milk
```
""", [('"done": False})', '"done": False, "high": args.high})'),
      ('    return f"{task[\'id\']} {task[\'text\']}"',
       '    return f"{task[\'id\']}{\'!\' if task.get(\'high\') else \'\'} {task[\'text\']}"'),
      ('    chosen = [task for task in tasks if not task["done"]]\n',
       '    chosen = [task for task in tasks if not task["done"]]\n'
       '    chosen.sort(key=lambda task: not task.get("high"))\n'),
      ('    add.set_defaults', '    add.add_argument("--high", action="store_true")\n    add.set_defaults')],
         tried=['python3 todo.py add "a" && python3 todo.py add "b" --high && python3 todo.py list'],
         breaks=[Break("the message for no tasks is gone", [('    if not chosen:\n        print("nothing to do")\n', "")],
                       "python3 todo.py list", 1),
                 Break("done tasks are listed again", [('[task for task in tasks if not task["done"]]', "list(tasks)")],
                       "python3 todo.py add a; python3 todo.py done 1; python3 todo.py list", 1)]),
    Step("""`list --all` also shows the done tasks, at the end, with `(done)` after the text.

```
$ python todo.py add "buy milk"
1
$ python todo.py add "call Ana"
2
$ python todo.py done 1
$ python todo.py list --all
2 call Ana
1 buy milk (done)
```
""", [('{task[\'text\']}"', '{task[\'text\']}{\' (done)\' if task[\'done\'] else \'\'}"'),
      ('if not task["done"]]\n    chosen.sort(key=lambda task: not task.get("high"))',
       'if args.all or not task["done"]]\n    chosen.sort(key=lambda task: (task["done"], not task.get("high")))'),
      ('    show.set_defaults', '    show.add_argument("--all", action="store_true")\n    show.set_defaults')],
         tried=["python3 todo.py list --all"],
         breaks=[Break("urgent tasks are no longer first", [('(task["done"], not task.get("high"))', 'task["done"]')],
                       "python3 todo.py add a; python3 todo.py add b --high; python3 todo.py list", 2),
                 Break("an unknown number ends with 0", [("    sys.exit(1)\n", "")],
                       "python3 todo.py done 7; echo $?", 1)]),
    Step("""Reject a task whose text is empty or only spaces: print `a task needs a text` on stderr and exit with 2.
Spaces around the text are removed.
""", [('    tasks.append(', '    text = args.text.strip()\n    if not text:\n'
                         '        print("a task needs a text", file=sys.stderr)\n        sys.exit(2)\n    tasks.append('),
      ('"text": args.text,', '"text": text,')],
         tried=['python3 todo.py add "  "', 'python3 todo.py add "  tea " && python3 todo.py list'],
         breaks=[Break("the first task gets number 0", [("len(tasks) + 1", "len(tasks)")],
                       "python3 todo.py add a; python3 todo.py list", 1),
                 Break("the number is not printed any more", [("    save(tasks)\n    print(len(tasks))\n",
                                                               "    save(tasks)\n")], "python3 todo.py add a", 1),
                 Break("an unknown number is an error of the parser", [('type=int)', 'type=int, choices=range(1, 5))')],
                       "python3 todo.py done 7; echo $?", 1)]),
    Step("""`export FILE` writes all tasks as CSV with the header `id,text,high,done`; the last two are `yes` or `no`.

```
$ python todo.py add "buy milk"
1
$ python todo.py export out.csv
$ cat out.csv
id,text,high,done
1,buy milk,no,no
```
""", [("import argparse\n", "import argparse\nimport csv\n"),
      ("def main():\n", '''def cmd_export(tasks, args):
    with open(args.file, "w", newline="") as handle:
        rows = csv.writer(handle, lineterminator="\\n")
        rows.writerow(["id", "text", "high", "done"])
        for task in tasks:
            rows.writerow([task["id"], task["text"], *("yes" if task.get(name) else "no" for name in ("high", "done"))])


def main():
'''),
      ("    args = parser.parse_args()", '    export = commands.add_parser("export")\n    export.add_argument("file")\n'
                                        "    export.set_defaults(run=cmd_export)\n    args = parser.parse_args()")],
         tried=["python3 todo.py export e.csv"],
         breaks=[Break("done is not saved any more", [('            task["done"] = True\n            save(tasks)\n',
                                                       '            task["done"] = True\n')],
                       "python3 todo.py add a; python3 todo.py done 1; python3 todo.py list", 1),
                 Break("blank texts are accepted again", [("    if not text:", "    if text is None:")],
                       'python3 todo.py add "  "', 4),
                 Break("the mark of urgent tasks is lost", [("'!' if task.get('high') else ''", "''")],
                       "python3 todo.py add b --high; python3 todo.py list", 2)]),
    Step("""Change how tasks are shown: every line of `list` now starts with `[ ]`, or `[x]` for a done task. The `(done)`
after the text goes away.

```
$ python todo.py add "buy milk"
1
$ python todo.py list
[ ] 1 buy milk
$ python todo.py done 1
$ python todo.py list --all
[x] 1 buy milk
```
""", [('''f"{task['id']}{'!' if task.get('high') else ''} {task['text']}{' (done)' if task['done'] else ''}"''',
       '''f"[{'x' if task['done'] else ' '}] {task['id']}{'!' if task.get('high') else ''} {task['text']}"''')],
         tried=["python3 todo.py list"],
         breaks=[Break("the message for no tasks is gone", [('    if not chosen:\n        print("nothing to do")\n', "")],
                       "python3 todo.py list", 1),
                 Break("the export has no header", [('        rows.writerow(["id", "text", "high", "done"])\n', "")],
                       "python3 todo.py add a; python3 todo.py export e; cat e", 5),
                 Break("spaces around the text stay", [("args.text.strip()\n    if not text:",
                                                        "args.text\n    if not text.strip():")],
                       'python3 todo.py add " tea "; python3 todo.py list', 4)]),
    Step("""`done` takes several numbers at once: `done 1 3`. If one of them is unknown, none is marked.
""", [('''    for task in tasks:
        if task["id"] == args.number:
            task["done"] = True
            save(tasks)
            return
    print(f"no task {args.number}", file=sys.stderr)
    sys.exit(1)
''', '''    known = {task["id"]: task for task in tasks}
    for number in args.number:
        if number not in known:
            print(f"no task {number}", file=sys.stderr)
            sys.exit(1)
    for number in args.number:
        known[number]["done"] = True
    save(tasks)
'''), ('"number", type=int)', '"number", type=int, nargs="+")')],
         tried=["python3 todo.py add a && python3 todo.py add b && python3 todo.py done 1 2 && python3 todo.py list"],
         breaks=[Break("the message goes to standard output", [('print(f"no task {number}", file=sys.stderr)',
                                                                'print(f"no task {number}")')],
                       "python3 todo.py done 7 2>/dev/null", 1),
                 Break("done says something", [("    save(tasks)\n\n\ndef cmd_export", "    save(tasks)\n    print('ok')\n"
                                                                                       "\n\ndef cmd_export")],
                       "python3 todo.py add a; python3 todo.py done 1", 1)]),
])

SHOP = Project("shop", "server.py", [
    Step("""Write an HTTP server, `server.py`, for the stock of a small shop. It listens on the port in `$PORT` and keeps
everything in memory. All answers are JSON.

- `POST /items` with `name` and `count` adds an item and answers 201 with the item: `id` (random), `name`, `count` and
  `created` (the time).
- `GET /items` answers with the list of items in the order they were added.
- `GET /items/ID` answers with one item; an unknown id gives 404 with `{"error": "no such item"}`.

```
GET /items
200
[]
```

```
GET /items/nope
404
{"error": "no such item"}
```
""", [("", '''import json
import os
import uuid
from datetime import datetime, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

ITEMS = {}


def add(data):
    item = {"id": str(uuid.uuid4()), "name": data["name"], "count": data["count"],
            "created": datetime.now(timezone.utc).isoformat()}
    ITEMS[item["id"]] = item
    return 201, item


class Handler(BaseHTTPRequestHandler):
    def reply(self, status, data):
        body = json.dumps(data).encode()
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def data(self):
        return json.loads(self.rfile.read(int(self.headers.get("Content-Length") or 0)) or b"{}")

    def do_GET(self):
        if self.path == "/items":
            return self.reply(200, list(ITEMS.values()))
        item = ITEMS.get(self.path.removeprefix("/items/"))
        if item:
            return self.reply(200, item)
        self.reply(404, {"error": "no such item"})

    def do_POST(self):
        self.reply(*add(self.data()))

    def log_message(self, *args):
        pass


ThreadingHTTPServer(("127.0.0.1", int(os.environ["PORT"])), Handler).serve_forever()
''')], tried=['POST /items {"name": "tea", "count": 3}', 'POST /items {"name": "tea", "count": 3} ; GET /items']),
    Step("""Check the input of `POST /items`: a missing or empty `name` gives 400 with `{"error": "name is required"}`, and a
`count` that is not a whole number of 0 or more gives 400 with `{"error": "count must be 0 or more"}`.
`count` is optional and defaults to 0.
""", [("    item = {", '''    if not data.get("name"):
        return 400, {"error": "name is required"}
    count = data.get("count", 0)
    if type(count) is not int or count < 0:
        return 400, {"error": "count must be 0 or more"}
    item = {'''), ('"count": data["count"]', '"count": count')],
         tried=['POST /items {"count": 3}', 'POST /items {"name": "tea", "count": -1}', 'POST /items {"name": "tea"}'],
         breaks=[Break("an added item answers 200", [("return 201, item", "return 200, item")],
                       "POST /items {\"name\": \"tea\", \"count\": 1}", 1),
                 Break("an unknown id gives 200", [('self.reply(404, {"error": "no such item"})',
                                                    'self.reply(200, {"error": "no such item"})')], "GET /items/x", 1)]),
    Step("""`DELETE /items/ID` removes an item and answers 204 without a body. An unknown id gives the same 404 as `GET`.

```
DELETE /items/nope
404
{"error": "no such item"}
```
""", [("    def do_POST(self):", '''    def do_DELETE(self):
        if ITEMS.pop(self.path.removeprefix("/items/"), None):
            self.send_response(204)
            self.end_headers()
        else:
            self.reply(404, {"error": "no such item"})

    def do_POST(self):''')],
         tried=[],
         breaks=[Break("the time of an item is lost",
                       [(',\n            "created": datetime.now(timezone.utc).isoformat()}', "}")],
                       'POST /items {"name": "tea"}', 1),
                 Break("a missing name is accepted", [('if not data.get("name"):', 'if "name" in data and not data["name"]:'),
                                                      ('"name": data["name"]', '"name": data.get("name")')],
                       'POST /items {"count": 3}', 2)]),
    Step("""`GET /items?name=TEXT` lists only the items whose name contains TEXT, in any case of letters.
""", [('        if self.path == "/items":\n            return self.reply(200, list(ITEMS.values()))\n',
       '''        path, _, query = self.path.partition("?")
        if path == "/items":
            wanted = parse_qs(query).get("name", [""])[0].lower()
            return self.reply(200, [item for item in ITEMS.values() if wanted in item["name"].lower()])
'''), ("from http.server", "from urllib.parse import parse_qs\nfrom http.server")],
         tried=['POST /items {"name": "Tea"} ; POST /items {"name": "milk"} ; GET /items?name=te'],
         breaks=[Break("the plain list is empty", [('.get("name", [""])[0]', '.get("name", ["?"])[0]')],
                       'POST /items {"name": "tea"} ; GET /items', 1),
                 Break("a negative count is accepted", [("type(count) is not int or count < 0", "type(count) is not int")],
                       'POST /items {"name": "tea", "count": -1}', 2),
                 Break("the count defaults to 1", [('data.get("count", 0)', 'data.get("count", 1)')],
                       'POST /items {"name": "tea"}', 2)]),
    Step("""Errors change their shape: every error is now `{"error": {"message": ..., "status": ...}}`.

```
GET /items/nope
404
{"error": {"message": "no such item", "status": 404}}
```
""", [("        body = json.dumps(data).encode()\n",
       '        if "error" in data:\n            data = {"error": {"message": data["error"], "status": status}}\n'
       "        body = json.dumps(data).encode()\n")],
         tried=[],
         breaks=[Break("deleting an unknown id gives 204", [('            self.reply(404, {"error": "no such item"})\n\n',
                                                             "            self.send_response(204)\n"
                                                             "            self.end_headers()\n\n")],
                       "DELETE /items/nope", 3),
                 Break("the search minds the case of letters", [('[""])[0].lower()', '[""])[0]')],
                       'POST /items {"name": "Tea"} ; GET /items?name=Te', 4)]),
    Step("""`PATCH /items/ID` changes `count`, with the same check of the input, and answers with the item.
""", [("    def do_POST(self):", '''    def do_PATCH(self):
        item = ITEMS.get(self.path.removeprefix("/items/"))
        count = self.data().get("count")
        if not item:
            return self.reply(404, {"error": "no such item"})
        if type(count) is not int or count < 0:
            return self.reply(400, {"error": "count must be 0 or more"})
        item["count"] = count
        self.reply(200, item)

    def do_POST(self):''')],
         tried=['PATCH /items/nope {"count": 1}'],
         breaks=[Break("the newest item comes first", [("for item in ITEMS.values() if", "for item in reversed(ITEMS.values()) if")],
                       'POST /items {"name": "a"} ; POST /items {"name": "b"} ; GET /items', 1),
                 Break("errors have no status any more", [(', "status": status}}', "}}")], "GET /items/x", 5)]),
], serve="python3 server.py")

REPORT = Project("report", "report.js", [
    Step("""Write `report.js`, run with node, which reads a CSV file of sales with the columns `day,shop,amount` and prints
the total per shop, sorted by name.

`sales.csv`:

```csv
day,shop,amount
2024-01-01,North,10
2024-01-01,South,5
2024-01-02,North,2.5
```

```
$ node report.js sales.csv
North 12.50
South 5.00
```

- A file that does not exist prints `cannot read FILE` on stderr and exits with 1.
""", [("", '''const fs = require("fs");

function read(file) {
  let text;
  try {
    text = fs.readFileSync(file, "utf8");
  } catch {
    console.error(`cannot read ${file}`);
    process.exit(1);
  }
  const [head, ...lines] = text.trim().split("\\n");
  const names = head.split(",");
  return lines.map((line) => Object.fromEntries(line.split(",").map((part, i) => [names[i], part])));
}

function totals(rows) {
  const sums = new Map();
  for (const row of rows) sums.set(row.shop, (sums.get(row.shop) || 0) + Number(row.amount));
  return [...sums].sort(([a], [b]) => (a < b ? -1 : 1));
}

const args = process.argv.slice(2);
const rows = read(args[0]);
for (const [name, sum] of totals(rows)) console.log(`${name} ${sum.toFixed(2)}`);
''')], tried=["node report.js missing.csv"]),
    Step("""Add `--by day` to total per day instead of per shop.

`sales.csv`:

```csv
day,shop,amount
2024-01-01,North,10
2024-01-01,South,5
2024-01-02,North,2.5
```

```
$ node report.js sales.csv --by day
2024-01-01 15.00
2024-01-02 2.50
```
""", [("function totals(rows) {", "function totals(rows, by) {"),
      ("sums.set(row.shop, (sums.get(row.shop) || 0)", "sums.set(row[by], (sums.get(row[by]) || 0)"),
      ("const rows = read(args[0]);", 'const at = args.indexOf("--by");\nconst by = at < 0 ? "shop" : args[at + 1];\n'
                                      "const rows = read(args[0]);"),
      ("totals(rows))", "totals(rows, by))")],
         breaks=[Break("amounts lose their two decimals", [("sum.toFixed(2)", "sum")],
                       "printf 'day,shop,amount\\nd,N,1\\n' > s; node report.js s", 1),
                 Break("the shops are not sorted", [("[...sums].sort(([a], [b]) => (a < b ? -1 : 1))", "[...sums]")],
                       "printf 'day,shop,amount\\nd,N,1\\nd,A,1\\n' > s; node report.js s", 1)]),
    Step("""`--top N` prints only the N highest totals, highest first.

`sales.csv`:

```csv
day,shop,amount
2024-01-01,North,10
2024-01-01,South,5
2024-01-02,North,2.5
2024-01-02,West,7
```

```
$ node report.js sales.csv --top 2
North 12.50
West 7.00
```
""", [("for (const [name, sum] of totals(rows, by))", '''let found = totals(rows, by);
const top = args.indexOf("--top");
if (top >= 0) found = found.sort(([, a], [, b]) => b - a).slice(0, Number(args[top + 1]));
for (const [name, sum] of found)''')],
         breaks=[Break("days are totalled per shop", [('at < 0 ? "shop" : args[at + 1]', '"shop"')],
                       "printf 'day,shop,amount\\nd,N,1\\n' > s; node report.js s --by day", 2),
                 Break("a missing file is a stack trace", [("  } catch {\n    console.error(`cannot read ${file}`);\n"
                                                            "    process.exit(1);\n  }", "  } finally {}")],
                       "node report.js missing.csv", 1)]),
    Step("""`--out FILE` writes the report to FILE instead of the screen and prints `wrote FILE`.

`sales.csv`:

```csv
day,shop,amount
2024-01-01,North,10
```

```
$ node report.js sales.csv --out totals.txt
wrote totals.txt
$ cat totals.txt
North 10.00
```
""", [("for (const [name, sum] of found) console.log(`${name} ${sum.toFixed(2)}`);",
       '''const text = found.map(([name, sum]) => `${name} ${sum.toFixed(2)}\\n`).join("");
const out = args.indexOf("--out");
if (out >= 0) {
  fs.writeFileSync(args[out + 1], text);
  console.log(`wrote ${args[out + 1]}`);
} else {
  process.stdout.write(text);
}''')],
         breaks=[Break("the lines run together", [(".toFixed(2)}\\n`", ".toFixed(2)}`")],
                       "printf 'day,shop,amount\\nd,N,1\\nd,A,1\\n' > s; node report.js s", 1),
                 Break("the lowest totals are taken", [("=> b - a)", "=> a - b)")],
                       "printf 'day,shop,amount\\nd,N,1\\nd,A,2\\n' > s; node report.js s --top 1", 3),
                 Break("the message for a missing file names nothing", [("cannot read ${file}", "cannot read the file")],
                       "node report.js missing.csv 2>&1", 1)]),
    Step("""Lines without a number in `amount` are skipped, and the report ends with `skipped N` when N is not 0.

`sales.csv`:

```csv
day,shop,amount
2024-01-01,North,10
2024-01-01,South,n/a
```

```
$ node report.js sales.csv
North 10.00
skipped 1
```
""", [("const rows = read(args[0]);", 'const all = read(args[0]);\n'
       'const rows = all.filter((row) => row.amount && !Number.isNaN(Number(row.amount)));\n'
       "const skipped = all.length - rows.length;"),
      ('.join("");\n', '.join("") + (skipped ? `skipped ${skipped}\\n` : "");\n')],
         breaks=[Break("a file that is written is also printed", [("  console.log(`wrote ${args[out + 1]}`);",
                                                                   "  console.log(`wrote ${args[out + 1]}`);\n"
                                                                   "  process.stdout.write(text);")],
                       "printf 'day,shop,amount\\nd,N,1\\n' > s; node report.js s --out o", 4),
                 Break("the line for skipped rows always shows", [('(skipped ? `skipped ${skipped}\\n` : "")',
                                                                   "`skipped ${skipped}\\n`")],
                       "printf 'day,shop,amount\\nd,N,1\\n' > s; node report.js s", 1)]),
    Step("""Show the amounts with a thousands separator and the currency after them: `1,234.50 EUR`. This applies to every
total the program prints or writes.

`big.csv`:

```csv
day,shop,amount
2024-01-01,North,1234.5
```

```
$ node report.js big.csv
North 1,234.50 EUR
```
""", [("${sum.toFixed(2)}", '${sum.toLocaleString("en-US", { minimumFractionDigits: 2, maximumFractionDigits: 2 })} EUR')],
         breaks=[Break("the top list is not cut", [(".slice(0, Number(args[top + 1]))", "")],
                       "printf 'day,shop,amount\\nd,N,1\\nd,A,2\\n' > s; node report.js s --top 1", 3),
                 Break("days are sorted backwards", [("a < b ? -1 : 1", 'by === "day" && a < b ? 1 : -1')],
                       "printf 'day,shop,amount\\nd,N,1\\ne,A,2\\n' > s; node report.js s --by day", 2)]),
], needs="node")

SPAN = Project("span", "span.py", [
    Step('''Write a Python module `span.py` with `parse(text)`, which turns a length of time into seconds.

```python
>>> from span import parse
>>> parse("90s")
90
>>> parse("2m")
120
>>> parse("1h30m")
5400
>>> parse("soon")
Traceback (most recent call last):
ValueError: not a length of time: 'soon'
```
''', [("", '''import re

UNITS = {"s": 1, "m": 60, "h": 3600}


def parse(text):
    parts = re.findall(r"(\\d+)([a-z])", text)
    if not parts or "".join(a + b for a, b in parts) != text or any(unit not in UNITS for _, unit in parts):
        raise ValueError(f"not a length of time: {text!r}")
    return sum(int(number) * UNITS[unit] for number, unit in parts)
''')], tried=["python: parse('')", "python: parse('5x')"]),
    Step('''Add `show(seconds)`, the opposite: the shortest text, without parts that are 0.

```python
>>> from span import show
>>> show(5400)
'1h30m'
>>> show(45)
'45s'
>>> show(0)
'0s'
```
''', [("    return sum(int(number) * UNITS[unit] for number, unit in parts)\n",
       '''    return sum(int(number) * UNITS[unit] for number, unit in parts)


def show(seconds):
    text = ""
    for unit, size in sorted(UNITS.items(), key=lambda pair: -pair[1]):
        number, seconds = divmod(seconds, size)
        if number:
            text += f"{number}{unit}"
    return text or "0s"
''')], tried=["python: show(3661)"],
         breaks=[Break("a bad text gives 0", [('        raise ValueError(f"not a length of time: {text!r}")\n',
                                               "        return 0\n")], "python3 -c 'from span import *; print(parse(\"soon\"))'", 1),
                 Break("the parts are not added up", [("return sum(int(number) * UNITS[unit] for number, unit in parts)",
                                                       "return max(int(number) * UNITS[unit] for number, unit in parts)")],
                       "python3 -c 'from span import *; print(parse(\"1h30m\"))'", 1)]),
    Step('''Support days, `d`, in both directions.

```python
>>> from span import parse, show
>>> parse("1d2h")
93600
>>> show(93600)
'1d2h'
```
''', [('"h": 3600}', '"h": 3600, "d": 86400}')], tried=["python: show(86400)"],
         breaks=[Break("0 gives an empty text", [('return text or "0s"', "return text")],
                       "python3 -c 'from span import *; print(show(0))'", 2),
                 Break("the smallest unit comes first", [("key=lambda pair: -pair[1]", "key=lambda pair: pair[1]")],
                       "python3 -c 'from span import *; print(show(5400))'", 2)]),
    Step('''`parse` accepts capital letters and spaces between the parts.

```python
>>> from span import parse
>>> parse("1H 30M")
5400
```
''', [("def parse(text):\n", 'def parse(text):\n    given, text = text, "".join(text.lower().split())\n'),
      ("not a length of time: {text!r}", "not a length of time: {given!r}")],
         tried=["python: parse(' 2m ')", "python: parse('Soon')"],
         breaks=[Break("the message shows the cleaned text", [("{given!r}", "{text!r}")],
                       "python3 -c 'from span import *; print(parse(\"So on\"))' 2>&1 | tail -1", 1),
                 Break("a unit nobody knows is a KeyError", [(" or any(unit not in UNITS for _, unit in parts)", "")],
                       "python3 -c 'from span import *; print(parse(\"5x\"))' 2>&1 | tail -1", 1)]),
    Step('''`show` puts a space between the parts from now on, because the long texts are hard to read.

```python
>>> from span import show
>>> show(5400)
'1h 30m'
```
''', [('text += f"{number}{unit}"', 'text += f" {number}{unit}"'), ('return text or "0s"', 'return text.strip() or "0s"')],
         breaks=[Break("days are lost", [(', "d": 86400', "")], "python3 -c 'from span import *; print(parse(\"1d\"))'", 3),
                 Break("0 gives an empty text", [('return text.strip() or "0s"', "return text.strip()")],
                       "python3 -c 'from span import *; print(show(0))'", 2)]),
    Step('''A plain number, as text or as `int`, means seconds in `parse`.

```python
>>> from span import parse
>>> parse("45")
45
>>> parse(45)
45
```
''', [("def parse(text):\n", 'def parse(text):\n    if str(text).isdigit():\n        return int(text)\n')],
         breaks=[Break("minutes are taken for seconds", [("        return int(text)\n", "        return int(text)\n"
                                                          '    if text.endswith("m"):\n        return int(text[:-1])\n')],
                       "python3 -c 'from span import *; print(parse(\"2m\"))'", 1),
                 Break("capital letters are refused", [('"".join(text.lower().split())', '"".join(text.split())')],
                       "python3 -c 'from span import *; print(parse(\"1H\"))' 2>&1 | tail -1", 4)]),
])

PROJECTS = [TODO, SHOP, REPORT, SPAN]
