# Cutting a release

For maintainers. A release is a git tag; GitHub Actions does the rest.

## The version lives in one place

`__version__` in `vinted_platform/__init__.py`. The app reports it at `/api/health`, the packaged app prints it with `--version`, and the release workflow refuses a tag that does not match it.

## Steps

1. Set the new version in `vinted_platform/__init__.py` and get it onto `main` with CI green.
2. Rehearse: **Actions > Release > Run workflow**. This builds and tests every artifact and attaches them to the run. It publishes nothing.
3. Tag and push:

   ```bash
   git tag v1.2.3
   git push origin v1.2.3
   ```

The **Release** workflow then:

| Job | Result |
| --- | --- |
| Source zip | `atlas-oss-1.2.3-source.zip` |
| App (Windows x64) | `Atlas.exe`: one file |
| App (macOS) | `Atlas-macOS-AppleSilicon.dmg` and `Atlas-macOS-Intel.dmg`: `Atlas.app` in a disk image, one per processor type |
| App (Linux x64) | `Atlas-Linux-x64.tar.gz`: one file |
| Docker image | `ghcr.io/ethanashi/atlas-oss:1.2.3` and `:latest`, for x86_64 and arm64 |
| Publish | A GitHub Release with all files, `SHA256SUMS.txt` and notes generated from the commits |
| Deploy | Runs the Deploy workflow for the new version (skips itself when no server is set up) |

Each app is built with PyInstaller from the one spec (`packaging/atlas.spec`) on its own system, then
`packaging/verify_build.py` runs it there: it must report the right version, start on a free port, answer its
health check, serve the app page and every web interface file from inside the package, keep its data in the
per-user folder, and stop cleanly with `--stop`. On macOS and Linux the small status window is opened and closed
too. A build that fails any of that fails the run, and nothing is published.

The file names never change, so these links always give the newest release:
`https://github.com/ethanashi/atlas-oss/releases/latest/download/Atlas.exe` (and the same for the other three).

## Build the app yourself

```bash
pip install -r vinted_platform/requirements.txt -r packaging/requirements-build.txt
pyinstaller --noconfirm --clean packaging/atlas.spec
python packaging/verify_build.py dist/Atlas.exe 1.2.3     # dist/Atlas.app on macOS, dist/Atlas on Linux
```

A build only runs on the kind of system it was built on: build on Windows for Windows, on an Intel Mac (or an
Intel runner) for Intel Macs.

## Not done yet

- **Windows code signing.** `Atlas.exe` is unsigned, so SmartScreen warns on first start and some antivirus
  tools may flag it. Fixing that needs a code-signing certificate (an OV or EV certificate from a certificate
  authority, or Azure Trusted Signing) and a signing step in the Windows job after the build.
- **macOS signing and notarisation.** `Atlas.app` is only ad-hoc signed, so Gatekeeper stops it on first start.
  Fixing that needs an Apple Developer Program membership (99 USD a year), a "Developer ID Application"
  certificate, and an app-specific password or App Store Connect API key for `notarytool`; then sign with the
  hardened runtime, notarise the disk image and staple the ticket in the macOS jobs.
- **Linux on ARM** is not built. Use Docker (the image covers arm64) or run from source.
- The optional browser helper for Facebook Marketplace and Mercari (Node.js and Puppeteer) is not inside the
  packaged app. People who need it run from source or use Docker.
