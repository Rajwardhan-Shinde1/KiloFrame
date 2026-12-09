<p align="center"><img src="assets/kiloframe-logo.png" width="128" alt="Kiloframe logo"></p>

# Kiloframe

**Render Blender jobs across all the PCs on your network.** Kiloframe splits a render into
chunks of frames and hands them to every PC that's free, so a job that takes all night on
one machine finishes in a fraction of the time. Made by **Zenith Avgcxr LLP**; free and
open source (MIT). Unreal Engine support and the electricity cost of each job, measured
by [Kilowatcher](https://github.com/The-Zenith-AVGC-XR-LLP/KiloWatcher), are coming next.

- **Any number of PCs.** Install Kiloframe on each one and type a pairing code once.
- **Nothing to type by hand.** Each PC finds its own Blender versions, its graphics card
  and memory. Jobs go only to PCs with the right Blender version and a suitable device.
- **GPU first, CPU as the fallback.** A PC renders on its graphics card when it's free.
  If an app you choose is using the GPU (for example a training run), that PC renders on
  the CPU instead, and never interrupts the other app.
- **Shared drives are set up for you.** New PCs connect to the farm's shared drives with
  the same drive letters, so paths match everywhere.
- **Live progress.** Frame-by-frame progress, the render log, thumbnails of finished
  frames, pause, cancel, priorities and automatic retries (3 per chunk).
- **Updates itself.** The main PC updates from GitHub, and the other PCs update from it.
  Every update is digitally signed by Zenith and checked before it's installed.

## Install

1. Download **Kiloframe.exe** from the
   [latest release](https://github.com/The-Zenith-AVGC-XR-LLP/Kiloframe/releases/latest).
2. Put it somewhere permanent (for example `C:\Kiloframe\`) and double-click it. Windows
   SmartScreen may warn that the app is new: click **More info → Run anyway**.
3. Allow it through Windows Firewall on **private networks** when asked. The PCs talk to
   each other on port 8790.

You need Windows 10 or 11 and Blender installed on each PC that renders.

## First run

Kiloframe asks a few questions:

- **What does this PC do?**
  - **Main PC (manager and renderer):** pick this on one PC. It keeps the queue and renders too.
  - **Render PC (worker):** pick this on all the others.
- **Your main 3D app:** Blender. Unreal Engine is coming; Maya, 3ds Max and Cinema 4D later.

## Add a PC to the farm

1. On the main PC, open **PCs → Add a PC**. It shows an 8-letter pairing code
   (valid for 10 minutes).
2. On the new PC, choose **Render PC**. Kiloframe finds the main PC on your network. If it
   doesn't, type its IP address. Enter the code.
3. The new PC connects to the shared drives and shows up under **PCs** with its Blender
   versions and hardware.

## Shared drives

Every PC must reach the project files and the output folder at the same path. Add the
farm's shared folders in **Settings → Shared drives** on the main PC, for example
`\\192.168.1.240\e` as `Z:`. Every PC then connects them automatically. If a drive needs
a password, click **Fix** and enter it in Windows' own box: Windows stores it, and
Kiloframe never sees it. No file server? **Share a folder from this PC** shares a folder
of the main PC with your Windows account.

## Render a Blender job

1. **New job** → pick the `.blend` file on a shared drive.
2. Set the frames, **frames per chunk** (e.g. 5), where the images go, and the device
   (**Auto** is best).
3. **Submit**. Watch the frame strip fill in, open a chunk to see its log, and look at the
   thumbnails as frames finish.

Kiloframe reads the Blender version stored in the file. If no PC has that version, it
offers the nearest newer one before the job starts.

## Updates

Updates install themselves when a PC is idle (a PC that's rendering finishes its chunk
first). **PCs → Update all PCs** makes every PC update now.

## Privacy

Kiloframe has no account, no tracking and no Zenith server. PCs talk only to each other on
your local network (private addresses only), and every call needs the pairing secret. The
main PC sends job settings, never commands to run. Each PC starts only the Blender it
found itself, and only for files inside the shared drives.

## Build from source

```powershell
powershell -ExecutionPolicy Bypass -File build.ps1   # tests, then dist\Kiloframe.exe
```

Python 3.12 with [uv](https://docs.astral.sh/uv/). Run from source with
`.venv\Scripts\python -m kiloframe`. Design and plan: [docs/superpowers](docs/superpowers).

## License

MIT, see [LICENSE](LICENSE). The Zenith names and the eagle logo are trademarks of
Zenith Avgcxr LLP and are not covered by the MIT license.
