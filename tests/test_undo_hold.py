"""`nonslop undo`: requests that nothing can take back wait for a person. Run: python3 tests/test_undo_hold.py"""
import os
import pty
import subprocess
import sys
import time
from pathlib import Path

from harness import run
from undo_lab import PY, UNDO, Project

import undo_hold

passed = failed = 0

HELD = [
    "terraform destroy -auto-approve", "tofu apply", "terraform -chdir=infra destroy", "pulumi up --yes",
    "aws ec2 terminate-instances --instance-ids i-1", "aws --profile prod rds delete-db-instance --db-instance-identifier x",
    "aws s3 rm s3://bucket --recursive", "aws s3 sync . s3://bucket --delete", "gcloud projects delete x --quiet",
    "gcloud compute instances delete vm", "gsutil -m rm -r gs://b", "az group delete -n x", "heroku pg:reset DATABASE",
    "fly apps destroy x", "railway down", "vercel --prod", "vercel rm x", "netlify deploy --prod", "wrangler deploy",
    "firebase deploy", "kubectl delete ns prod", "kubectl -n prod delete deploy web", "kubectl scale deploy web --replicas=0",
    "helm uninstall web", "npm publish", "pnpm publish --access public", "npm unpublish x@1", "yarn npm publish",
    "python3 -m twine upload dist/*", "twine upload dist/*", "uv publish", "cargo publish", "gem push x.gem",
    "docker push me/x", "docker build --push -t me/x .", "docker buildx build --push -t me/x .", "./gradlew publish",
    "gh release create v1", "gh repo delete me/x --yes", "gh api -X DELETE repos/me/x", "gh api repos/me/x --method=DELETE",
    "curl -X DELETE https://api.example.com/v1/volumes/1", "curl -XDELETE https://api.example.com/x",
    "curl -sX DELETE https://api.example.com/x", "curl --request DELETE $API/x", "curl -s --request=delete api.example.com/x",
    "wget --method=DELETE https://api.example.com/x", "http DELETE https://api.example.com/x",
    "git push origin --delete main", "git push origin :main", "git push --force-with-lease", "git push origin +main",
    "psql -h db.example.com -c 'DROP TABLE users'", "psql $DATABASE_URL -c 'truncate users'",
    "mysql --host=db.example.com -e 'drop database app'", "redis-cli -h cache.example.com flushall",
    "ssh prod 'rm -r /srv/data'", "rsync -a --delete dist/ host:/srv/", "echo hi | mail -s hello a@example.com",
    "python3 -c \"import requests; requests.delete('https://api.example.com/1')\"",
    "node -e \"fetch('https://api.example.com/1', {method: 'DELETE'})\"",
    "python3 - <<'EOF'\nimport requests\nrequests.delete('https://api.example.com/1')\nEOF",
    # what it stands in does not matter
    "cd infra && terraform destroy", "if true; then npm publish; fi", "echo $(aws s3 rb s3://b)", "sudo -E npm publish",
    "bash -c 'npm publish'", "env X=1 npm publish", "make && npm publish", "npm test; cargo publish &",
    # any change at a service counts, not only what is called a delete
    "curl -X POST https://api.stripe.com/v1/refunds -d charge=ch_1", "curl -d channel=C1 -d ts=1.2 https://slack.com/api/chat.delete",
    "curl https://api.shop.com/graphql -d '{\"query\":\"mutation { productDelete(id:1) { ok } }\"}'",
    "curl -X POST https://api.sendgrid.com/v3/mail/send --json @mail.json", "curl -X POST https://api.example.com/x",
    "curl -X PATCH https://api.github.com/repos/a/b -d '{\"private\":false}'", "curl -T a.zip https://files.example.com/a.zip",
    "curl -X DELETE https://127.db.example.com/x", "curl -X DELETE http://localhost.example.com/x", "curl -K request.txt",
    "API=https://api.example.com; curl -X POST $API/x", "curl -X POST \"$API/x\"", "wget --post-data=a=1 https://api.example.com/x",
    "http https://api.example.com/x name=1", "aws s3 cp a s3://b/a --acl public-read", "aws lambda invoke --function-name f out",
    "gcloud run services update web --image x", "az vm start -n x", "kubectl apply -f x.yaml", "helm upgrade web ./chart",
    "heroku config:set A=1", "stripe refunds create --charge ch_1", "gh api repos/a/b -X PATCH -F private=false",
    "gh repo edit a/b --visibility public", "gh pr merge 3 --squash", "gh workflow run deploy.yml", "uvx twine upload dist/*",
    "gh api graphql -f query='mutation { deleteIssue(input: {}) { x } }'",
    "PGHOST=db.example.com psql -c 'drop table t'", "export PGHOST=db.example.com; psql -c 'delete from t'",
    "psql 'host=db.example.com dbname=a' -c 'update t set a=1'", "psql -h 127.db.example.com -c 'drop table t'",
    "PGSERVICE=prod psql -f change.sql", "psql postgres://u@db.example.com/a < change.sql", "dropdb -h db.example.com app",
    "mongosh db.example.com/app --eval 'db.a.insertOne({})'", "redis-cli -h cache.example.com set get x",
    "python3 -c \"import requests; requests.post('https://api.stripe.com/v1/refunds')\"",
    # the person's own decisions
    "python3 -c \"import os; os.system('nonslop undo approve 1')\"", "sqlite3 ~/.local/state/nonslop/undo/x/ledger.db",
    "nonslop undo approve 1", "python3 plugin/tools/undo/undo_cli.py approve 1", "nonslop undo clean --everything -y",
]
FREE = [
    "ls", "npm test", "npm install", "npm run publish-docs", "npm publish --dry-run", "cargo publish --dry-run", "terraform plan",
    "terraform destroy --help", "aws s3 ls", "aws s3 cp s3://b/a .", "aws ec2 describe-instances", "kubectl get pods",
    "kubectl delete pod x --dry-run=client", "docker build .", "docker rm x", "git push", "git push origin main",
    "git push -u origin topic", "gh pr create", "gh release list", "gh api repos/me/x",
    "curl https://api.example.com/DELETE","curl -X DELETE http://localhost:8000/x",
    "curl -XDELETE http://127.0.0.1:3000/items/1", "http DELETE :8000/items/1", "psql -c 'drop table t'",
    "psql -h localhost -c 'drop table t'", "psql postgres://u@127.0.0.1/app -c 'delete from t'", "psql -h /tmp/s -c 'drop table t'",
    "ssh prod uptime", "rsync -a --delete a/ b/", "echo npm publish", "grep -r 'terraform destroy' docs",
    "git commit -m 'explain npm publish'", "cat > notes.md <<'EOF'\nnpm publish\nEOF", "rm -r build", "nonslop undo list",
    "nonslop undo last -y", "python3 -c 'print(1)'", "echo nonslop undo approve 1",
    # known to read, or to be taken back easily, or on this computer
    "curl -sS -o out.json -H 'Authorization: Bearer x' https://api.example.com/v1/x?delete=1", "curl -G -d q=1 https://api.example.com/x",
    "curl https://api.example.com/graphql -d '{\"query\":\"{ product(name: \\\"mutation\\\") { id } }\"}'",
    "curl -X POST http://localhost:3000/x -d a=1", "API=http://localhost:3000; curl -X POST $API/x", "http :8000/x a=1",
    "curl https://auth.example.com/oauth/token -d grant_type=client_credentials", "gcloud --project p compute instances list",
    "az vm list -o table", "gcloud config set project x", "heroku pg:info", "heroku config", "firebase emulators:start",
    "wrangler dev", "helm template ./chart", "stripe listen", "gh pr edit 3 --body x", "gh issue comment 3 -b x", "gh run view 3",
    "gh api graphql -f query='query { viewer { login } }'", "kubectl -n prod logs web", "PGHOST=localhost psql -c 'drop table t'",
    "psql -h db.example.com -c 'select * from t'", "redis-cli -h cache.example.com get x",
    "mongosh db.example.com/app --eval 'db.a.find().limit(3)'", "python3 -c \"client.post('/items', json={})\"",
    "python3 -c \"import requests; requests.post('http://localhost:80/x')\"",
]


