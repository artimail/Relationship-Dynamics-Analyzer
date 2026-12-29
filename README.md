# Relationship Dynamics Analyzer

[Русская версия](README.ru.md) · Source release 1.1.2 · Windows 11 / Python 3.11

RDA turns a two-person Telegram Desktop HTML export into a timeline of conversations. It groups messages into episodes, tracks forwarded material and links observations back to evidence. Optional analysis uses a local Ollama model. Review the evidence before drawing conclusions. Missing context and incorrect speaker attribution can change the interpretation.

## Try a fictional conversation

From a fresh checkout, open PowerShell in the project directory. The first two commands set up a local environment and install the pinned packages. The demo works without a model.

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

Expect 15 fictional messages from two participants. Run `& $py web_launcher.py` to inspect them in the local dashboard. Keep the launch link private. Shut down the server before returning to the CLI.

For optional analysis, configure a local model in web.demo.yaml and check it with `& $py rda.py --config web.demo.yaml doctor`. The default Ollama endpoint is loopback port 11434. Set RDA_OLLAMA_PORT for a separate local service. The release contains no model weights or installers.

## Test without a live model

```powershell
$env:PATH = "$(Resolve-Path .\.venv\Scripts);$env:PATH"
$env:RDA_LIVE_TEST = '0'
& $py -B -m unittest discover -s tests -t .
```

The live Ollama test is opt-in. Tests cover synthetic imports, attribution, recovery, browser access controls and export validation.

## Privacy and scope

Obtain permission before processing a conversation. Use a separate Windows account, restricted storage outside the checkout and a dedicated local model service for private data. The local database, model input and reports can contain identifiable text. Review all exports before sharing. Do not include messages, launch links or reports in issues.

Detailed guides in Russian cover [Windows setup](INSTALL_WINDOWS.md), [architecture](ARCHITECTURE.md), [privacy and limitations](PRIVACY.md), [the dashboard](WEB_UI.md) and [isolated viewing](RDA_1_1_INSTALL.md).

## License

Copyright 2026 Relationship Dynamics Analyzer contributors.

The original source code, documentation, prompts and interface assets are licensed under the [Apache License, Version 2.0](LICENSE). Separately installed [dependencies](DEPENDENCIES.md), model runtimes and model weights retain their own licenses.
