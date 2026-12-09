# Kiloframe — design (milestone 1)

*Kiloframe by Zenith Avgcxr LLP.* A render farm for Windows that splits Blender and
Unreal Engine renders across the PCs on your LAN and shows what each job cost in
electricity, measured by Kilowatcher. Status: draft for approval, 2026-12-09.

## 1. Intent and why

The user has 5 Windows PCs on one LAN today, and the farm must work with **any number
of PCs** (the user: "not just 5, n number of PCs"). Today a render runs on one PC
while the others sit idle. Kiloframe spreads a render across all of them so it finishes sooner
("lighten the load"). Each job then shows its kWh and cost, from the same per-app
power measurement Kilowatcher already does.

Users are artists, not developers. Everything must work from a native window with
plain words: no config files, no command lines, no browser tab.

## 2. Goals, non-goals, anti-goals

**Goals (milestone 1)**
- One exe, `Kiloframe.exe`, on every PC. In Settings each PC is set to **Manager**,
  **Worker**, or **both**. Exactly one Manager on the LAN; the Manager PC renders too
  by default.
- **Any number of PCs.** Nothing is sized for 5. Pull-based workers scale to dozens on
  one Manager without changes. Discovery covers every private subnet the PC is on, and
  the Workers and job pages are lists and grids that stay usable at 50+ PCs. A PC
  joins by running Kiloframe and entering the pairing code once.
- **Automatic shared-drive setup (asked for by the user), §5.4.**
- **App updates for the whole farm (asked for by the user), §7.**
- First-run screen: pick a primary app (**Blender** or **Unreal Engine**). This only
  changes defaults: the job form opens on that app and its install is checked first.
  Jobs for the other app can still be sent. Maya, 3ds Max and Cinema 4D are shown as
  "coming later" (greyed out).
- Blender jobs: a `.blend` on the shared folder, frame range, frames per task (chunk),
  output folder and file pattern, device (GPU/CPU), optional scene and camera
  override. Split into tasks across workers.
- Unreal jobs: Movie Render Queue through `UnrealEditor-Cmd.exe`, with the project,
  map, level sequence and an MRQ preset asset. Behind the same "renderer" interface as
  Blender. Tested on this PC (UE 5.7/5.8 installed) with a small test project; the user
  approved a short test render here (2026-12-09).