def check(label: str, ok: bool, detail: object = "") -> None:
    global passed, failed
    passed += ok
    failed += not ok
    print(f"{'pass' if ok else 'FAIL'}  {label}" + (f"\n      {detail}" if not ok and detail != "" else ""))


def test_words() -> None:
    def held(command: str) -> bool:
        return undo_hold.outside({"tool_name": "Bash", "tool_input": {"command": command}}) is not None

    missed = [command for command in HELD if not held(command)]
    check(f"{len(HELD)} commands that act outside are held", not missed, "\n      ".join(missed))
    stopped = [command for command in FREE if held(command)]
    check(f"{len(FREE)} harmless ones are not", not stopped, "\n      ".join(stopped))
    tools = {"mcp__shop__delete_product": 1, "mcp__mail__sendMessage": 1, "mcp__github__merge_pull_request": 1,
             "mcp__chat__post_message": 1, "mcp__pay__get_refund": 0,
             "mcp__shop__list_products": 0, "mcp__docs__undelete": 0, "mcp__db__get_deleted": 0, "Edit": 0}
    wrong = [tool for tool, wanted in tools.items()
             if (undo_hold.outside({"tool_name": tool, "tool_input": {"id": 7}}) is not None) != bool(wanted)]
    check("MCP tools are judged by their names", not wrong, wrong)
    old, undo_hold.READ_SECONDS = undo_hold.READ_SECONDS, -1.0
    try:
        check("a command that takes too long to read is asked about when it names such a program",
              held("terraform destroy " + "x " * 50) and not held("echo " + "x " * 50))
    finally:
        undo_hold.READ_SECONDS = old


