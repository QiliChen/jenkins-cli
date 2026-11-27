# Jenkins CLI

![Python](https://img.shields.io/badge/Python-3.11%2B-3776AB?logo=python&logoColor=white)
![Platform](https://img.shields.io/badge/Platform-macOS%20%7C%20Linux-555555)
![Dependencies](https://img.shields.io/badge/Python%20Dependencies-None-2ea44f)
[![License](https://img.shields.io/badge/License-MIT-yellow.svg)](./LICENSE)

[简体中文](./README.md) | [English](./README_EN.md)

A lightweight command-line client for Jenkins based on API tokens. Query jobs, inspect the live version, list releasable tags, trigger builds, and read console logs. It works both as an interactive menu in a real terminal and as a scriptable CLI.

> Developed against Jenkins 2.46x. Other versions may work, but API fields can differ. API tokens use Basic Auth; no CSRF crumb is required on 2.96+.

## Features

- White interactive terminal menu with arrow-key selection and type-to-filter search
- Dynamically lists the jobs the current account can access, with build status
- Shows the parameters and git revision of a job's last successful build (the tag running in production)
- Resolves the business repository from build parameters and lists releasable tags via `git ls-remote`
- Triggers a build with a selected tag, with optional result polling and console log viewing
- `setup` configuration wizard and `doctor` environment check
- Non-interactive subcommands emit structured JSON for easy scripting

## Requirements

- Python 3.11+
- macOS or Linux
- A valid Jenkins account and API token
- Optional: a `git` client (required by the `tags` command)

The Python side uses the standard library only; no third-party packages are needed.

## Quick Start

```bash
git clone https://github.com/QiliChen/jenkins-cli.git
cd jenkins-cli
./install.sh
```

The installer checks Python, installs the `jks` command, and launches the configuration wizard on first install.

```bash
jks doctor
jks
```

If the shell cannot find `jks`, add the following line to `~/.zshrc` or `~/.bashrc`:

```sh
export PATH="$HOME/.local/bin:$PATH"
```

## Configuration

The first install runs `jks setup`, which asks for:

```dotenv
JENKINS_BASE_URL=https://jenkins.example.com
JENKINS_USER=your-username
JENKINS_API_TOKEN=your-api-token
```

`JENKINS_BASE_URL` should contain only the scheme and host. Generate the API token from the Jenkins page under "User → Settings → API Token → Add new Token"; it is shown only once.

Personal configuration is stored by default at:

```text
~/.config/jenkins-cli/.env
```

File permissions are set to `600` automatically. To reconfigure:

```bash
jks setup
```

Common optional variables:

| Variable | Default | Purpose |
| --- | --- | --- |
| `JENKINS_DEFAULT_JOB` | none | Default job used when `--job` is omitted |
| `JENKINS_TIMEOUT_SECONDS` | `20` | API request timeout |
| `JENKINS_TRUST_ENV` | `false` | Use the system proxy when `true`; connects directly by default |
| `JENKINS_ENV_FILE` | XDG config dir | Custom `.env` path |

Environment variables take precedence over `.env`.

## Usage

### Interactive menu

```bash
jks
```

The job list supports type-to-filter (Backspace to delete, Esc to clear/return). After selecting a job you can view the current version, list tags, pick a tag to release, and read logs.

### Non-interactive commands

All query commands emit structured JSON (`{"schema_version","ok","data"}`); on failure `ok=false` and the message goes to stderr.

```bash
# Authentication status and Jenkins version
jks status --compact

# List accessible jobs (folders are flattened to a/b form)
jks jobs --compact

# Show parameter definitions for one or multiple jobs concurrently (params/current support repeated --job)
jks params --job example-service
jks current --job service-a --job service-b --compact

# Show the last successful build's parameters and git revision (the live tag)
jks current --job example-service

# List releasable tags (resolves the business repo, then git ls-remote)
jks tags --job example-service --limit 20
```

Jobs inside folders use `/` as the separator, e.g. `--job folder/example-service`.

### Release

```bash
# Prompts for a yes confirmation before triggering
jks deploy --job example-service --param GIT_TAG_0=v1.2.3

# Skip confirmation and poll until the build finishes (180s default timeout via --watch-timeout)
jks deploy --job example-service --param GIT_TAG_0=v1.2.3 --yes --watch --watch-timeout 180

# Extract error snippets, or tail the build log (non-TTY defaults to last 120 lines; --all for full log)
jks log --job example-service --build lastBuild --errors
jks log --job example-service --build lastBuild --tail 50
```

`--param` can be repeated; parameter names follow the output of `jks params`.

### Dual-repository pipelines

Some pipelines check out an ops/release repository, while the actual business code and tag are passed in via build parameters (such as `GIT_URL_0` / `GIT_TAG_0`). The `tags` command resolves the business repository from build parameters first, so it does not need to read `config.xml` (which usually requires higher permissions). To release, pass the target tag to the corresponding `GIT_TAG_*` parameter.

## Environment Check

```bash
jks doctor
```

Checks the Python version, config file permissions, API authentication, and the `git` client. `FAIL` must be fixed; `WARN` means an optional feature is unavailable.

## Upgrade and Uninstall

Upgrade:

```bash
git pull
./install.sh
```

Reinstalling does not overwrite personal configuration.

Uninstall while keeping configuration:

```bash
./uninstall.sh
```

Remove personal configuration as well:

```bash
./uninstall.sh --purge
```

## Security

- Do not commit `.env` or real API tokens
- Do not expose tokens in issues, logs, or screenshots
- Each user should use their own API token to preserve correct authorization and audit records
- Deploying Jenkins over HTTPS is recommended
- If a token is leaked, revoke and regenerate it in Jenkins immediately

## Contributing

Issues and pull requests are welcome. Before submitting, make sure your changes contain no internal domains, job names, IPs, accounts, or secrets.

This is an independent open-source client for interacting with Jenkins; it is not an official Jenkins project.

## License

[MIT License](./LICENSE)
