"""A stand-in for `nonslop prove --json <base>..<head>` in the service's tests: it asks the model, whose answer the test sets.

It follows the engine's contract: findings as JSON on stdout, exit code 1 when there are some.
"""
import json
import os
import subprocess
import sys
import time
import urllib.error
import urllib.request


def main(span: str) -> int:
    base, _, head = span.partition("..")
    diff = subprocess.run(["git", "diff", base, head], capture_output=True, text=True, check=True).stdout
    if subprocess.run(["git", "rev-parse", "HEAD"], capture_output=True, text=True, check=True).stdout.strip() != head:
        print("the checkout is not the head", file=sys.stderr)
        return 1
    asked = {"model": os.environ["NONSLOP_MODEL"], "max_tokens": 8000, "stream": True,
             "messages": [{"role": "user", "content": f"Review this:\n{diff}"}]}
    request = urllib.request.Request(f"{os.environ['ANTHROPIC_BASE_URL']}/v1/messages", json.dumps(asked).encode(),
                                     {"x-api-key": os.environ["ANTHROPIC_API_KEY"], "content-type": "application/json",
                                      "anthropic-version": "2023-06-01"})
    try:
        with urllib.request.urlopen(request, timeout=60) as answer:
            events = [json.loads(line[5:]) for line in answer.read().decode().splitlines() if line.startswith("data:")]
    except urllib.error.HTTPError as error:
        print(error.read().decode(), file=sys.stderr)
        return 1
    said = "".join(event["delta"]["text"] for event in events if event["type"] == "content_block_delta")
    if said.startswith("SLEEP"):
        time.sleep(float(said.split()[1]))
        said = "[]"
    found = json.loads(said)
    report = {"complete": True, **(found if isinstance(found, dict) else {"findings": found})}
    print(json.dumps(report))
    return 1 if report["findings"] or not report["complete"] else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[-1]))