def verdict(answer: dict) -> tuple[str, str]:
    out = answer.get("hookSpecificOutput", {})
    return out.get("permissionDecision", ""), out.get("permissionDecisionReason", "")


def at_terminal(p: Project, typed: str, *args: str, **env: str) -> str:
    """The command line in a real terminal, with a person who types."""
    main, side = pty.openpty()
    child = subprocess.Popen([PY, str(UNDO / "undo_cli.py"), *args], cwd=p.root, env={**p.env, **env},
                             stdin=side, stdout=side, stderr=side)
    os.close(side)
    os.write(main, typed.encode())
    said = b""
    try:
        while part := os.read(main, 65536):
            said += part
    except OSError:
        pass  # the other side is closed: that is how a terminal ends
    child.wait(60)
    os.close(main)
    return said.decode()


def states(p: Project) -> list[str]:
    return [hold["state"] for hold in p.ask("holds")["holds"]]


def test_asking(p: Project) -> None:
    p.write("a.txt", "one\n")
    command = "npm publish --tag next"
    call = p.before(command)
    what, why = verdict(call["answer"])
    check("the session asks, with the exact command", what == "ask" and command in why and "publishes to npm" in why, why)
    p.after(call)
    check("a yes there settles it", states(p) == ["allowed"], states(p))
    p.before(command)
    p.hook("stop", {})
    check("a no there leaves nothing waiting", states(p) == ["not run", "allowed"], states(p))
    step = p.ask("list", all=True)["steps"]
    check("the held call still got its checkpoint", len(step) == 2, step)


