# Security

> **Covers:** how to report a security problem, and what the guard and a project's `.nonslop.toml` can and cannot do. **Read when:** you found a way past a check, or you are about to run agents in a repository you did not write.

## Reporting a problem

Use GitHub's private vulnerability reporting: the "Report a vulnerability" button under the repository's **Security** tab. If the button is not there, open an issue that asks for a private channel and leave the details out of it.

## What the guard is

The guard and the other hooks protect against an agent's slips: a force push, a merge before review, a secret read into the conversation, an edit to a lint config. They are not a sandbox and not a defence against a hostile agent or a hostile repository. They judge a tool call from what it says, so a program that does the same thing inside its own code is not stopped. Use operating system isolation and narrow credentials for code you do not trust, and branch protection on the server for what must never happen.

The hooks see the built-in tools they are registered for (`Bash`, `Edit`, `Write`, `MultiEdit`, `NotebookEdit`, `Read`, `Grep` and the builder's hand-back). They do not see MCP tools or the PowerShell tool.

## Cloned repositories

A `.nonslop.toml` in a repository you clone can run commands (`[commands]`: the gates and the clean command) and switch checks off. A line at session start names some of what it does, not all of it. Read the file, and the repository's `.claude/settings.json`, before you start Claude Code there with the plugin enabled.
