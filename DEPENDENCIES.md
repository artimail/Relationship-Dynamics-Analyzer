# Dependency review

RDA 1.1.2 is distributed as source under the [Apache License, Version 2.0](LICENSE). The following inventory comes from the metadata and license files of the 19 distributions matching requirements-lock-win311.txt. These packages are installed separately and retain their own licenses.

| Declared terms | Distributions |
| --- | --- |
| MIT | annotated-doc 0.0.4, annotated-types 0.7.0, anyio 4.14.2, fastapi 0.139.1, h11 0.16.0, pydantic 2.12.5, pydantic-core 2.41.5, PyYAML 6.0.3, typing-inspection 0.4.2 |
| MIT-0 | cffi 2.1.0 |
| BSD-3-Clause | click 8.4.2, colorama 0.4.6, idna 3.13, pycparser 3.0, starlette 1.3.1, uvicorn 0.51.0 |
| Apache-2.0 OR BSD-3-Clause | cryptography 49.0.0 |
| Apache-2.0 | tzdata 2026.3 |
| PSF-2.0 | typing-extensions 4.15.0 |

The source tree includes no copies of these packages, Python, Ollama or model weights. No third-party NOTICE file was identified for redistribution with this source release. The [ASF third-party policy](https://www.apache.org/legal/resolved.html) provides a reference for permissive licenses.

Before redistributing a binary, review its exact contents, including native libraries, the Python runtime, license texts and notices. Preserve applicable attributions and modification notices under the [Apache license](https://www.apache.org/licenses/LICENSE-2.0) and any other applicable terms, including the [PSF license](https://docs.python.org/3/license.html). Review Ollama and each model separately if packaging them. This review covers neither model terms nor a bundled runtime.
