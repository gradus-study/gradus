<!-- Modified by the Gradus project, 2026. -->
# Third-party notices

## DeepTutor

- Project: [HKUDS/DeepTutor](https://github.com/HKUDS/DeepTutor)
- Version: `v1.7.1`
- License: Apache-2.0, see [LICENSE-APACHE](LICENSE-APACHE)
- Copyright: Copyright 2025 Data Intelligence Lab, The University of Hong Kong

Gradus is built on DeepTutor. Each DeepTutor file that Gradus changed says so in one line near its
top. The files below cannot hold that line.

<!-- Written by scripts/licence_notices.py: begin -->

Changed since DeepTutor (tag `upstream/deeptutor-v1.7.1`), without a notice in the file itself:

GitHub copies the file into every pull request.

- `.github/pull_request_template.md`

JSON has no comments.

- `deeptutor/modules/manifests/calendar.json`
- `deeptutor/modules/manifests/co-writer.json`
- `deeptutor/modules/manifests/core.json`
- `deeptutor/modules/manifests/knowledge.json`
- `deeptutor/modules/manifests/mastery.json`
- `deeptutor/modules/manifests/parsing.json`
- `deeptutor/modules/manifests/providers.json`
- `deeptutor/modules/manifests/questions.json`
- `deeptutor/modules/manifests/research.json`
- `deeptutor/modules/manifests/server.json`
- `packages/chat-engine/package.json`
- `tests/fixtures/ci_model_catalog.json`
- `web/contracts/schema/openapi.json`
- `web/contracts/schema/turn-protocol.json`
- `web/locales/en/app.json`
- `web/locales/en/common.json`
- `web/locales/ja/app.json`
- `web/locales/ja/common.json`
- `web/locales/zh/app.json`
- `web/locales/zh/common.json`
- `web/package-lock.json`
- `web/package.json`
- `web/tsconfig.json`

The file is given to the model as it is, so a comment would become part of the instructions.

- `deeptutor/skills/builtin/pdf/SKILL.md`

The format has no comments.

- `scripts/hooks/pre-commit`
- `web/public/brand/apple-touch-icon.png`

<!-- Written by scripts/licence_notices.py: end -->

## pypdfium2

- Project: [pypdfium2](https://github.com/pypdfium2-team/pypdfium2)
- Version: `5.15.2`
- License: Apache-2.0 OR BSD-3-Clause
- Copyright: Copyright (c) 2026 geisserml; Copyright 2014 The PDFium Authors

Gradus uses pypdfium2 for PDF text extraction, document information, and
page rendering. Its wheels bundle PDFium binaries, licensed under BSD-3-Clause,
and third-party components. The binding license texts and bundled component
notices ship unchanged in the distribution's `licenses/LICENSES/` and
`licenses/BUILD_LICENSES/` directories.

## PDFium

- Project: [PDFium](https://pdfium.googlesource.com/pdfium/)
- License: BSD-3-Clause

pypdfium2 bundles PDFium binaries, which are distributed under the BSD
3-Clause license.

## pikepdf

- Project: [pikepdf](https://github.com/pikepdf/pikepdf)
- Version: `10.18.4`
- License: MPL-2.0
- Copyright: Copyright (c) 2018 James R. Barlow

Gradus uses pikepdf for PDF page splitting, image extraction, and
annotations. pikepdf is distributed under the Mozilla Public License 2.0.

## qpdf

- Project: [qpdf](https://github.com/qpdf/qpdf)
- License: Apache-2.0

pikepdf uses qpdf for PDF operations; qpdf is distributed under the
Apache-2.0 license.

## CSSwitch

- Project: [SuperJJ007/CSSwitch](https://github.com/SuperJJ007/CSSwitch)
- Source commit: `4e0af6ba7909dca22f1257b168172ecbe4af4836`
- License: MIT
- Copyright: Copyright (c) 2026 shanjunjie
- Adapted concepts: PKCE loopback login, auth generations, atomic credential updates, model-catalog cache invalidation, and redacted operation states.

DeepTutor's Codex OAuth support draws on the design concepts listed above and
implements them independently against DeepTutor's own settings directory, model
catalog, and provider lifecycle. The MIT license text from that source commit
follows:

```text
MIT License

Copyright (c) 2026 shanjunjie

Permission is hereby granted, free of charge, to any person obtaining a copy
of this software and associated documentation files (the "Software"), to deal
in the Software without restriction, including without limitation the rights
to use, copy, modify, merge, publish, distribute, sublicense, and/or sell
copies of the Software, and to permit persons to whom the Software is
furnished to do so, subject to the following conditions:

The above copyright notice and this permission notice shall be included in all
copies or substantial portions of the Software.

THE SOFTWARE IS PROVIDED "AS IS", WITHOUT WARRANTY OF ANY KIND, EXPRESS OR
IMPLIED, INCLUDING BUT NOT LIMITED TO THE WARRANTIES OF MERCHANTABILITY,
FITNESS FOR A PARTICULAR PURPOSE AND NONINFRINGEMENT. IN NO EVENT SHALL THE
AUTHORS OR COPYRIGHT HOLDERS BE LIABLE FOR ANY CLAIM, DAMAGES OR OTHER
LIABILITY, WHETHER IN AN ACTION OF CONTRACT, TORT OR OTHERWISE, ARISING FROM,
OUT OF OR IN CONNECTION WITH THE SOFTWARE OR THE USE OR OTHER DEALINGS IN THE
SOFTWARE.
```

## Hermes Agent

- Project: [NousResearch/hermes-agent](https://github.com/NousResearch/hermes-agent)
- Source commit: `7d6db4efb885856078e4d19f804035226df81e0d`
- License: MIT
- Copyright: Copyright (c) 2025 Nous Research
- Adapted concepts: Feishu/Lark device-code bot registration and the WeCom AI
  Bot QR creation flow, including their retry and terminal-error semantics.

DeepTutor implements these protocols with its own async HTTP service, in-memory
session model, partner configuration merge, and Web administration interface.
The MIT license text from that source commit follows:

```text
MIT License

Copyright (c) 2025 Nous Research

Permission is hereby granted, free of charge, to any person obtaining a copy
of this software and associated documentation files (the "Software"), to deal
in the Software without restriction, including without limitation the rights
to use, copy, modify, merge, publish, distribute, sublicense, and/or sell
copies of the Software, and to permit persons to whom the Software is
furnished to do so, subject to the following conditions:

The above copyright notice and this permission notice shall be included in all
copies or substantial portions of the Software.

THE SOFTWARE IS PROVIDED "AS IS", WITHOUT WARRANTY OF ANY KIND, EXPRESS OR
IMPLIED, INCLUDING BUT NOT LIMITED TO THE WARRANTIES OF MERCHANTABILITY,
FITNESS FOR A PARTICULAR PURPOSE AND NONINFRINGEMENT. IN NO EVENT SHALL THE
AUTHORS OR COPYRIGHT HOLDERS BE LIABLE FOR ANY CLAIM, DAMAGES OR OTHER
LIABILITY, WHETHER IN AN ACTION OF CONTRACT, TORT OR OTHERWISE, ARISING FROM,
OUT OF OR IN CONNECTION WITH THE SOFTWARE OR THE USE OR OTHER DEALINGS IN THE
SOFTWARE.
```

## thinking-orbs

- Project: [Jakubantalik/Libraries](https://github.com/Jakubantalik/Libraries) (`packages/thinking-orbs`)
- Source commit: `3862ffa345217443b63696a8c331a0664eea4b04`
- License: MIT
- Copyright: Copyright (c) 2026 Jakub Antalik
- Vendored files: `web/vendor/thinking-orbs/`

DeepTutor vendors this package's source rather than depending on the published
`thinking-orbs` npm package, so the dotted thought-orbs can take the host row's
`currentColor` instead of a flat greyscale ramp. Those local changes are listed at the top of
`web/vendor/thinking-orbs/index.ts` and marked at each site. Everything else is
upstream's, unmodified. The MIT license text from that source commit follows:

```text
MIT License

Copyright (c) 2026 Jakub Antalik

Permission is hereby granted, free of charge, to any person obtaining a copy
of this software and associated documentation files (the "Software"), to deal
in the Software without restriction, including without limitation the rights
to use, copy, modify, merge, publish, distribute, sublicense, and/or sell
copies of the Software, and to permit persons to whom the Software is
furnished to do so, subject to the following conditions:

The above copyright notice and this permission notice shall be included in all
copies or substantial portions of the Software.

THE SOFTWARE IS PROVIDED "AS IS", WITHOUT WARRANTY OF ANY KIND, EXPRESS OR
IMPLIED, INCLUDING BUT NOT LIMITED TO THE WARRANTIES OF MERCHANTABILITY,
FITNESS FOR A PARTICULAR PURPOSE AND NONINFRINGEMENT. IN NO EVENT SHALL THE
AUTHORS OR COPYRIGHT HOLDERS BE LIABLE FOR ANY CLAIM, DAMAGES OR OTHER
LIABILITY, WHETHER IN AN ACTION OF CONTRACT, TORT OR OTHERWISE, ARISING FROM,
OUT OF OR IN CONNECTION WITH THE SOFTWARE OR THE USE OR OTHER DEALINGS IN THE
SOFTWARE.
```

## codemirror-live-markdown

- Project: [blueberrycongee/codemirror-live-markdown](https://github.com/blueberrycongee/codemirror-live-markdown)
- Version: `0.5.1-alpha.1` (installed from npm, not vendored)
- License: MIT
- Copyright: Copyright (c) 2026 codemirror-obsidian-mode contributors

The Markdown editor uses this package for its Obsidian-style live preview and
KaTeX rendering helpers. The dependency and its license text ship unchanged in
`node_modules`; the editor's own overrides live in `web/lib/editor/`.

## obsidian-latex-suite

- Project: [artisticat1/obsidian-latex-suite](https://github.com/artisticat1/obsidian-latex-suite)
- Source commit: `734110a4cee5ced5d253395ff2e31703a608eb21` (v1.14.5)
- License: MIT
- Copyright: Copyright (c) 2022 artisticat1
- Ported files: `web/lib/editor/latexSuite/`

The Markdown editor's LaTeX snippets (`sr` → `^{2}`, `//` → `\frac{}{}`),
autofraction, tabstop jumping and tabout are a port of this plugin. The port
targets CodeMirror 6 and our own remark-math-compatible math ranges instead of
Obsidian's API and syntax tree, and runs no user-supplied JavaScript: snippet
replacements are static templates. Each ported file names the upstream path it
comes from and lists its local changes at the top. The MIT license text from
that source commit follows:

```text
MIT License

Copyright (c) 2022 artisticat1

Permission is hereby granted, free of charge, to any person obtaining a copy
of this software and associated documentation files (the "Software"), to deal
in the Software without restriction, including without limitation the rights
to use, copy, modify, merge, publish, distribute, sublicense, and/or sell
copies of the Software, and to permit persons to whom the Software is
furnished to do so, subject to the following conditions:

The above copyright notice and this permission notice shall be included in all
copies or substantial portions of the Software.

THE SOFTWARE IS PROVIDED "AS IS", WITHOUT WARRANTY OF ANY KIND, EXPRESS OR
IMPLIED, INCLUDING BUT NOT LIMITED TO THE WARRANTIES OF MERCHANTABILITY,
FITNESS FOR A PARTICULAR PURPOSE AND NONINFRINGEMENT. IN NO EVENT SHALL THE
AUTHORS OR COPYRIGHT HOLDERS BE LIABLE FOR ANY CLAIM, DAMAGES OR OTHER
LIABILITY, WHETHER IN AN ACTION OF CONTRACT, TORT OR OTHERWISE, ARISING FROM,
OUT OF OR IN CONNECTION WITH THE SOFTWARE OR THE USE OR OTHER DEALINGS IN THE
SOFTWARE.
```

## Web fonts

The web app self-hosts these fonts from pinned [Fontsource](https://fontsource.org)
packages (Fontsource's CSS is MIT; the font files are under the SIL Open Font
License 1.1). The woff2 files are served unmodified; `web/scripts/build-cjk-font-css.mjs`
only rewrites the CSS `unicode-range` of the CJK faces.

| Font | Package | Copyright |
|---|---|---|
| Inter | `@fontsource-variable/inter` 5.3.0 | Copyright 2016 The Inter Project Authors (https://github.com/rsms/inter) |
| Noto Sans SC | `@fontsource-variable/noto-sans-sc` 5.3.1 | Copyright 2014-2021 Adobe (http://www.adobe.com/), with Reserved Font Name 'Source' |
| Source Serif 4 | `@fontsource-variable/source-serif-4` 5.3.1 | Copyright 2014-2023 Adobe (http://www.adobe.com/), with Reserved Font Name 'Source' |
| Noto Serif SC | `@fontsource-variable/noto-serif-sc` 5.3.1 | Copyright 2017-2022 Adobe (http://www.adobe.com/), with Reserved Font Name 'Source' |

The @font-face CSS (copied into `web/app/themes/fonts/` by that script, and
imported from the packages for Inter and Source Serif 4) comes from
[fontsource/fontsource](https://github.com/fontsource/fontsource) under the MIT
license:

```text
MIT License

Copyright (c) 2024 Ayuhito

Permission is hereby granted, free of charge, to any person obtaining a copy
of this software and associated documentation files (the "Software"), to deal
in the Software without restriction, including without limitation the rights
to use, copy, modify, merge, publish, distribute, sublicense, and/or sell
copies of the Software, and to permit persons to whom the Software is
furnished to do so, subject to the following conditions:

The above copyright notice and this permission notice shall be included in all
copies or substantial portions of the Software.

THE SOFTWARE IS PROVIDED "AS IS", WITHOUT WARRANTY OF ANY KIND, EXPRESS OR
IMPLIED, INCLUDING BUT NOT LIMITED TO THE WARRANTIES OF MERCHANTABILITY,
FITNESS FOR A PARTICULAR PURPOSE AND NONINFRINGEMENT. IN NO EVENT SHALL THE
AUTHORS OR COPYRIGHT HOLDERS BE LIABLE FOR ANY CLAIM, DAMAGES OR OTHER
LIABILITY, WHETHER IN AN ACTION OF CONTRACT, TORT OR OTHERWISE, ARISING FROM,
OUT OF OR IN CONNECTION WITH THE SOFTWARE OR THE USE OR OTHER DEALINGS IN THE
SOFTWARE.
```

The SIL Open Font License 1.1 text, as shipped in each package's `LICENSE`, follows:

```text
This Font Software is licensed under the SIL Open Font License, Version 1.1.
This license is copied below, and is also available with a FAQ at:
http://scripts.sil.org/OFL


-----------------------------------------------------------
SIL OPEN FONT LICENSE Version 1.1 - 26 February 2007
-----------------------------------------------------------

PREAMBLE
The goals of the Open Font License (OFL) are to stimulate worldwide
development of collaborative font projects, to support the font creation
efforts of academic and linguistic communities, and to provide a free and
open framework in which fonts may be shared and improved in partnership
with others.

The OFL allows the licensed fonts to be used, studied, modified and
redistributed freely as long as they are not sold by themselves. The
fonts, including any derivative works, can be bundled, embedded,
redistributed and/or sold with any software provided that any reserved
names are not used by derivative works. The fonts and derivatives,
however, cannot be released under any other type of license. The
requirement for fonts to remain under this license does not apply
to any document created using the fonts or their derivatives.

DEFINITIONS
"Font Software" refers to the set of files released by the Copyright
Holder(s) under this license and clearly marked as such. This may
include source files, build scripts and documentation.

"Reserved Font Name" refers to any names specified as such after the
copyright statement(s).

"Original Version" refers to the collection of Font Software components as
distributed by the Copyright Holder(s).

"Modified Version" refers to any derivative made by adding to, deleting,
or substituting -- in part or in whole -- any of the components of the
Original Version, by changing formats or by porting the Font Software to a
new environment.

"Author" refers to any designer, engineer, programmer, technical
writer or other person who contributed to the Font Software.

PERMISSION & CONDITIONS
Permission is hereby granted, free of charge, to any person obtaining
a copy of the Font Software, to use, study, copy, merge, embed, modify,
redistribute, and sell modified and unmodified copies of the Font
Software, subject to the following conditions:

1) Neither the Font Software nor any of its individual components,
in Original or Modified Versions, may be sold by itself.

2) Original or Modified Versions of the Font Software may be bundled,
redistributed and/or sold with any software, provided that each copy
contains the above copyright notice and this license. These can be
included either as stand-alone text files, human-readable headers or
in the appropriate machine-readable metadata fields within text or
binary files as long as those fields can be easily viewed by the user.

3) No Modified Version of the Font Software may use the Reserved Font
Name(s) unless explicit written permission is granted by the corresponding
Copyright Holder. This restriction only applies to the primary font name as
presented to the users.

4) The name(s) of the Copyright Holder(s) or the Author(s) of the Font
Software shall not be used to promote, endorse or advertise any
Modified Version, except to acknowledge the contribution(s) of the
Copyright Holder(s) and the Author(s) or with their explicit written
permission.

5) The Font Software, modified or unmodified, in part or in whole,
must be distributed entirely under this license, and must not be
distributed under any other license. The requirement for fonts to
remain under this license does not apply to any document created
using the Font Software.

TERMINATION
This license becomes null and void if any of the above conditions are
not met.

DISCLAIMER
THE FONT SOFTWARE IS PROVIDED "AS IS", WITHOUT WARRANTY OF ANY KIND,
EXPRESS OR IMPLIED, INCLUDING BUT NOT LIMITED TO ANY WARRANTIES OF
MERCHANTABILITY, FITNESS FOR A PARTICULAR PURPOSE AND NONINFRINGEMENT
OF COPYRIGHT, PATENT, TRADEMARK, OR OTHER RIGHT. IN NO EVENT SHALL THE
COPYRIGHT HOLDER BE LIABLE FOR ANY CLAIM, DAMAGES OR OTHER LIABILITY,
INCLUDING ANY GENERAL, SPECIAL, INDIRECT, INCIDENTAL, OR CONSEQUENTIAL
DAMAGES, WHETHER IN AN ACTION OF CONTRACT, TORT OR OTHERWISE, ARISING
FROM, OUT OF THE USE OR INABILITY TO USE THE FONT SOFTWARE OR FROM
OTHER DEALINGS IN THE FONT SOFTWARE.
```

## Tokyo Night (syntax theme palette)

- Project: [enkia/tokyo-night-vscode-theme](https://github.com/enkia/tokyo-night-vscode-theme)
- License: MIT
- Copyright: Copyright (c) 2018-present Enkia
- Adapted material: the Tokyo Night Storm colour palette (background, foreground
  and token colours), re-implemented as an independent Prism style object for
  react-syntax-highlighter in `web/components/common/prism-tokyo-night-storm.ts`.

Only the palette values are drawn from that theme; the Prism style object is
written for this project and no upstream source file is vendored. The MIT
license text follows:

```text
MIT License

Copyright (c) 2018-present Enkia

Permission is hereby granted, free of charge, to any person obtaining a copy
of this software and associated documentation files (the "Software"), to deal
in the Software without restriction, including without limitation the rights
to use, copy, modify, merge, publish, distribute, sublicense, and/or sell
copies of the Software, and to permit persons to whom the Software is
furnished to do so, subject to the following conditions:

The above copyright notice and this permission notice shall be included in all
copies or substantial portions of the Software.

THE SOFTWARE IS PROVIDED "AS IS", WITHOUT WARRANTY OF ANY KIND, EXPRESS OR
IMPLIED, INCLUDING BUT NOT LIMITED TO THE WARRANTIES OF MERCHANTABILITY,
FITNESS FOR A PARTICULAR PURPOSE AND NONINFRINGEMENT. IN NO EVENT SHALL THE
AUTHORS OR COPYRIGHT HOLDERS BE LIABLE FOR ANY CLAIM, DAMAGES OR OTHER
LIABILITY, WHETHER IN AN ACTION OF CONTRACT, TORT OR OTHERWISE, ARISING FROM,
OUT OF OR IN CONNECTION WITH THE SOFTWARE OR THE USE OR OTHER DEALINGS IN THE
SOFTWARE.
```

## Icons

Product and company marks identify the services they stand for. The marks and their trademark rights
belong to their owners, and the MIT license of Gradus does not cover them.

- `web/public/provider-icons/`: the SVG files come from
  [LobeHub icons](https://github.com/lobehub/lobe-icons), MIT, Copyright (c) 2023 LobeHub, see
  `LICENSE.lobehub` in that directory. The exceptions are the llama.cpp logo below and the files that
  `sources.json` lists as official website assets, each with its address.
- `web/public/provider-icons/llama-cpp.svg`, `llama-cpp-dark.svg`: the llama.cpp logo, CC BY-NC 4.0. The
  owner also allows its use to identify the product. See `LICENSE.llama-brand` and
  `llama-BRAND-USAGE.txt` in that directory.
- `web/lib/brand-icons.generated.ts`: paths from [Simple Icons](https://github.com/simple-icons/simple-icons),
  CC0-1.0.
- `web/public/agent-icons/`: each project's own icon; its `README.md` names the source of each file.
- `web/public/knowledge-engine-icons/`: official marks and organization avatars; its `README.md` names the
  source of each file.

## SearXNG

- Project: [searxng/searxng](https://github.com/searxng/searxng)
- License: AGPL-3.0-or-later
- Adapted file: `deploy/tm-searxng/config/settings.yml`

The file is SearXNG's default `settings.yml` with other engines, limits and comments. It stays under
AGPL-3.0-or-later, not under the MIT license of Gradus; the license text is at
<https://www.gnu.org/licenses/agpl-3.0.txt>. The stack runs the unmodified `searxng/searxng` image.
