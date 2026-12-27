# The review service

> **Covers:** the hosted reviewer in `service/`: running it for yourself with one command, using it as a GitHub Action without a server, running it as a paid service, its limits and what only the owner can do. **Read when:** you want pull requests reviewed automatically, or you change anything under `service/`.

The service watches pull requests on GitHub and runs `nonslop prove` on them. A bug is reported only with a command that fails, and the comment shows that command. What the engine suspects but cannot prove goes into the check's text, marked as unproven, and never fails the check.

There are three ways to use it:

| | You need | Good for |
|---|---|---|
| [GitHub Action](#github-action-no-server) | a secret in the repository | one or two repositories |
| [Self-hosted](#self-hosted-for-your-own-projects) | a machine with Docker | all your projects, with a dashboard |
| [Paid service](#paid-service) | a server, a domain, Stripe | reviewing for other people |

## GitHub Action, no server

Add the secret `ANTHROPIC_API_KEY` to the repository (or `CLAUDE_CODE_OAUTH_TOKEN` with what `claude setup-token` prints), then this file:

```yaml
# .github/workflows/review.yml
name: Review
on: pull_request
permissions:
  contents: read
  pull-requests: write
concurrency:
  group: review-${{ github.event.pull_request.number }}
  cancel-in-progress: true
jobs:
  review:
    runs-on: ubuntu-latest
    steps:
      - uses: actions/checkout@v4
        with:
          fetch-depth: 0
          persist-credentials: false
      - uses: stcksmsh/nonslop/service/action@main
        with:
          anthropic_api_key: ${{ secrets.ANTHROPIC_API_KEY }}
```

Both `with` lines of the checkout are needed: the first brings the commits to compare, the second keeps the GitHub token out of a folder that reviewed code can read. The action stops with a message if one is missing. Replace `@main` with a commit id if you want to decide yourself when it changes.

| Input | Default | Meaning |
|---|---|---|
| `anthropic_api_key` or `claude_code_oauth_token` | | the model login, one of the two |
| `model` | the engine's | as `claude --model` takes it |
| `max_cost`, `max_minutes` | 6, 40 | a review that reaches a limit stops and shows what it has |
| `comment` | `true` | `false` writes only the job's summary |
| `fail_on_bugs` | `true` | `false` only warns |
| `github_token` | the job's | leave it; comments made with a person's token are not recognised later and would repeat |

The output `result` is the path of the review as JSON.

Pull requests from forks and from Dependabot get no secrets from GitHub, so they are skipped with a notice. Do not change the event to `pull_request_target` to get around that: it hands secrets to a job that works on a stranger's code, and the action refuses it. There is no false alarm button here; a bug is commented once per pull request, also after later pushes.

## Self-hosted, for your own projects

You need a machine with Docker, its compose plugin and about 6 GB of memory for each review that runs at the same time. No domain, no open port and no Stripe.

```bash
git clone https://github.com/stcksmsh/nonslop && cd nonslop
docker compose -f service/compose.yaml up -d
docker compose -f service/compose.yaml logs web
```

1. The log shows a set-up link. Open it on the same machine and press the button: GitHub shows a form that is already filled in and creates an app that belongs to you. For an app owned by an organization, type its name first, and install the app on that organization too: its owners are then the operators of the service.
2. GitHub asks which repositories the app may see. Choose them.
3. Sign in at <http://localhost:8080>, open Settings and save an Anthropic API key. Give the key a spending limit in the Claude Console as well.
4. Open a pull request.

To use one login for everything instead of step 3, copy `service/settings.env.example` to `service/settings.env`, fill in one of its first two lines and run the `up` command again. `NONSLOP_CLAUDE_OAUTH_TOKEN` takes what `claude setup-token` prints; it is for your own projects only and is refused when billing is on.

If nothing happens, ask the service what is missing:

```bash
docker compose -f service/compose.yaml exec worker python3 -m nonslop_service doctor
```

At `localhost` the service asks GitHub for news every 30 seconds. With a public address (`NONSLOP_URL`) GitHub calls the service instead, and the service still looks every 10 minutes for calls it missed. It sees only the last 100, so after a long break comment `/nonslop review` where a review is missing.

From another machine, reach the dashboard through SSH (`ssh -L 8080:localhost:8080 yourserver`) or set up a [public address](#paid-service).

### Commands in a pull request

They need write access to the repository.

- `/nonslop review` reviews the latest commit, also in a draft or in a pull request from a fork
- `/nonslop stop` stops the running review
- `/nonslop false-alarm ID` marks a bug as wrong; the same bug is not reported in this repository again

### What happens when

- A pull request is opened: it is reviewed. Drafts are not, unless the settings say so. Pull requests from forks wait for a `/nonslop review`.
- A new push: the running review is stopped, the commands of the open bugs run again, and the new commit is reviewed.
- A merge: bugs whose command still fails count as merged unfixed, the others as fixed before merge. The dashboard's share uses only these two numbers, without false alarms.

If you switch off "Review again after each push", do not make the check required on GitHub: a push then only runs the old commands again.

### Settings

Everything has a default. `service/settings.env.example` lists what is worth changing.

| Name | Default | Meaning |
|---|---|---|
| `NONSLOP_URL` | `http://localhost:8080` | the address people open; anything but localhost must be https |
| `NONSLOP_WORKERS` | 1 | reviews at the same time |
| `NONSLOP_JOB_MEMORY`, `_CPUS`, `_DISK`, `_TIMEOUT` | 6g, 2, 4g, 2700 | limits of one review; the disk is in memory and counts toward it |
| `NONSLOP_RUNTIME` | Docker's | `runsc` for gVisor |
| `NONSLOP_DATABASE_URL` | SQLite | `postgresql://...`; needs the build argument below |
| `NONSLOP_BACKUP_KEEP` | 14 | daily backups to keep |

Three names are read by compose itself and belong in the shell or in `service/.env`: `NONSLOP_PORT` (8080), `NONSLOP_DOMAIN` (for the built-in https) and `NONSLOP_REQUIREMENTS=requirements-postgres.txt` (adds the Postgres driver; build again after setting it).

### Backups, updates, deletion

- Every day a backup goes to `/data/backups` in the `data` volume. Copy them to another machine: a backup next to the database does not survive a lost disk. The folder `/data/secrets` holds the key that opens the stored secrets; keep a copy of it apart from the backups, because without it saved model keys and the app's credentials are lost.
- Restore: `docker compose -f service/compose.yaml down`, then `docker compose -f service/compose.yaml run --rm web restore /data/backups/FILE`, then `up -d`. Accounts deleted after that backup are deleted again. With Postgres use `pg_dump` and `pg_restore`; the built-in backup covers SQLite only.
- Update: `git pull`, then `docker compose -f service/compose.yaml up -d --build`.
- Results are deleted after the number of days in the account's settings. An owner can download or delete everything of an account in Settings. Removing the app from GitHub deletes the account's data after 30 days. Backups keep deleted data until they are rotated out.
- Billing records, the audit log and the list of GitHub's calls stay for 400 days.
- When old results are deleted, a false alarm among them ends too, so that bug can be reported again.

## Paid service

Everything above, plus accounts for strangers, plans and Stripe. Try all of it with Stripe's test keys first; the service refuses live keys until `allow_live_payments = true` in `service/config/plans.toml`.

1. Point a domain at the server. In `service/settings.env` set `NONSLOP_URL=https://reviews.example.com`.
2. In `service/config/plans.toml` set the prices, the limits, your name and the links to your terms, privacy page and support. **All dollar amounts in that file are placeholders for the owner to decide.** The price page shows a plan as not for sale until its `stripe_price` is set.
3. In Stripe (test mode) create a product with a monthly price per unit and put its `price_...` id into `stripe_price`. Switch on the customer portal. Create a webhook to `https://reviews.example.com/webhooks/stripe` with these events: `checkout.session.completed` and `customer.subscription.created`, `.updated`, `.deleted`, `.paused`, `.resumed`.
4. In `service/settings.env` set `NONSLOP_BILLING=stripe`, `STRIPE_SECRET_KEY` and `STRIPE_WEBHOOK_SECRET`. Set `NONSLOP_ANTHROPIC_API_KEY` only if a plan lends your key to customers.
5. Install gVisor on the server and set `NONSLOP_RUNTIME=runsc`.
6. Start with https: `NONSLOP_DOMAIN=reviews.example.com docker compose -f service/compose.yaml --profile tls up -d --build`. Then open the set-up link from the log and run `doctor`.

**Seats.** Public repositories and private ones of a personal account are free, with the customer's own key and the free plan's limits. In a private repository of an organization, the author of a pull request needs a paid seat. Unused seats are given out automatically unless the owner of the account switches that off. Bots use no seat, but the account needs at least one paid seat. When an account pays for fewer seats than it has given out, the newest ones stop counting. A plan that changes while a review runs does not stop that review.

**Your model key.** Before every model call the service reserves the most the call can cost and settles it afterwards; when a cap would be passed, the call is refused. There is a cap per review, per seat and month, and per day for the whole service. After a crash in the middle of a call the reserved amount stays counted. In the project's own trial a review of one pull request cost $2.31 to $3.24, so with the placeholder numbers (a $24 seat with $12 of model use) your key pays for about four or five such reviews per seat and month. Decide the price with that in mind, or let customers bring their own key.

**More than one machine.** The worker controls Docker, which makes it as powerful as root on its machine. For a service with customers, run `worker`, `gateway`, `relay` and `packages` on one machine, `web` on another, and Postgres for both. Both need the same `/data/secrets/master` file. The compose file here is for one machine; this split has not been tried.

## How untrusted code is kept away

- Each review runs in a new container without network, with no secrets of the service, a read-only system and limits on memory, processors, processes and time. The code of the pull request runs as another user than the engine.
- The model is reached through a relay that knows only a token for this one review. The real key never enters the container. Repository code can open a connection to the relay, but gets no answer without the token.
- The worker fetches the code with a token for that one repository that can only read, outside the container. The code never sees it.
- Packages come through a proxy that allows only package registries. **What stays possible:** a malicious pull request or dependency could upload private code to such a registry, as in any CI that installs packages. "Let reviews download packages" in the settings switches this off.
- Calls from GitHub and Stripe need a valid signature and count once. Every id in an address is looked up together with the account and the repositories the signed-in person can see on GitHub; others get "not found".
- Access is read from GitHub at sign-in and a session ends after 24 hours. Somebody removed on GitHub can therefore still read reports for up to a day.
- Model keys and tokens are encrypted in the database (AES-GCM). Pages load no scripts.

The service depends on one package outside Python's standard library, `cryptography`, because the standard library has neither authenticated encryption nor the RSA signature GitHub asks for. `psycopg` is needed only for Postgres.

## Limits

- GitHub only. No GitLab, no Bitbucket.
- A bug is only as real as its command. Read it before you change code because of it, and use the false alarm button.
- "No proven bugs" does not mean there are none.
- The default model, Claude Opus 5.6, keeps requests for 30 days at Anthropic. An account that must not have that cannot use it.
- Stripe keeps its own records and invoices when an account is deleted here.
- Tested with stand-ins for GitHub, Stripe, the model and the engine, and with real Docker and Postgres. **Not yet run against the real GitHub, Stripe or Anthropic**, nor has the action on a real runner, the built-in https, gVisor or the Claude login token. Do one full pass with test accounts before anybody depends on it.

## What only the owner can do

1. Register the GitHub App (the set-up link does it in two clicks) and decide whether it is public.
2. Open the Stripe account, create the prices and switch on live payments.
3. Buy the domain and rent the server.
4. Write the terms, the privacy page and the contract for processing customers' code, with legal advice. The service only links to them.
5. Set the prices, the limits and the caps on the service's model key.
6. Get an API key from Anthropic with a spending limit, and check that its terms cover a service like this.

## Working on it

The code is `service/nonslop_service/`. To run it without Docker images: `cd service && NONSLOP_DATA=/some/folder python3 -m nonslop_service serve`. Tests: `python3 tests/test_service_web.py`, and the same with `billing`, `review`, `upkeep`, `action` and `docker`. They need the `cryptography` package and skip without it. `NONSLOP_TEST_DOCKER=1` lets the last one use the real Docker, and `NONSLOP_TEST_POSTGRES=postgresql://...` runs the others on Postgres.