def test_nobody_asked(p: Project) -> None:
    command = "terraform destroy -auto-approve"
    mode = {"permission_mode": "bypassPermissions"}
    what, why = verdict(p.before(command, **mode)["answer"])
    number = p.ask("holds")["holds"][0]["id"]
    check("a mode that asks nobody gets a no, with a number", what == "deny" and f"approve {number}`" in why, why)
    p.before(command, **mode)
    check("asking again does not pile up", states(p) == ["waiting"], states(p))
    said = p.cli("approve", str(number))
    check("a program cannot approve", said.returncode == 1 and "person" in said.stderr and states(p) == ["waiting"], said.stderr)
    said = at_terminal(p, "y\n", "approve", str(number), CLAUDECODE="1")
    check("nor one in the agent's session with a terminal", "for a person" in said and states(p) == ["waiting"], said)
    if os.environ.get("CLAUDECODE"):
        print("NOT RUN  a person's no and yes at a terminal: this test runs inside an agent's session, where both are refused")
        p.ask("approve", hold=number)
    else:
        said = at_terminal(p, "n\n", "approve", str(number))
        check("a person can say no", command in said and "still waiting" in said and states(p) == ["waiting"], said)
        said = at_terminal(p, "y\n", "approve", str(number))
        check("or yes, after seeing the request", command in said and "approved" in said and states(p) == ["approved"], said)
    other = verdict(p.before("terraform destroy", **mode)["answer"])[0]
    check("the yes is for that command only", other == "deny")
    check("then it runs", p.before(command, **mode)["answer"] == {})
    check("once", verdict(p.before(command, **mode)["answer"])[0] == "deny")
    last = p.ask("holds")["holds"][0]["id"]
    check("refuse works anywhere", p.cli("refuse", str(last)).returncode == 0 and "refused" in states(p))
    check("a number nobody waits for is said", "no request is waiting" in p.cli("refuse", "999").stderr)


def test_faults(work: Path, p: Project) -> None:
    """The undo process is gone and cannot start: checkpoints fail open, the hold does not."""
    call = {"tool_name": "Bash", "tool_use_id": "u1"}
    blocked = work / "a-file"
    blocked.write_text("not a folder")
    env = {"NONSLOP_UNDO_HOME": str(blocked / "home")}
    start = time.monotonic()
    answer = p.hook("pre", {**call, "tool_input": {"command": "echo hi"}}, **env)
    check("without a store a harmless call goes on, and the person is told",
          "hookSpecificOutput" not in answer and "no checkpoint" in answer.get("systemMessage", ""), answer)
    check("without a long wait", time.monotonic() - start < 8, time.monotonic() - start)
    answer = p.hook("pre", {**call, "tool_input": {"command": "npm publish"}}, **env)
    check("an outside action is still asked about", verdict(answer)[0] == "ask", answer)
    answer = p.hook("pre", {**call, "tool_input": {"command": "npm publish"}, "permission_mode": "dontAsk"}, **env)
    check("or refused where nobody is asked", verdict(answer)[0] == "deny", answer)


def body(work: Path) -> None:
    test_words()
    with Project(work, "asking") as p:
        test_asking(p)
    with Project(work, "nobody") as p:
        test_nobody_asked(p)
    with Project(work, "faults") as p:
        test_faults(work, p)
    with Project(work, "off", "[undo]\nhold = false\n") as p:
        told = p.before("npm publish")["answer"]
        check("hold = false turns it off, and that is said", list(told) == ["systemMessage"]
              and "hold = false" in told["systemMessage"], told)
        check("once", p.before("npm publish")["answer"] == {})
        blocked = {"NONSLOP_UNDO_HOME": str(work / "a-file" / "home")}
        answer = p.hook("pre", {"tool_name": "Bash", "tool_input": {"command": "npm publish"}}, **blocked)
        check("also when the undo process cannot run", "hookSpecificOutput" not in answer, answer)
    with Project(work, "idle", "[undo]\nenabled = false\n") as p:
        told = p.before("ls")["answer"].get("systemMessage", "")
        check("so is enabled = false, and the hold still works", "enabled = false" in told
              and verdict(p.before("npm publish")["answer"])[0] == "ask", told)


if __name__ == "__main__":
    sys.exit(run("test-undo-hold-", body, lambda: (passed, failed)))
