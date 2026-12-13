# agent-skills

> A collection of agent skills and plugins.

## Plugins

- [Agent Foreman](plugins/agent-foreman/README.md) coordinates coding agents
  using your project's tools and workflow. Its README covers installation
  and first use in Codex, Claude Code, and Antigravity.

This repository is also a Claude Code plugin marketplace.

## Development

Requires Python 3.11+.

```bash
python3 -m unittest discover -s tests
claude plugin validate .
claude plugin validate --strict plugins/agent-foreman
```

## License

MIT. See [LICENSE](LICENSE).
