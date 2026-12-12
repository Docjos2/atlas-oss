## Atlas 3 is a new app

Versions 1 and 2 of this project were FBM Sniper Community, a desktop sniper for Facebook Marketplace, Wallapop and Vinted. Atlas 3 is the next version and a different program: it watches seven marketplaces from one watchlist (Facebook Marketplace, OfferUp, Craigslist, Mercari, Vinted, Wallapop and Kijiji), opens in your browser from one small download, has an MCP connector so Claude, Cursor and other AI clients can use it, and offers optional paid Atlas AI photo checks. It does not read the old app's settings or watchlists, so you set your snipes up again. The old app stays where it was, under its MIT licence, on the [`legacy-fbm-sniper`](https://github.com/ethanashi/atlas-oss/tree/legacy-fbm-sniper) branch (tag `fbm-sniper-final`).

## Download

| You have | Get | Then |
| --- | --- | --- |
| Windows 10 or 11 | [`Atlas.exe`](https://github.com/ethanashi/atlas-oss/releases/latest/download/Atlas.exe) | Double-click it. A window shows the address and your browser opens. |
| Mac with Apple silicon (M1 or newer) | [`Atlas-macOS-AppleSilicon.dmg`](https://github.com/ethanashi/atlas-oss/releases/latest/download/Atlas-macOS-AppleSilicon.dmg) | Open it, drag Atlas to Applications, open Atlas. |
| Mac with an Intel processor | [`Atlas-macOS-Intel.dmg`](https://github.com/ethanashi/atlas-oss/releases/latest/download/Atlas-macOS-Intel.dmg) | Open it, drag Atlas to Applications, open Atlas. |
| Linux (x64) | [`Atlas-Linux-x64.tar.gz`](https://github.com/ethanashi/atlas-oss/releases/latest/download/Atlas-Linux-x64.tar.gz) | `tar -xzf Atlas-Linux-x64.tar.gz && chmod +x Atlas && ./Atlas` |
| Docker | `docker pull ghcr.io/ethanashi/atlas-oss` | See the README. |
| Python 3.12 or newer | the source zip | Unpack, then `run.bat` or `./run.sh`. |

**These builds are not code-signed yet, so your system warns you the first time.**

- **Windows:** Microsoft Defender SmartScreen shows "Windows protected your PC". Choose **More info**, then **Run anyway**.
- **macOS:** the first time, macOS says it cannot check Atlas for malicious software. On macOS 14 or older, right-click Atlas, choose **Open**, then **Open** again. On macOS 15 or newer, try to open it once, then go to **System Settings > Privacy & Security** and choose **Open Anyway**. Or run this once in Terminal: `xattr -dr com.apple.quarantine /Applications/Atlas.app`
- **Linux:** make the file runnable first: `chmod +x Atlas`.

To check a download before you run it, compare its SHA-256 with `SHA256SUMS.txt` below (Windows PowerShell: `Get-FileHash Atlas.exe`; macOS and Linux: `shasum -a 256 <file>`).

Your snipes and deals are kept in your user profile, not next to the program, so replacing the app with a newer one keeps everything.

**Need a hand? [Join the Discord for help and step-by-step setup](https://discord.gg/hNpESD4Pyn).**

