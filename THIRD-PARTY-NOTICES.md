# Third-party software and licences

dethrottled's own code is under the [MIT license](LICENSE). It runs on top of
other people's software, and some of that software is under copyleft licences
that carry obligations of their own. This page lists those components, says
where each one runs, and gives the attributions their licences ask for.

It is a summary to help you comply, not legal advice. The licence that ships
with each component is the one that applies.

## Attribution

Ad and tracker blocking uses the [HaGeZi DNS blocklists](https://github.com/hagezi/dns-blocklists),
published under GPL-3.0. See [ad blocking](docs/ADBLOCK.md#attribution-and-license).

PDF reading uses [PDFium](https://pdfium.googlesource.com/pdfium/) through
[pypdfium2](https://github.com/pypdfium2-team/pypdfium2). Portions of this
software are copyright © The FreeType Project (www.freetype.org). All rights
reserved. The pypdfium2 wheel carries the licence of every library built into
it (FreeType, HarfBuzz, ICU, libjpeg-turbo, libpng, libtiff, LittleCMS,
OpenJPEG, zlib and others) in its `BUILD_LICENSES` folder.

## Browsers

**AMD64: Google Chrome, built on your machine.** Since 1.9.0 the AMD64 browser
worker image runs Google Chrome, which is proprietary software under the
[Google Chrome Terms of Service](https://www.google.com/chrome/terms/). It is
not part of this repository or the Python package: the image build downloads it
from Google (`patchright install chrome`). Building and running the image for
yourself is ordinary use of Chrome. Redistributing a built image redistributes
Chrome, which those terms govern, so the AMD64 browser image is never published:
`stack up` and `docker compose up` build it where it runs. To build one you may
pass on, use `--build-arg DNB_BROWSER=chromium`. Chrome's Debian package brings
its own system dependencies (GTK, systemd and D-Bus libraries, Perl and others),
each under its Debian licence and installed unmodified.

**ARM64, and any image that may be published: Debian's Chromium.** Since 1.14.0
the browser image uses Debian's open-source `chromium` package (BSD-3-Clause,
with the licences of its bundled third-party code), installed from Debian like
every other system package, with its source published beside the images.

**A correction.** The ARM64 browser images published for 1.12.0 to 1.13.3 did not
contain open-source Chromium, as this page then said. Patchright's "chromium"
download had become Google's *Chrome for Testing* build, which includes Google's
proprietary Widevine module; Widevine's licence forbids distributing it without
an agreement with Google, and Chrome for Testing is Google's software under
Google's terms. Those images should not have been published. Since 1.14.0 no
image installs Patchright's browser download, and the release refuses to tag
any image that holds Google Chrome, Chrome for Testing, Widevine, or a library
bundled inside a Python wheel that nobody has reviewed
(`scripts/collect_sources.py`, also run by CI on both architectures).

Crawl4AI is no longer used. Until 1.8.11 the browser worker ran its markdown
generator (Apache-2.0, with an attribution requirement) and the optional PDF
worker ran on its image; both are gone, along with 73 Python packages that came
with it.

## How dethrottled is distributed

- **The Python package** on PyPI contains only dethrottled's own MIT code. Its
  required dependencies are all permissive (MIT, BSD, Apache-2.0 or PSF), plus
  certifi (MPL-2.0) and tld (MPL-1.1, GPL-2.0-only or LGPL-2.1-or-later, at your
  choice).
  Optional extras add the packages listed below.
- **Prebuilt Docker images are published on GHCR** for each release since
  1.12.0, by the `images` job in `.github/workflows/release.yml`:
  `ghcr.io/halonyx-io/dethrottled-{api,tor,formats,media,adapters}` for AMD64
  and ARM64, and `dethrottled-dnb` (the browser worker, with Debian's Chromium)
  for ARM64 only. `docker compose up` and `dethrottled stack up` pull these and
  build any image they cannot pull from the sources in the checkout or package;
  on AMD64 that always includes the browser image, built locally with Chrome.
  SearXNG is pulled from its own upstream image (`searxng/searxng`), pinned by
  digest; dethrottled does not republish it.
- **What the published images contain.** Besides dethrottled's own code, each
  one is built from upstream packages (Debian or Alpine system packages, PyPI
  wheels, Tesseract data and the corpus model weights in the API image),
  installed unmodified, and each component keeps its own licence. The copyleft
  ones are listed below.
- **Their corresponding source is published beside them.** Since 1.14.0 each
  release publishes `ghcr.io/halonyx-io/dethrottled-sources:<version>`: the
  source package of every Debian and Alpine package in every published image,
  and the source distribution of every Python package whose licence is not
  plainly permissive, each checked against its archive's own hashes, with
  `SOURCES.json` naming every file, its SHA-256 and the images that need it.
  The images are tagged only after it is published. Download it with
  [ORAS](https://oras.land/): `oras pull ghcr.io/halonyx-io/dethrottled-sources:<version> -o sources/`
  (about 2.7 GB for 1.14.0). Native code inside Python wheels is reviewed
  library by library (`VENDORED` in `scripts/collect_sources.py`); the copyleft
  builds that wheels used to carry were replaced in 1.14.0 by Debian's (see the
  speech worker below). If you mirror or push images yourself, you redistribute
  every component in them and take on its obligations. `--build` builds every
  image from source on your own machine instead.

## Copyleft components

| Component | Licence | Where it runs | Used for |
|---|---|---|---|
| [SearXNG](https://github.com/searxng/searxng) | AGPL-3.0 | Its own unmodified upstream container | Supplementary search engines |
| antiword, catdoc (`catppt`) | GPL-2.0 | API image, run as separate programs | Legacy `.doc` and `.ppt` |
| OpenJDK runtime | GPL-2.0 with the Classpath Exception | Format worker | Runs [Apache Tika](https://tika.apache.org/) (Apache-2.0) |
| FFmpeg (Debian's `libav*` libraries, used by [PyAV](https://github.com/PyAV-Org/PyAV)) | LGPL-2.1-or-later; Debian builds it with the GPL x264 and x265 codecs, so the libraries are GPL-2.0-or-later | Media worker, unmodified Debian packages | Decoding audio and video for speech-to-text. Until 1.13.3 PyAV's wheel bundled its own FFmpeg, x264 and x265 builds; since 1.14.0 PyAV is built against Debian's, whose source is in `dethrottled-sources` |
| HaGeZi Multi PRO list | GPL-3.0 | Downloaded at runtime, not bundled | Ad and tracker blocking |
| nftables, libnftables, libnftnl; libmnl | GPL-2.0-or-later; LGPL-2.1 | Browser worker, run as a separate program and its system libraries, unmodified | The egress firewall (1.9.0) |
| certifi, tqdm | MPL-2.0 (tqdm also MIT) | Several images | CA bundle, progress bars |
| tld | MPL-1.1, GPL-2.0-only or LGPL-2.1-or-later, at your choice | API image | Domain parsing |

odfpy is offered under Apache-2.0, GPL or LGPL; dethrottled uses it under
Apache-2.0.

### No AGPL code in the API process

Since 1.12.0 nothing under the AGPL is imported into dethrottled's own
process. PDF reading moved from PyMuPDF (AGPL-3.0) to PDFium (BSD-3-Clause and
Apache-2.0), and EPUB reading from EbookLib (AGPL-3.0-or-later) to the Python
standard library. `pip install dethrottled[documents]` and the API image are
MIT code on permissive dependencies, apart from the separate programs and the
MPL packages listed above.

SearXNG runs as its own unmodified container and is reached over HTTP; it is not
combined with dethrottled's code. Its AGPL source obligation applies if you
modify SearXNG itself.

## Everything else

The remaining Python packages in every image use permissive licences: MIT,
BSD, Apache-2.0, ISC, PSF or similar. The 1.14.0 API, browser, format, speech
and adapter images were inventoried on 21 December 2026 with
`scripts/license_inventory.py`: 196 package entries, 103 distinct packages. The
only ones not plainly permissive are certifi, tqdm, tld and odfpy, each listed
above; PyMuPDF, EbookLib, Docling and Crawl4AI are absent. The `tor` image has
no Python packages. (Earlier audits: the 1.9.0 images on 18 November 2026 and
the 1.9.6 images on 25 November 2026, which also included the since-removed
layout image.) Since 1.14.0 every release repeats this for each published
image, system packages and wheel-bundled libraries included, before it tags
anything (`scripts/collect_sources.py`). Notable ones:

| Component | Licence | Used for |
|---|---|---|
| Patchright | Apache-2.0 | Drives the browser |
| Chromium (Debian's `chromium` package) | BSD-3-Clause with bundled third-party licences | The browser on ARM64 (and with `DNB_BROWSER=chromium`) |
| dnspython | ISC | The browser worker's DNS filter |
| aiohttp | Apache-2.0 and MIT | The browser worker's navigation guard |
| trafilatura, htmldate, courlan, Resiliparse, selectolax | Apache-2.0 or MIT | HTML extraction |
| pypdfium2 and PDFium | Apache-2.0 or BSD-3-Clause; PDFium BSD-3-Clause, with permissive bundled libraries (see Attribution) | PDF text, reading order, tables and page images (1.12.0) |
| curl_cffi | MIT | Search and TLS impersonation |
| Tor (C `tor`, Alpine package) | BSD-3-Clause | The `tor` service: the last search fallback, reaching DuckDuckGo's and Brave's onion services |
| netcat-openbsd | BSD-3-Clause | The `tor` service's health check |
| Tesseract and its trained data | Apache-2.0 | OCR |
| faster-whisper, CTranslate2, ONNX Runtime | MIT | Speech-to-text and local models |
| Apache Tika | Apache-2.0 | Optional extra document formats |

### Model weights

| Model | Licence | Used for |
|---|---|---|
| [all-MiniLM-L6-v2](https://huggingface.co/sentence-transformers/all-MiniLM-L6-v2) | Apache-2.0 | Corpus embeddings |
| [multilingual-e5-small](https://huggingface.co/intfloat/multilingual-e5-small) | MIT | Multilingual corpus embeddings; the API image carries it quantized to int8 by `scripts/quantize_e5.py` at build time (the build-only `onnx` package, Apache-2.0, is not in the image) |
| [ettin-reranker-68m-v1](https://huggingface.co/cross-encoder/ettin-reranker-68m-v1) | Apache-2.0 | Search reranking |
| [faster-whisper-small](https://huggingface.co/Systran/faster-whisper-small) | MIT | Speech-to-text |

## Checking it yourself

Licences change between releases. To list the Python packages in your own
images and flag anything that is not plainly permissive:

```sh
python3 scripts/license_inventory.py $(docker compose config --images | grep dethrottled-)
```

It does not cover system packages, browsers or model weights. For those, and
the refusals a release applies, run the release's own check on any image:

```sh
python3 scripts/collect_sources.py inventory ghcr.io/halonyx-io/dethrottled-api:<version> --out inventory.json
```

It lists every Debian and Alpine source package, Python distribution and
wheel-bundled library in the image, and exits non-zero if the image holds a
Google browser, Widevine or an unreviewed bundled library. Model weights are
checked by hand and recorded above.
