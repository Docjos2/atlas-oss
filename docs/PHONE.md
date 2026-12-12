# Use Atlas on your phone

Atlas is already a phone app. Open it in your phone's browser and install it, and it gets its own icon, opens full screen with a tab bar along the bottom, and keeps its screens available offline. There is nothing to build or download from an app store.

Two things decide whether that works:

- **Atlas must be reachable from the phone.** It listens on your computer only, so the phone needs a way in.
- **The address must be `https://`.** A phone only offers a real install (and only runs the offline part) on a secure address. A plain `http://192.168...` address opens fine as a web page, but cannot be installed.

> **The free build has no login.** Anyone who can open the address can use your copy, read your snipes and spend your AI credits. Use one of the private options below. Never publish port 8780 to the internet.

Atlas only scans while it is running. With the options that use your computer, that means while the computer is on and awake. For around-the-clock scanning, use [a server](./DEPLOY.md) (option 2).

## Option 1: your own computer, privately, with Tailscale

[Tailscale](https://tailscale.com) is a free private network between your own devices. It gives you an `https://` address that only your devices can open, from home or away.

1. Install Tailscale on the computer that runs Atlas and on your phone, and sign in to the same account on both.
2. In the Tailscale admin page, open **DNS** and switch on **HTTPS Certificates** (once).
3. Start Atlas as usual (`./run.sh` or `run.bat`). Leave it listening on `127.0.0.1`.
4. On the computer, run this once (Tailscale 1.52 or newer):

   ```bash
   tailscale serve --bg 8780
   ```

   It prints your address, like `https://my-laptop.tail1234.ts.net`. `tailscale serve status` shows it again, and `tailscale serve reset` turns it off.
5. Open that address on your phone, then install it (below).

## Option 2: a server

Run Atlas on a small server so it scans 24 hours a day, and open the server's `https://` address on your phone. [The server guide](./DEPLOY.md) sets that up with a login in front. Then install it (below).

## Option 3: same Wi-Fi, quick look only

This opens Atlas on your phone without HTTPS. It works as a web page, and "Add to Home Screen" gives you a shortcut, but not a full-screen app with offline screens.

```bash
VINTED_HOST=0.0.0.0 ./run.sh                 # macOS and Linux
set VINTED_HOST=0.0.0.0 && run.bat           # Windows
```

Open `http://<your computer's address>:8780` on the phone. Anyone on that Wi-Fi can open it too, so use it only on a network you trust, and stop it with Ctrl+C when you are done. Your system may ask to allow Atlas through its firewall.

## Install it on the phone

- **iPhone or iPad (Safari):** tap Share, then **Add to Home Screen**.
- **Android (Chrome):** open the menu (three dots), then **Install app**.

Open it from the new icon. Phone users in the Netherlands: choose **Netherlands** in the setup so prices show in euros and Marktplaats is offered first.

## If something is off

- **No "Install app" in Chrome:** the address is probably `http://`. Use option 1 or 2.
- **The phone cannot reach the address:** check that Atlas is running, that the phone is on Tailscale (option 1) or the same Wi-Fi (option 3), and for option 1 that `tailscale serve status` lists port 8780.
- **The icon or screens look old after an update:** close the app fully and open it again. The phone swaps in the new files on the next open.
