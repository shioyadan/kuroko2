# kuroko 2

English | [日本語](README.ja.md)

kuroko 2 saves figures and charts you create in PowerPoint or Excel as PDFs you can include in LaTeX documents.

- Getting started
    - [Web app](https://shioyadan.github.io/kuroko2/)
        - Open the link in your browser to get started. PDF conversion runs entirely in your browser without contacting external servers.
    - [Offline app](https://shioyadan.github.io/kuroko2/kuroko-latest.tar.gz)
        - Extract the archive and open `kuroko-latest/index.html`.
- Features
    - Shapes and text stay sharp as vectors. Effects such as shadows may be saved as images.
    - Uploading to Overleaf requires the offline app. Only the Overleaf feature uses the local server, which runs Git on your computer to transfer files.


## How to use

1. Open [kuroko 2](https://shioyadan.github.io/kuroko2/) in Chrome or Edge.
    - Firefox currently has clipboard limitations that can prevent pasting figures.
2. Select and copy a figure in PowerPoint or Excel.
3. Return to kuroko 2 and press Ctrl+V (⌘V on Mac), or click Paste Objects.
4. Check the PDF preview, then click Save PDF or press Ctrl+S (⌘S on Mac).
    - If fonts are missing, check the preview with substitute fonts or click Add fonts… to load the originals.


### Connecting to Overleaf

Launch the offline app with `kuroko2.sh` to upload generated PDFs to an Overleaf project or preview and download PDFs already in the project. This feature requires Python 3 and Git.

Run these commands in a terminal (WSL on Windows), then open the full URL printed by the script, including the part after `#`. Keep this URL private. It contains a key that changes each time you start the launcher.

```sh
curl -fLO https://shioyadan.github.io/kuroko2/kuroko-latest.tar.gz
tar -xzf kuroko-latest.tar.gz
./kuroko-latest/kuroko2.sh
```

After creating a PDF, click Upload to Overleaf and enter your project's Git URL. If your local Git is already authenticated, click Connect. Otherwise, generate a Git authentication token in [Overleaf account settings](https://www.overleaf.com/user/settings) and paste it into the token field before clicking Connect.

If the project contains similar figures, kuroko 2 suggests where to save the PDF. Choose a destination and click Upload PDF. Check the path and preview before clicking Replace PDF.

The browser sends the token to the launcher over unencrypted HTTP on your computer. Git keeps its own copy in memory for eight hours after the last use or until you stop the launcher. Git connects to Overleaf over HTTPS.

Your browser may offer to save the token for the user `git` on `kuroko2.localhost`. It also stores your save history and the PDF thumbnails used to suggest destinations.


## Known limitations and troubleshooting

- When saving from Windows to a WSL folder, Chrome may deny access even after you confirm the save dialog. Save to a Windows folder and copy the PDF into WSL, or try Download PDF instead.


## How to build

Most users should use the [web app](https://shioyadan.github.io/kuroko2/) or
[offline download](https://shioyadan.github.io/kuroko2/kuroko-latest.tar.gz).
For build instructions and development details, see the [development guide](docs/development.md).


## License

Copyright (C) 2020–2026 Ryota Shioya

Released under the [3-Clause BSD License](LICENSE.md).
Bundled library notices are in [THIRD_PARTY_LICENSES.md](THIRD_PARTY_LICENSES.md) and
Menu → About kuroko 2 → Licenses in the app. Microsoft fonts are not included.
