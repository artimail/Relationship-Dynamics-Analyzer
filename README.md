# Relationship Dynamics Analyzer (RDA)

**Version 1.1.2 · Open-source research software · Windows 11 · Python 3.11**

**English** · [Русский](README.ru.md) · [Українська](README.uk.md)

Relationship Dynamics Analyzer is a local-first research application for exploring how communication between two people changes over time. It processes **Telegram Desktop HTML exports**, reconstructs conversations, groups messages into episodes, and connects observations to source messages. Optional language-model analysis runs through a **local Ollama server**.

RDA is intended to support careful review of communication patterns, **not** to diagnose people, determine guilt, or establish someone's hidden intentions. Model interpretations can be wrong; evidence and context must be checked by a human.

## Demo with synthetic data

Both screenshots show the same fictional conversation of 15 messages grouped into 7 episodes. Select an image to view it at full size.

**Light theme**

[![RDA — Light theme](docs/screenshots/01-dashboard-light.png)](docs/screenshots/01-dashboard-light.png)

**Dark theme**

[![RDA — Dark theme](docs/screenshots/02-dashboard-dark.png)](docs/screenshots/02-dashboard-dark.png)

## What RDA can do

- **Import Telegram HTML:** process a two-person conversation, normalize messages, handle replies and track forwarded material.
- **Reconstruct a timeline:** segment conversations into episodes and examine changes across weeks or months.
- **Review attribution:** distinguish the person forwarding a message from its original author; inspect uncertain sender mappings.
- **Analyze locally (optional):** run structured analysis with a locally hosted Ollama model, validate responses and retain checkpoints for interrupted sessions.
- **Inspect results:** use a browser dashboard bound to `127.0.0.1` with a temporary access link.
- **Generate reports:** create local reports and research-oriented exports with source references, limitations and manual review safeguards.
- **Test without private data:** use a built-in, entirely fictional 15-message dataset. No model is required for importing, segmentation or browsing this demo.

The project does not include Telegram conversations, real research datasets, model weights, a packaged Windows installer or a preconfigured private installation.

## Requirements

- Windows 11 (64-bit), CPython **3.11** with `venv` and `pip`.
- PowerShell and access to Python packages for installation (or verified offline wheels).
- **Optional for AI analysis:** a separately installed Ollama service and a compatible local model (the example configuration specifies `qwen3:8b`).

## Quick start: fictional demonstration

Open PowerShell in a fresh checkout of this repository:

```powershell
py -3.11 -m venv .venv
$py = '.\.venv\Scripts\python.exe'
& $py -m pip install -r requirements-lock-win311.txt
& $py -m pip check

& $py rda.py --config web.demo.yaml synthetic
& $py rda.py --config web.demo.yaml import
& $py rda.py --config web.demo.yaml segment
& $py rda.py --config web.demo.yaml status
```

The fictional export contains **15 messages from two participants**. To inspect the results in the browser:

```powershell
& $py web_launcher.py
```

The dashboard normally opens automatically at `127.0.0.1:8766`. The launch URL contains a temporary access secret: **do not share it**. Stop the web server before using the command-line interface against the same database. Closing the browser tab alone may not stop the server.

## Optional local AI analysis

Install and configure Ollama separately, download a compatible model yourself and verify that the intended local service is running. The demo configuration names `qwen3:8b`; it is **not** included in this repository.

```powershell
& $py rda.py --config web.demo.yaml doctor
& $py rda.py --config web.demo.yaml analyze --minutes 15
& $py rda.py --config web.demo.yaml resume --minutes 15
& $py rda.py --config web.demo.yaml report
```

The default Ollama endpoint is local loopback port `11434`. The `RDA_OLLAMA_PORT` environment variable selects a different local port. `resume` continues an unfinished analysis; a model run is never required to inspect the fictional import. Check the model identity, service owner and logging configuration before sending any sensitive material.

## Run the tests

```powershell
$env:PATH = "$(Resolve-Path .\.venv\Scripts);$env:PATH"
$env:RDA_LIVE_TEST = '0'
& $py -B -m unittest discover -s tests -t .
```

Tests cover imports, segmentation, attribution, interrupted work, web access controls, privacy and export validation. Live Ollama testing is opt-in and should only use synthetic data. A passing test suite does **not** establish psychological validity.

## How the system works

| Stage | Main components | Purpose |
| --- | --- | --- |
| Input | `app/importers` | Parse Telegram HTML, normalize records and map participants |
| Storage | `app/database`, `app/scheduler` | Keep SQLite records, jobs and checkpoints |
| Segmentation | `app/segmentation` | Build episodes with time gaps and context limits |
| Interpretation | `app/analysis`, `app/llm`, `prompts` | Optional local model calls, structured validation and summaries |
| Review | `app/web`, `app/desktop` | Local dashboard and isolated-viewer support |
| Export | `app/reporting`, `app/privacy` | Reports, research packages and disclosure safeguards |

See [ARCHITECTURE.md](ARCHITECTURE.md) for trust boundaries and [WEB_UI.md](WEB_UI.md) for dashboard behavior.

## Working with real conversations: privacy first

**Get appropriate permission from the participants.** Real messages, SQLite databases, model inputs, reports and backups may contain identifiable or intimate information. Do not place them inside the repository or a cloud-synchronized folder.

The `private` mode is intended for a separately configured Windows processor account, restricted NTFS storage outside the checkout and a dedicated local model service. **It is not activated merely by changing `mode` in YAML.** Follow [INSTALL_WINDOWS.md](INSTALL_WINDOWS.md) and [RDA_1_1_INSTALL.md](RDA_1_1_INSTALL.md), verify permissions and test with fictional data before any real import.

Do not publish messages, database files, launch URLs or private reports in GitHub issues. Exported research packages can still be re-identified even after names are replaced; manual review is essential. Read [PRIVACY.md](PRIVACY.md).

## Research limitations

RDA analyzes **recorded text**, not the complete relationship. Calls, in-person interactions, deleted messages, sarcasm, missing context, inaccurate attribution and model hallucinations can distort results. Episode boundaries are analytical conveniences, not proof of psychological events. An additional check by the same model is not an independent expert assessment.

Outputs are **hypotheses and observations**, not clinical diagnoses, legal findings or verified statements about a person's motives. Do not treat frequency counts or model confidence as proof of causation. Human review and an explicit methodology are necessary for research use.

## Documentation

- [Windows installation and isolated setup](INSTALL_WINDOWS.md)
- [Architecture and data flow](ARCHITECTURE.md)
- [Local web interface](WEB_UI.md)
- [Privacy, export risks and limitations](PRIVACY.md)
- [Isolated desktop viewer](RDA_1_1_INSTALL.md)
- [Dependency licensing](DEPENDENCIES.md)

## Release and license

This repository publishes the **source release v1.1.2**. The [GitHub release](https://github.com/artimail/Relationship-Dynamics-Analyzer/releases/tag/v1.1.2) has no additional binary assets; GitHub provides source archives.

Original source code, documentation, prompts and interface assets are distributed under the [Apache License 2.0](LICENSE), copyright 2026 Relationship Dynamics Analyzer contributors. Third-party libraries, Ollama and model weights retain their own licenses; see [DEPENDENCIES.md](DEPENDENCIES.md).
