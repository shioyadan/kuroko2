# Development

For downloads and usage, see the [English](../README.md) or [Japanese](../README.ja.md) guide.

## Build and run

Use Node.js 22.12 or newer, npm and GNU Make. On Windows, run the commands in WSL.

```sh
npm ci
make production
```

Open `dist-web/index.html` to use the standalone build. For live reload during
development, run `make serve` and open http://127.0.0.1:8080/.

To test Overleaf, run `./kuroko2.sh` after building and open the URL it prints.
The launcher needs Python 3 and Git configured for Overleaf. Set `KUROKO_PORT`
to change the starting port (30080) or `KUROKO_DEBUG=1` to log Git commands.

## Tests

On Ubuntu, install Chromium and the test fonts once, then run the full checks.

```sh
npx playwright-core install --with-deps chromium
sudo apt-get install -y fonts-dejavu-core fonts-ipaexfont-gothic
make check
```

For a quicker check, run `make typecheck` or `make test`. Overleaf tests use
local Git repositories and fixtures. Test native PowerPoint paste and file
dialogs manually on the target OS.

## Packaging and deployment

`make release-archive` runs the checks and creates `dist-release/kuroko-v<version>.tar.gz`.
Use `make archive` to package an existing build. The archive includes a standalone
`kuroko2.sh` with the Python server embedded.

The [Pages workflow](https://github.com/shioyadan/kuroko2/blob/master/.github/workflows/pages.yml)
publishes the web app and `kuroko-latest.tar.gz` on pushes to `master` or manual runs.
To update an extracted copy, stop the launcher and run `./kuroko2.sh --update`.

## Source layout

- `src/app.tsx` and `src/components/` contain the React UI. `src/store.ts` coordinates conversion and saving.
- `src/core/` handles SVG input, fonts, PDF conversion (krilla-svg), preview (PDFium) and figure matching.
- `src/overleaf.ts` connects the UI to the local Git server in `kuroko2_server.py`.

After changing bundled dependencies, regenerate license notices with
`python3 tools/generate_licenses.py` (Python 3.11+).
