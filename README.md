# StackOne Plugins for Agents

Agent plugins made by [StackOne](https://stackone.com) — integration infrastructure for AI agents, plus a prompt-injection defense hook.

## Install

### Claude Code (plugin marketplace)

```bash
# Add the marketplace
/plugin marketplace add stackonehq/agent-plugins

# Browse the catalog interactively (Discover tab)
/plugin

# Install any plugin (one per skill)
/plugin install stackone-platform@stackone-agent-plugins
/plugin install stackone-connect@stackone-agent-plugins
/plugin install stackone-agents@stackone-agent-plugins
/plugin install stackone-connectors@stackone-agent-plugins
/plugin install stackone-cli@stackone-agent-plugins
/plugin install stackone-unified-connectors@stackone-agent-plugins
/plugin install stackone-defender@stackone-agent-plugins

# The hosted StackOne MCP connector and its skills (tools for 30,000+ actions, OAuth sign-in)
/plugin install stackone@stackone-agent-plugins
```

### Google Antigravity (hosted MCP connector)

Install the StackOne connector directly from its repository.

```sh
agy plugin install https://github.com/StackOneHQ/stackone-plugin
```

Open `/plugin` → **Installed** → **stackone** → **Sign in**. After signing in with your StackOne account, ask “List my connected StackOne accounts.” See the [connector README](plugins/integrations/stackone/#install) for supported hosts and setup.

For on-device scanning of tool results, the catalog also includes a separate [StackOne Defender plugin for Antigravity](plugins/security/stackone-defender-antigravity/#install).

### Any agent (via Skills CLI)

```bash
# Install all skills (works with Claude Code, Cursor, Codex, Windsurf, etc.)
npx skills add stackonehq/agent-plugins

# Install a specific skill
npx skills add stackonehq/agent-plugins@stackone-agents
```

## Available Plugins

| Plugin | Category | What it does | When to use |
|--------|----------|--------------|-------------|
| [`stackone-platform`](plugins/integrations/stackone-platform/) | Integrations | API keys, accounts, logs, debugging | "Set up StackOne", "list my accounts", "debug API errors" |
| [`stackone-connect`](plugins/integrations/stackone-connect/) | Integrations | Account linking via Connect Sessions and the Hub component | "Connect a provider", "embed the integration picker" |
| [`stackone-agents`](plugins/integrations/stackone-agents/) | Integrations | Build AI agents with TypeScript/Python SDK, MCP, or A2A | "Add StackOne tools to my agent", "set up MCP" |
| [`stackone-cli`](plugins/integrations/stackone-cli/) | Integrations | Custom connector development and deployment | "Build a custom connector", "deploy my connector" |
| [`stackone-connectors`](plugins/integrations/stackone-connectors/) | Integrations | Discover connectors, actions, and integration capabilities | "Which providers does StackOne support?" |
| [`stackone-unified-connectors`](plugins/integrations/stackone-unified-connectors/) | Integrations | Build unified connectors that transform provider data into standardized schemas | "Start unified build for [provider]", "map fields to schema" |
| [`stackone-defender`](plugins/security/stackone-defender/) | Security | Detect prompt injection and jailbreak attacks in tool results using local ML | "Scan for prompt injection", "is this text safe?", "protect my agent" |
| [`stackone`](plugins/integrations/stackone/) | Integrations | Search and run actions across linked accounts through StackOne’s hosted MCP server, with skills for linking accounts, running actions and drafting policies. [StackOneHQ/stackone-plugin](https://github.com/StackOneHQ/stackone-plugin) is a copy of this folder for hosts that install a whole repository. | "Use StackOne to create a Jira issue", "list my connected accounts" |

The integration skills include focused instructions, step-by-step workflows, concrete examples, and troubleshooting.

## Repository Structure

```
agent-plugins/
├── .claude-plugin/
│   └── marketplace.json          # Marketplace manifest — lists all plugins
├── .github/scripts/stackone-plugin/ # Per-host checks for the stackone plugin
├── scripts/
│   ├── scan-skills.sh            # SkillSpector over the changed (or all) skills
│   ├── audit_skill_text.py       # Skill text audit, copied from powerful-plugins
│   └── audit_skill_text.pin      # The powerful-plugins commit it was copied from
└── plugins/
    ├── integrations/
    │   ├── stackone/                  # Hosted MCP connector, its skills and a manifest per host
    │   ├── stackone-platform/
    │   ├── stackone-connect/
    │   ├── stackone-agents/
    │   ├── stackone-connectors/
    │   ├── stackone-cli/
    │   └── stackone-unified-connectors/
    └── security/
        ├── stackone-defender/             # Claude Code
        └── stackone-defender-antigravity/ # Google Antigravity
```

The Claude Code plugins each have a `.claude-plugin/plugin.json` manifest. The `stackone` plugin also has a manifest for each other host it supports. The Antigravity variant of Defender has its own `plugin.json` manifest and `hooks.json` configuration.

## Design Philosophy

These skills **teach workflows** while pointing to **live documentation** for details that change frequently:

- Step-by-step instructions for common tasks (not just API reference)
- Real user scenario examples with trigger → actions → result
- Error handling and troubleshooting for common failure modes
- `references/` directories for detailed lookup tables loaded on demand
- Agents fetch the latest docs, SDK READMEs, and API specs at runtime
- The canonical source of truth remains [docs.stackone.com](https://docs.stackone.com)

## Security checks

Every pull request runs two scans over the skills it changes, and a push to `main` runs them over all of them:

- **SkillSpector** (NVIDIA, pinned in `.github/skillspector/`): on a pull request it fails a changed skill that scores as high risk; on `main` it scans every skill and only reports. Run it locally with `SKILL_ROOTS=plugins scripts/scan-skills.sh changed origin/main`.
- **Skill text audit** (`scripts/audit_skill_text.py`) reads the instructions each skill gives the agent. Text that tells the agent to get a command past a safety classifier or permission prompt, a download run by a shell (piped, or through `bash -c "$(curl ...)"`), and a file it cannot read fail the check. A package run that downloads whatever version is newest (`npx x@latest`) and a `curl` that sends data to a host other than StackOne are warnings. Run it locally with `python3 -I scripts/audit_skill_text.py --catalog . --trusted-domain stackone.com --base origin/main`; `-I` keeps `scripts/` off Python's import path. The Antigravity Defender plugin is not in the Claude catalog, so CI also audits it by path.

`scripts/audit_skill_text.py` is a copy of the one in [StackOneHQ/powerful-plugins](https://github.com/StackOneHQ/powerful-plugins) at the commit in `scripts/audit_skill_text.pin`, and CI fails if the two differ. Change it there, then copy it here and update the pin. CI also checks that the pinned commit is on powerful-plugins `main`.

## Documentation Index

StackOne publishes a machine-readable documentation index at [`docs.stackone.com/llms.txt`](https://docs.stackone.com/llms.txt) — agents can fetch this to discover all available documentation pages.

CI checks every `docs.stackone.com` link in this README, the manifests and the plugins' Markdown against the live site and that index (`.github/scripts/check-docs-links.sh`), so a page that moves fails the build instead of reaching an agent as a stale URL.

## Resources

- [StackOne Documentation](https://docs.stackone.com)
- [StackOne Dashboard](https://app.stackone.com)
- [AI Playground](https://app.stackone.com/playground)
- [TypeScript SDK (`@stackone/ai`)](https://www.npmjs.com/package/@stackone/ai)
- [Python SDK (`stackone-ai`)](https://github.com/stackoneHQ/stackone-ai-python)
- [CLI (`@stackone/cli`)](https://www.npmjs.com/package/@stackone/cli)
- [Hub React Component (`@stackone/hub`)](https://www.npmjs.com/package/@stackone/hub)

## License

MIT