- **Order (the user's words: "do blender first"):** Blender end to end first, then
  Unreal.
- **Automatic checks (the user asked for these):** every worker detects its own
  Blender and Unreal versions and its hardware, and the Manager matches jobs to PCs
  using them. Nobody types a version or a GPU name (§5.6).
- Queue: priority, pause/resume, cancel, automatic retry (3 attempts per task, then
  "failed"), requeue a failed task by hand, live per-task progress, live log, and
  thumbnails of finished frames.
- Per-job cost: kWh and money per job, per worker and per frame, from Kilowatcher.
- Kilowatcher's stack and look: Python 3.12, pywebview native window, pystray tray,
  start-at-login shortcut, PyInstaller one-file build, signed auto-update from GitHub
  Releases, SQLite, Zenith eagle logo, BPT colour tokens, light/dark following Windows.
- Tests and a README.

**Non-goals (milestone 1)**
- Maya, 3ds Max, Cinema 4D (later, as more renderer plugins).
- Copying project files between PCs. The user has a shared folder that all PCs open;
  Kiloframe relies on it.
- Internet or cloud rendering, Google sign-in, more than one Manager, user accounts.
- Merging chunks into a video. Output is the image sequence (or what the MRQ preset
  writes).

**Anti-goals (a failure even if it works)**
- Slowing or stopping the user's 24/7 GPU training (`python.exe train_bpt.py`) on
  this PC. Kiloframe never touches other processes.
- Letting anyone on the LAN run arbitrary programs on the user's PCs.
- A developer tool that needs paths typed by hand or config files edited.
- A generic or neon look; a browser tab instead of a window.

## 3. Constraints

- Ports taken: 8765 (ZenithScanForge), 8787 (Kilowatcher UI), 8788 (Kilowatcher LAN).
  Kiloframe uses **8789** (its local UI, 127.0.0.1 only) and **8790** (Manager LAN API
  over TCP, and UDP discovery). Both were free on 2026-12-09.
- Never touch `D:\ZenithScanForge`. In `D:\PowerCost` only the integration in §6.
- Blender licences are free; Unreal is free to run on every PC. Each worker must have
  the app installed. Kiloframe detects installs; it does not install them.
- Installed here: Blender 5.1 at `C:\Program Files\Blender Foundation\Blender 5.1`;
  Unreal 5.7 and 5.8 under `D:\Unreal Engines`.
- Nothing is published or released and no external account is created without the
  user's yes. That includes the GitHub repo and release.

## 4. Approaches considered

1. **Own app on Kilowatcher's stack (chosen by the user).** One Python exe, pull-based
   workers, plugin-style renderers. It is more to build, but it gives one coherent app
   with the Zenith look, native window, Unreal support and Kilowatcher costs, and
   later apps can be added without rework.
2. **Build on Blender Flamenco.** Proven queue, but Blender-only, in Go, with its own
   web UI. Unreal, the branding, a native window and the costs would all be bolted on
   from outside. Rejected.
3. **No Manager (peer-to-peer).** Harder to make reliable, with no benefit for a LAN farm.
   Rejected.

## 5. How it works

### 5.1 Roles and discovery
- **Manager:** holds the queue in SQLite (`%LOCALAPPDATA%\Kiloframe\kiloframe.db`) and
  serves the LAN API on `0.0.0.0:8790`, accepting private-range IPs only, like
  Kilowatcher's LAN service. It answers UDP discovery on 8790.
- **Worker:** finds the Manager by UDP broadcast, or by a typed IP as a fallback. It
  then **pairs** once: the Manager shows a 6-word or 8-character pairing code; the user
  types it on the worker; the worker receives a per-worker secret that it stores
  DPAPI-encrypted. Every call after that carries the secret.
- **Both:** a PC can be Manager and Worker at once; the local worker talks to its own
  Manager the same way.
- The UI is the Kilowatcher pattern: a local HTTP server on 127.0.0.1:8789 serving
  static pages into a pywebview window, with a Host-header check against DNS
  rebinding. On a Worker-only PC the window shows that worker's status, and the
  Manager's queue read through the Manager API.

### 5.2 Work distribution (pull)
- Each job is split into **tasks** (for Blender, a chunk of frames). Workers ask
  `POST /api/v1/tasks/next` when idle. The Manager hands out the highest-priority,
  oldest task whose renderer and version the worker supports.
- One task at a time per worker in milestone 1.
- The worker heartbeats every 10 s with progress and new log lines. If no heartbeat
  arrives for 120 s, the task goes back in the queue; this counts as an attempt.
- **Pause job:** no new tasks are handed out, and running ones finish. **Cancel job:**
  workers are told on their next heartbeat to kill the render process tree. **Pause
  worker:** the user can stop a PC taking new tasks, from that PC or from the Manager.
- Retry: up to 3 attempts per task, preferring a different worker, then "failed". The
  user can requeue it.

### 5.3 Security
- The Manager never sends a command line. It sends a **job spec** (renderer name,
  file path, frames and options) that the worker validates and turns into a command
  itself. Workers only run the Blender/Unreal executables they detected locally.
- Scene, project and output paths must be inside the **shared roots** set on the
  Manager (for example `\\NAS\Projects`). Workers refuse anything else.
- Kiloframe passes no option that would let the `.blend`'s embedded scripts run.
  Kiloframe's own control script is passed with `--python` and runs regardless.
- The LAN API accepts private IPs only, needs the pairing secret, and rate-limits bad
  secrets.

### 5.4 Shared folder and paths
- The user's shared drives are on the file server `192.168.1.240`:
  `\\192.168.1.240\e` (mapped as `Z:` here) and `\\192.168.1.240\f` (`S:`). Both are the
  default **shared roots**, and others can be added in Settings. Both were reachable
  from this PC on 2026-12-09. Kiloframe's test files go in
  `\\192.168.1.240\e\Kiloframe\test`. (Note: `e` also holds a `flamenco-3.8` folder,
  so the user has tried Flamenco. Kiloframe doesn't use or change it.)
- **Automatic shared-drive setup.** The farm's shared roots live on the Manager and
  are sent to every worker when it pairs.
  - **Joining PC:** for each root, the worker checks it can read and write it. If the
    PC isn't connected yet, Kiloframe connects it: it maps the **same drive letter**
    the Manager uses (here `Z:` = `\\192.168.1.240\e`, `S:` = `\\192.168.1.240\f`),
    persistently, through the Windows networking API (`WNetAddConnection2`). If the
    server asks for a user name and password, Kiloframe opens Windows' own credential
    prompt (`CredUIPromptForWindowsCredentials`). Windows stores the password in
    Credential Manager; Kiloframe never sees, stores or sends it. If a letter is
    taken by something else, the worker uses the UNC path only and says so.
  - **No NAS (optional):** on the Manager, "Share a folder from this PC" creates a
    Windows share of a folder the user picks (`New-SmbShare`, one UAC prompt). Access
    goes to the user's own Windows account only, not Everyone. Kiloframe then adds it
    as a shared root. It is never used on this PC unless the user clicks it.
  - **Setup check:** a "Shared drive" card on each PC is green (read and write OK), or
    names the problem in plain words with a "Fix" button: not connected → connect;
    wrong password → re-prompt; read-only → explain.
- Paths are stored as UNC (`\\server\share\...`). When the user picks a file on a
  mapped drive (`Z:\shot01.blend`), Kiloframe converts it to UNC with
  `WNetGetUniversalName`.
- Before a job is queued, each eligible worker checks that it can read the scene and
  write the output folder. Workers that can't are excluded from that job and shown
  with a warning ("PC-3 can't open \\NAS\Projects").

### 5.5 Renderers (plugin interface)
```
class Renderer:
    name: str                          # "blender", "unreal"
    def detect() -> list[Install]       # installed versions + exe paths
    def validate(job_spec) -> list[str] # problems to show before queueing
    def split(job_spec) -> list[TaskSpec]
    def command(task, install) -> Cmd   # argv + env + cwd, built on the worker
    def parse_line(line) -> Progress | None  # frame, % within frame, saved file
    def outputs(task) -> list[Path]     # files expected when the task is done
```
- **Blender:** run `blender.exe -b <file> -P kiloframe_blender.py -- <json>` with
  frames `-s A -e B -a`, or the equivalent inside the script. The script sets the
  device (Cycles OPTIX/CUDA/CPU), scene and camera, and output path, then renders.
  Progress comes from `Fra:N … Sample x/y` and `Saved: '…'` lines. The job's Blender
  version comes from the `.blend` header, and the worker needs the same major.minor
  version, overridable per job.
- **Unreal:** `UnrealEditor-Cmd.exe <uproject> <map> -game -LevelSequence=<seq>
  -MoviePipelineConfig=<preset> -windowed -log -unattended -nosplash -NoLoadingScreen`.
  The engine version comes from the `.uproject`'s `EngineAssociation`. Frame
  chunking: the worker passes a range override through a small Python executor
  script, so the preset's output setting uses a custom start and end frame. If that
  proves unreliable, Unreal jobs fall back to one task per job; the builder decides
  after testing and writes down which.
- Device choice (GPU/CPU) is per job, with a per-worker override (§5.8).

### 5.6 Automatic version and hardware checks
- On start, and every 10 minutes, each worker reports to the Manager:
  - Blender installs: found in Program Files, `D:\Unreal Engines`-style custom folders,
    Steam and the registry. For each: version and exe path, plus the Cycles devices
    that version can use. Kiloframe runs it once per install in the background with a
    tiny `--python-expr` to list Cycles devices (OPTIX/CUDA/HIP/ONEAPI/METAL/CPU), then
    caches the answer.
  - Unreal installs (Epic `LauncherInstalled.dat` plus `D:\Unreal Engines`): version and
    `UnrealEditor-Cmd.exe` path.
  - Hardware: CPU model, cores and threads, RAM; GPUs with name, VRAM and driver, from
    `nvidia-smi` where present, otherwise WMI. Also whether a "keep GPU free" app
    (§5.8) is running right now.
- The Workers page shows this per PC: "PC-2 · Blender 5.1, 4.2 · RTX 4090 24 GB ·
  i9-13900K 32 threads · 64 GB".
- Matching, all automatic:
  - **Version:** the job's Blender version is read from the `.blend` file header.
    Workers with the same major.minor version get the job. If no PC has it, the job
    form says so before queueing, and offers the nearest newer version found on the
    farm (a newer Blender opens older files).
  - **Device:** a GPU job goes only to PCs whose Blender reports an OPTIX/CUDA (or
    other GPU) device; a CPU job goes to any PC. "Auto" (the default) uses the GPU
    where there is one free, otherwise the CPU.
  - **Memory:** if a task fails with an out-of-memory error, the retry goes to a PC
    with more VRAM/RAM.

### 5.7 Progress, logs, thumbnails
- Logs: workers stream lines with their heartbeats. The Manager stores them per task
  in a file (`logs/<job>/<task>.log`) and shows the tail live.
- Thumbnails: when a frame is saved, the worker makes a 320-px JPEG with Pillow (PNG,
  JPG, TIFF, BMP) and uploads it. EXR frames get a thumbnail made through Blender's
  own image loader only if that is cheap; otherwise they show a placeholder (builder's
  call).
- The job page shows a frame strip (done, running or failed per frame), a grid of
  thumbnails, and the live log of a selected task.

### 5.8 Protecting the training run on this PC
- Per-worker settings: **Render on this PC** (on/off), **Device** (GPU / CPU / job's
  choice), and **Don't use the GPU while these apps run** (default list:
  `python.exe (train_bpt.py)`). If one of those apps is running, that worker only
  takes CPU tasks, and only for jobs that allow CPU. Kiloframe never pauses or
  changes the other app.
- Render processes run at below-normal priority by default.

## 6. Cost from Kilowatcher (the one change in `D:\PowerCost`)

Kilowatcher stores per-app energy as one total per day, which is too coarse for a job.
The change:

1. **Tagging:** Kiloframe starts each render with an extra harmless argument
   `--kiloframe-task=<task_id>`. For Blender it goes after `--`; Unreal ignores unknown
   switches. Kilowatcher's sampler checks the command line of `blender.exe` and
   `UnrealEditor-Cmd.exe`. If it finds the tag, it also books that process's energy
   under the key `kiloframe:<task_id>`, alongside the normal app label, which stays
   unchanged.
2. **Per-minute table:** a new table `app_minute(minute, key, cpu_wh, gpu_wh, base_wh)`
   stores energy per minute for `kiloframe:*` keys only, and is kept for 90 days.
3. **Read-only endpoint:** `GET /api/kiloframe/energy?since=<unix>` on Kilowatcher's
   existing **local** UI server (127.0.0.1:8787, same Host check). It returns
   `{task_id: {cpu_wh, gpu_wh, base_wh, first, last}}`. It is local only, so it needs
   no LAN sharing and no pairing token.

Kiloframe's worker reads its own PC's Kilowatcher every minute and after each task.
It sends the per-task Wh to the Manager. The Manager turns Wh into money with the
**worker's** tariff, which Kilowatcher reports in the same response, and shows:
- job total kWh and cost; per worker; per frame (task energy ÷ frames in task);
- "not measured" on workers with no Kilowatcher running, never a guessed number.

Child processes, such as Unreal's `ShaderCompileWorker.exe`, are not tagged, so their
energy is missed. Milestone 1 accepts this and notes it in the UI.

Kilowatcher gets its own version bump, tests for the tag parsing, the minute table and
the endpoint, and a CHANGELOG line. Nothing else in Kilowatcher changes. Another Claude
session (the "PowerCost" one) owns Kilowatcher and is committing other work there, so
this change is agreed with it before any file in `D:\PowerCost` is touched.

## 7. Project layout and shipping
- `D:\Kiloframe`, a new git repo, MIT (trademark excluded, as in Kilowatcher).
- Package `kiloframe/`: `app.py` (window, tray), `server.py` (local UI),
  `manager/` (api, queue, db), `worker/` (agent, renderers/blender.py,
  renderers/unreal.py), `lan.py` (discovery, pairing), `updater.py`, `autostart.py`,
  `static/`. Reuse from Kilowatcher by copying and adapting; no shared library in
  milestone 1.
- `build.ps1` produces `dist\Kiloframe.exe`. `tools/release.py` signs releases with
  its own Ed25519 key in `%USERPROFILE%\.kiloframe-release\`. Creating the GitHub repo
  and the first release waits for the user's yes.
- **App updates (asked for by the user):** built on Kilowatcher's updater
  (`updater.py`), with an updater-only release file as Kilowatcher now has, so
  GitHub's download count shows people.
  - **The Manager** checks the latest GitHub Release on start and every 6 hours. It
    verifies the Ed25519-signed manifest and the exe's SHA-256, installs, and
    restarts. It has a "Check for updates" item in the tray.
  - **Workers update from the Manager over the LAN**, not each from GitHub: the
    Manager serves its own verified exe and signed manifest. Each worker checks the
    same signature with the bundled public key before swapping, so a fake Manager
    can't push code. This also covers the time before the first public release: copy
    Kiloframe to a new PC once, and from then on it follows the Manager. A worker with
    no Manager falls back to GitHub.
  - **Timing:** a worker that is rendering finishes its task first. The Workers page
    shows each PC's version and an **"Update all PCs"** button. A worker on a
    different version gets no tasks until it has updated, which is automatic within
    a minute.
- **GitHub and landing page (asked for by the user on 2026-12-09):** a repo under the
  same organisation as Kilowatcher (`The-Zenith-AVGC-XR-LLP/Kiloframe`), with the code
  pushed and `release.json` pointing at it. A landing page in `site/`, matching
  Kilowatcher's `site/` (same tokens, hero, download button, privacy and terms pages),
  served by GitHub Pages at `kiloframe.thezenithstudio.com`. The user adds the DNS
  CNAME record. No `gh` CLI is installed here, so the empty repo is created on
  github.com by the user, or `gh` is installed and signed in. Pushes go through the
  existing git credential.
- Tests (pytest): splitting, scheduling and retry, heartbeat timeout, path validation,
  Blender log parsing, the Unreal command builder, pairing and auth, and cost maths.
  The integration test renders a tiny generated `.blend` (CPU, a few samples, 4 frames,
  2 per task) through a real Manager and worker on this PC.

## 8. Done for milestone 1
- `Kiloframe.exe` runs as Manager+Worker on this PC, with tray, autostart, native
  window and the update check.
- A Blender job of at least 4 frames, from `\\192.168.1.240\e\Kiloframe\test`, is split
  into at least 2 tasks and renders on this PC. The Workers page shows this PC's
  detected Blender version and hardware. A second worker instance on loopback is acceptable to prove the split, as was
  done for Kilowatcher's LAN test.
- That job shows kWh and cost from Kilowatcher.
- An Unreal MRQ job renders on this PC with a small test project, or the README says
  exactly what was not verified.
- README for non-technical users: install, pairing a second PC, the shared folder,
  first job.

## 9. Calls made after the builder check (correct any)
- **Base power in job cost:** Kilowatcher books baseline watts to "(base system)", so a
  tagged render would get none of it. The job cost will include a **time share of base
  power**: for each minute, the PC's base Wh is split between the Kiloframe tasks
  running in that minute and everything else, in proportion to their active (CPU+GPU)
  Wh. Kilowatcher's endpoint returns the minute's base Wh and total active Wh so
  Kiloframe can do this. The job page shows it as its own line
  ("render" vs "share of PC base"), so the number is never a mystery.
- **Scripts inside .blend files:** rigs and drivers often need Python, so a job has a
  **"Allow scripts in this file"** switch, on by default, because the files are the
  user's own on their own share. A worker setting **"Never run scripts in scene
  files"** forces `--disable-autoexec`. Kiloframe still never sends a command line
  (§5.3).
- **This PC's GPU:** it has one RTX 5090, used 100% by training. With the default
  rule (§5.8) this PC takes CPU tasks only while `train_bpt.py` runs. Renders run at
  below-normal priority. No per-GPU selection in milestone 1.
- **Getting Kiloframe and the patched Kilowatcher onto other PCs:** Kiloframe is copied
  to each new PC once (or downloaded from the landing page once released). After that
  it updates from the Manager (§7). Milestone 1 proves cost only on this PC; other PCs show "not
  measured" until they run the patched Kilowatcher.
- **Version rule:** see §5.6 (automatic, with a nearest-newer fallback offered on the
  job form).

## 10. Left to the builder
- Exact UI layout within the Kilowatcher look (Queue, Job, Workers, Settings pages).
- Exact log regexes, thumbnail size and polling intervals.
- How Unreal chunking is done (§5.5), with the fallback written down.
- EXR thumbnails (§5.7).
- Pairing code format.
