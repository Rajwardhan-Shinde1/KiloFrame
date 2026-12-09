# Kiloframe Milestone 1 Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** One `Kiloframe.exe` that turns any number of LAN PCs into a Blender (then
Unreal) render farm, with automatic version, hardware and shared-drive setup, farm-wide
signed updates, and per-job kWh/cost from Kilowatcher.

**Architecture:** One Python package, `kiloframe/`. A PC runs the Manager (SQLite
queue plus a LAN API on 8790), the Worker (a pull loop that runs renderers), or both.
The UI follows Kilowatcher's pattern: a local HTTP server on 127.0.0.1:8789 shown in
a pywebview window, with a pystray tray. Renderers are plugins behind one interface.
Cost comes from a small local endpoint added to Kilowatcher.

**Tech Stack:** Python 3.12 (uv venv), psutil, pywin32, pystray, Pillow, pywebview,
cryptography, pytest, PyInstaller. Copy the patterns from `D:\PowerCost\kilowatcher\`:
`app.py`, `server.py`, `autostart.py`, `updater.py`, `config.py`, `lan.py`.

**Spec:** `docs/superpowers/specs/2026-12-09-kiloframe-design.md`. Read it first;
section numbers (§) below refer to it.

## Global Constraints

- Product name "Kiloframe", window title "Kiloframe – by Zenith Avgcxr LLP"; MIT
  license with the trademark excluded, as in Kilowatcher.
- Ports: UI `127.0.0.1:8789`; Manager LAN API TCP `8790`; UDP discovery `8790`.
  Never use 8765, 8787 or 8788.
- Data folder: `%LOCALAPPDATA%\Kiloframe\` (db `kiloframe.db`, `settings.json`,
  `logs\`, `thumbs\`). Env `KILOFRAME_DATA` overrides it (tests).
- Look: Zenith eagle logo (`D:\PowerCost\assets\zenith-mark.png`, `zenith-logo.png`);
  BPT tokens: accent `#6a4ce2`→`#257de0`, series `#257de0 #f47230 #00b894 #f2a600`;
  light/dark follows Windows. Copy the CSS variables from
  `D:\PowerCost\kilowatcher\static\index.html`. No neon or generic look.
- LAN API: private IPs only, pairing secret on every call, compared in constant
  time. The Manager never sends a command line (§5.3).
- Shared roots by default: `\\192.168.1.240\e` (Z:) and `\\192.168.1.240\f` (S:).
  Test files go in `\\192.168.1.240\e\Kiloframe\test`.
- Retry: 3 attempts per task. Heartbeat every 10 s; a task is requeued after 120 s
  without one.
- Never touch `D:\ZenithScanForge`. In `D:\PowerCost`, change only Task 9's files,
  after the PowerCost session agrees.
- This PC trains 24/7 on its only GPU: tests and test renders use CPU Cycles, low
  samples and tiny resolution. Renders run at below-normal priority. The one approved
  Unreal test render is short.
- No push, GitHub repo, release, or Cloudflare/DNS change without the user's yes.
- Commits end with `Co-Authored-By: Claude Opus 5.5 <noreply@anthropic.com>`.

## Review Focus

1. A worker PC switched off or asleep mid-task: the task goes back in the queue after
   120 s, the attempt is counted, and another PC picks it up (test in Task 2).
2. Scene paths with spaces or non-ASCII letters on a UNC share: the command is an argv
   list and the path reaches Blender unchanged (test in Task 4).
3. The output folder doesn't exist yet on the share: the worker creates it. If it
   can't, the task fails with "Can't write to <folder>", not a Blender traceback
   (test in Task 8).
4. Kilowatcher isn't running, or is an older version without the endpoint: cost
   shows "not measured", never 0 kWh (test in Task 9).
5. The training app starts while a GPU task is already running: that task finishes,
   and the worker takes no new GPU tasks until training stops (test in Task 6).

---

## File map

```
D:\Kiloframe\
  pyproject.toml  build.ps1  run_kiloframe.py  version_info.txt  README.md  LICENSE
  kiloframe\
    __init__.py         __version__ = "0.1.0"
    __main__.py
    config.py           paths, ports, settings load/save (copy of Kilowatcher's pattern)
    app.py              entry point: roles, window, tray, single instance, startup
    autostart.py        Startup-folder shortcut (copy)
    ui_server.py        127.0.0.1:8789 static + JSON API for the window
    static\index.html   the whole UI (Queue, Job, Workers, Settings, first-run)
    model.py            dataclasses: JobSpec, TaskSpec, WorkerCaps, Progress, Install
    paths.py            UNC conversion, shared-root checks, access test
    shares.py           auto-connect drives, credential prompt, share-a-folder
    hw.py               CPU/RAM/GPU detection, busy-app detection
    renderers\__init__.py   registry: get(name) -> Renderer
    renderers\base.py       Renderer protocol
    renderers\blender.py
    renderers\unreal.py
    renderers\blender_ctl.py  script passed to Blender with --python
    manager\db.py       schema + queries
    manager\queue.py    jobs/tasks state machine, matching, retries, timeouts
    manager\api.py      LAN HTTP API on 8790 + UDP discovery responder
    manager\pairing.py  pairing codes, per-worker secrets (DPAPI on worker side)
    worker\agent.py     pull loop, process runner, heartbeats, thumbnails
    worker\client.py    Manager API client + discovery
    energy.py           Kilowatcher client + cost maths
    updater.py          GitHub + LAN updates (from Kilowatcher's)
  tools\release.py  tools\make_test_blend.py
  site\index.html  site\privacy.html  site\terms.html
  tests\...
```

---

### Task 1: Project skeleton, settings and app shell

**Files:**
- Create: `pyproject.toml`, `kiloframe/__init__.py`, `__main__.py`, `config.py`,
  `autostart.py`, `app.py` (window, tray and single instance only; roles are wired in
  Task 10), `LICENSE`, `.gitignore` (`.venv/ build/ dist/ data/ release/ *.spec`)
- Test: `tests/conftest.py` (sets `KILOFRAME_DATA` to a temp dir before import),
  `tests/test_config.py`

**Interfaces:**
- Produces: `config.DATA_DIR: Path`, `config.UI_PORT = 8789`,
  `config.LAN_PORT = 8790`, `config.load() -> dict`, `config.save(new: dict) -> dict`
  (only keys in `DEFAULTS`, atomic write, lock), `config.resource_dir() -> Path`.
- `DEFAULTS` keys: `role` ("manager"|"worker"|"both", default "both"),
  `primary_app` (None|"blender"|"unreal"), `onboarded` (False), `pc_name`
  (COMPUTERNAME), `render_enabled` (True), `device_override` ("job"|"gpu"|"cpu"),
  `gpu_busy_apps` (["python.exe (train_bpt.py)"]), `shared_roots`
  (["\\\\192.168.1.240\\e", "\\\\192.168.1.240\\f"]), `drive_letters`
  ({"\\\\192.168.1.240\\e": "Z:", "\\\\192.168.1.240\\f": "S:"}), `manager_host` (""),
  `worker_secret_enc` (""), `worker_id` (""), `allow_scene_scripts_default` (True),
  `never_run_scene_scripts` (False), `auto_update` (True), `theme` ("system").

- [ ] **Step 1:** Write `tests/test_config.py`:
  - `test_defaults_have_shared_roots`: `config.load()["shared_roots"]` equals the two
    UNC roots above.
  - `test_save_ignores_unknown_keys`: `config.save({"nope": 1})` → `"nope" not in
    config.load()`.
  - `test_ports`: `config.UI_PORT == 8789 and config.LAN_PORT == 8790`.
- [ ] **Step 2:** Run `.venv\Scripts\python -m pytest tests/test_config.py -v`.
  Expected: FAIL (no module).
- [ ] **Step 3:** Create the venv (`uv venv --python 3.12 .venv`;
  `uv pip install -e ".[dev]"`) and write the files. `app.py --headless` starts and
  stops cleanly; the window and tray come from Kilowatcher's `app.py` (single-instance
  mutex name `Kiloframe-single-instance`).
- [ ] **Step 4:** Run the tests. Expected: PASS.
- [ ] **Step 5:** Commit: `Skeleton: settings, autostart, window shell`.

### Task 2: Queue state machine (Manager)

**Files:**
- Create: `kiloframe/model.py`, `kiloframe/manager/db.py`,
  `kiloframe/manager/queue.py`
- Test: `tests/test_queue.py`

**Interfaces:**
- Produces (`model.py`):
  `JobSpec(renderer: str, scene: str, frame_start: int, frame_end: int,
  chunk: int, output: str, device: str = "auto", priority: int = 50,
  options: dict = {}, name: str = "")`;
  `TaskSpec(task_id: int, job_id: int, renderer: str, scene: str, frames:
  tuple[int, int], output: str, device: str, options: dict, needs: dict)`;
  `WorkerCaps(worker_id: str, name: str, version: str, installs: dict[str,
  list[Install]], hw: dict, gpu_busy: bool, render_enabled: bool, roots_ok:
  dict[str, bool])`; `Install(app: str, version: str, exe: str, devices:
  list[str])`; `Progress(frame: int | None, frac: float | None, saved: str | None)`.
- Produces (`queue.py`, class `Queue(db_path)`):
  `submit(spec: JobSpec, tasks: list[TaskSpec]) -> int`,
  `next_task(caps: WorkerCaps, now: float) -> TaskSpec | None`,
  `heartbeat(task_id: int, worker_id: str, progress: Progress, log_lines:
  list[str], now: float) -> str` (returns "run" or "cancel"),
  `finish(task_id, worker_id, energy: dict | None, now) -> None`,
  `fail(task_id, worker_id, reason: str, oom: bool, now) -> None`,
  `sweep(now: float) -> int` (requeues tasks with a heartbeat older than 120 s),
  `pause_job(id)`, `resume_job(id)`, `cancel_job(id)`, `requeue_task(id)`,
  `set_priority(job_id, p)`, `jobs() -> list[dict]`, `job(id) -> dict` (tasks, frames,
  states).
- Task states: `queued → running → done | failed`; `cancelled`. Job states:
  `queued | running | paused | done | failed | cancelled`, derived from its tasks.
- Eligibility is a pluggable function `eligible(task: TaskSpec, caps: WorkerCaps) ->
  bool` set by Task 6. In this task it is `lambda t, c: True`.

- [ ] **Step 1:** Write tests, each using a temp db and explicit `now` values:
  - `test_priority_then_age`: jobs with priority 10 and 90 → the first `next_task`
    belongs to the priority-90 job; for equal priority, the older job first.
  - `test_heartbeat_timeout_requeues_and_counts_attempt` (Review Focus 1): A takes a
    task at t=0; `sweep(121)` returns 1; worker B's `next_task` gets the same task_id;
    `job()` shows `attempts == 1` for that task.
  - `test_three_failures_then_failed`: fail the same task 3 times → state `failed`;
    `requeue_task` → `queued` with attempts reset to 0.
  - `test_retry_prefers_other_worker`: A fails a task; A and B both ask; B gets it, A
    gets None when that is the only task (A gets it again only if no other worker
    asks within 30 s).
  - `test_pause_stops_handout_cancel_signals`: after `pause_job`, `next_task` → None;
    after `cancel_job`, the running task's `heartbeat` → `"cancel"`.
  - `test_finish_stores_energy`: `finish(..., energy={"cpu_wh": 2.0, "gpu_wh": 0,
    "base_wh": 0.5})` shows in `job()["tasks"][i]["energy"]`.
- [ ] **Step 2:** Run `pytest tests/test_queue.py -v`. Expected: FAIL.
- [ ] **Step 3:** Implement. Use SQLite in WAL mode with one lock, as in
  Kilowatcher's `db.py`. Tables: `jobs`, `tasks` (with `attempts`, `last_worker`,
  `heartbeat_at`, `progress_json`, `energy_json`), `workers` (`caps_json`,
  `last_seen`). Logs go to `DATA_DIR/logs/<job>/<task>.log` (append).
- [ ] **Step 4:** Run the tests. Expected: PASS.
- [ ] **Step 5:** Commit: `Queue: jobs, tasks, retries, timeouts`.

### Task 3: Paths and shared roots

**Files:**
- Create: `kiloframe/paths.py`
- Test: `tests/test_paths.py`

**Interfaces:**
- Produces: `to_unc(path: str) -> str` (mapped drive → UNC via
  `win32wnet.WNetGetUniversalName`; already-UNC unchanged; local non-shared path
  unchanged); `inside_roots(path: str, roots: list[str]) -> bool` (case-insensitive,
  after `os.path.normpath`, rejects `..` escapes); `check_access(folder: str) -> dict`
  (`{"read": bool, "write": bool, "error": str | None}`; write is tested with a temp
  file `.kiloframe-probe-<pid>`, deleted afterwards).

- [ ] **Step 1:** Tests:
  - `test_inside_roots`: `\\192.168.1.240\e\WORK\a.blend` is inside;
    `\\192.168.1.240\e\..\x` and `\\other\e\a.blend` are not; mixed case is inside.
  - `test_to_unc_mapped_drive` (skipped unless `Z:` is mapped):
    `to_unc("Z:\\WORK")` → `\\192.168.1.240\e\WORK`.
  - `test_check_access_tmp`: on `tmp_path` → read and write both True.
- [ ] **Step 2:** Run them and see them fail. **Step 3:** Implement. **Step 4:** Run
  them and see them pass.
- [ ] **Step 5:** Commit: `Paths: UNC conversion and shared-root checks`.

### Task 4: Blender renderer

**Files:**
- Create: `kiloframe/renderers/base.py`, `renderers/__init__.py`,
  `renderers/blender.py`, `renderers/blender_ctl.py`, `tools/make_test_blend.py`
- Test: `tests/test_blender.py`, `tests/fixtures/blender_log.txt` (a real log
  captured from Blender 5.1 rendering the test scene)

**Interfaces:**
- Produces (`base.Renderer` protocol, §5.5): `name: str`;
  `detect() -> list[Install]`; `file_version(scene: str) -> str | None`;
  `validate(spec: JobSpec) -> list[str]`; `split(spec: JobSpec) -> list[TaskSpec]`;
  `command(task: TaskSpec, install: Install, task_tag: str) -> list[str]`;
  `parse_line(line: str) -> Progress | None`; `is_oom(line: str) -> bool`.
- `renderers.get(name: str) -> Renderer`, `renderers.all() -> list[Renderer]`.
- Blender specifics:
  - `detect()` searches `C:\Program Files\Blender Foundation\*`, the Steam library
    folders, `HKLM\SOFTWARE\BlenderFoundation`, and `D:\*\Blender*` one level deep.
    It caches devices per exe in `DATA_DIR/blender_devices.json`, keyed by exe path
    and mtime.
  - `file_version()` reads the 12-byte header (`BLENDER`, pointer size, endianness,
    and 3 version digits, or the newer `BLENDER17-01v0501`-style header) and returns
    e.g. `"5.1"`. zstd-compressed files: read the first frame with the `zstandard`
    package (add the dependency).
  - `command()` returns `[exe, "-b", scene, "--python", ctl_path, "--", json_args,
    f"--kiloframe-task={task_tag}"]`. Add `--disable-autoexec` only when
    `options["allow_scripts"]` is false or the worker setting
    `never_run_scene_scripts` is on (§9).
  - `blender_ctl.py` (runs inside Blender) reads `json_args`: frames, output
    pattern, device ("cpu"|"gpu"), samples override, scene, camera, resolution
    percent. It sets Cycles' compute device (OPTIX, then CUDA, then HIP, then
    ONEAPI, then CPU), then calls `bpy.ops.render.render(animation=True)` for the
    chunk. Its `--list-devices` mode prints one JSON line,
    `KILOFRAME_DEVICES {...}`.
  - `parse_line` understands `Fra:12 ... Sample 32/128` (frame 12, frac 0.25) and
    `Saved: 'path'` (saved = path).
  - `is_oom` matches `out of memory`, `CUDA error: Out of memory` and
    `System is out of GPU memory`.

- [ ] **Step 1:** Tests:
  - `test_split_chunks`: frames 1–10, chunk 4 → `[(1,4),(5,8),(9,10)]`.
  - `test_command_is_argv_with_unicode_space_path` (Review Focus 2): scene
    `\\192.168.1.240\e\Kiloframe\test\shot 01 é.blend` appears as one unchanged argv
    item; `--kiloframe-task=42` comes after `--`.
  - `test_disable_autoexec_only_when_asked`: True/False combinations as above.
  - `test_parse_fixture_log`: the fixture yields frames 1..4 and 4 `saved` paths.
  - `test_file_version_of_generated_blend` (skipped without Blender):
    `make_test_blend.py` writes a 4-frame cube scene (`CYCLES`, CPU, 8 samples,
    160×90, PNG) to tmp; `file_version` → `"5.1"`.
  - `test_detect_finds_local_blender` (skipped without Blender): an `Install` with
    version `"5.1"` whose `devices` include `"CPU"`.
- [ ] **Step 2:** Run them and see them fail. **Step 3:** Implement (capture the
  fixture log by running Blender once on the generated scene, CPU only). **Step 4:**
  Run them and see them pass.
- [ ] **Step 5:** Commit: `Blender renderer: detect, split, command, progress`.

### Task 5: Hardware detection

**Files:**
- Create: `kiloframe/hw.py`
- Test: `tests/test_hw.py`

**Interfaces:**
- Produces: `hardware() -> dict` →
  `{"cpu": str, "cores": int, "threads": int, "ram_gb": float, "gpus": [{"name":
  str, "vram_gb": float, "driver": str, "vendor": str}]}`;
  `parse_nvidia_smi(csv_text: str) -> list[dict]` (query
  `name,memory.total,driver_version`, csv, noheader, nounits);
  `busy_apps_running(labels: list[str]) -> list[str]` (labels are written as
  Kilowatcher writes them, `"python.exe (train_bpt.py)"`; a label with a script
  matches the process name plus the script's base name in its cmdline).
- Falls back to WMI `Win32_VideoController` when `nvidia-smi` is missing.

- [ ] **Step 1:** Tests:
  - `test_parse_nvidia_smi`: `"NVIDIA GeForce RTX 5090, 32607, 591.44\n"` →
    `[{"name": "NVIDIA GeForce RTX 5090", "vram_gb": 31.8, "driver": "591.44",
    "vendor": "nvidia"}]`.
  - `test_busy_apps_matches_script_label`: given fake processes `python.exe` with
    cmdline `["python", "train_bpt.py"]` → `["python.exe (train_bpt.py)"]`;
    `python.exe other.py` → `[]`.
  - `test_hardware_shape`: real call; keys present, `threads >= cores >= 1`.
- [ ] **Steps 2–4:** Run them and see them fail, implement, run them and see them
  pass.
- [ ] **Step 5:** Commit: `Hardware detection`.

### Task 6: Matching jobs to PCs (version, device, memory, busy GPU)

**Files:**
- Create: `kiloframe/manager/match.py`; modify `manager/queue.py` (plug in
  `eligible`)
- Test: `tests/test_match.py`

**Interfaces:**
- Consumes: `WorkerCaps`, `TaskSpec`, `Install` (Task 2), `hw` dict (Task 5).
- Produces: `eligible(task: TaskSpec, caps: WorkerCaps) -> bool`;
  `pick_install(task, caps) -> Install | None`;
  `farm_versions(all_caps: list[WorkerCaps], app: str) -> set[str]`;
  `suggest_version(file_version: str, available: set[str]) -> str | None` (nearest
  newer).
- Rules (§5.6, §5.8):
  - The worker must have `render_enabled`, every root it needs `roots_ok`, and an
    install whose major.minor equals `task.needs["version"]`.
  - `device == "gpu"` needs a GPU device in `install.devices` and `not
    caps.gpu_busy`.
  - `"auto"` runs on any worker: GPU if it has one and isn't busy, otherwise CPU. The
    worker decides at run time and reports the choice.
  - `"cpu"` runs on any worker.
  - A worker with `device_override == "cpu"` never takes `"gpu"` tasks.
  - If `task.needs["min_vram_gb"]` is set (after an OOM), it needs a GPU with more
    VRAM than that; CPU tasks need `ram_gb` above `needs["min_ram_gb"]`.

- [ ] **Step 1:** Tests:
  - `test_version_must_match_major_minor`: needs `"5.1"`, worker has 5.1.2 → True;
    has 4.2 only → False.
  - `test_suggest_nearest_newer`: `suggest_version("4.2", {"4.1", "4.5", "5.1"})` →
    `"4.5"`; with none newer → None.
  - `test_gpu_busy_blocks_new_gpu_tasks_only` (Review Focus 5): `gpu_busy=True` →
    a `"gpu"` task is False, `"cpu"` is True, and `"auto"` is True and runs on the
    CPU. A task already running is unaffected: `heartbeat` keeps returning `"run"`.
  - `test_oom_retry_needs_more_vram`: after `fail(oom=True)` on a 24 GB GPU, needs
    min VRAM 24; a 24 GB worker is False and a 32 GB worker is True.
  - `test_render_disabled_and_root_missing`: either one → False.
- [ ] **Steps 2–4:** Run them and see them fail, implement, run them and see them
  pass.
- [ ] **Step 5:** Commit: `Match tasks to PCs by version, device and memory`.

### Task 7: Manager LAN API, pairing and discovery

**Files:**
- Create: `kiloframe/manager/api.py`, `manager/pairing.py`,
  `kiloframe/worker/client.py`
- Test: `tests/test_api.py`

**Interfaces:**
- Consumes: `Queue` (Task 2), `eligible` (Task 6).
- Produces: `ManagerService(queue, port=8790)` with `.start()`, `.stop()` and
  `.url`. HTTP JSON endpoints under `/api/v1/`:
  - `POST pair {code, name}` → `{worker_id, secret, roots, drive_letters, manager}`.
    The code is 8 characters from `ABCDEFGHJKMNPQRSTUVWXYZ23456789`, single-use,
    valid for 10 minutes, shown in the Manager's UI. Failed attempts sleep 0.5 s.
  - `POST hello {caps}`, `POST tasks/next {}`, `POST tasks/{id}/heartbeat {progress,
    log}`, `POST tasks/{id}/finish {energy}`, `POST tasks/{id}/fail {reason, oom}`,
    `POST tasks/{id}/thumb` (JPEG body, ≤ 200 KB), `GET update/manifest`,
    `GET update/exe` (Task 12).
  - Every call except `pair` needs the headers `X-Kiloframe-Worker` and
    `X-Kiloframe-Secret`. The secret is compared with `hmac.compare_digest`.
    Non-private client IPs get 403.
  - UDP: the request `KILOFRAME_DISCOVER_V1` gets the reply `{"app": "kiloframe",
    "name", "port", "version"}`.
- Produces (`client.py`): `discover(timeout=1.5) -> list[dict]` (directed /24
  broadcast on each private interface, as in Kilowatcher's `lan.discover`);
  `ManagerClient(host, port, worker_id, secret)` with one method per endpoint.
  Secrets are stored with DPAPI (`win32crypt.CryptProtectData`) in
  `worker_secret_enc`.

- [ ] **Step 1:** Tests, with a real service on an ephemeral port:
  - `test_pair_then_authenticated_calls`: a good code → a secret; `hello` with the
    secret → 200; without it → 401; with a wrong secret → 401.
  - `test_pair_code_single_use_and_expires`: second use → 401; use at +601 s → 401.
  - `test_public_ip_refused`: the handler's `_private("8.8.8.8")` is False and the
    request gets 403 (call the handler check directly).
  - `test_discovery_lists_all_managers`: two services on two ports both answer
    `discover` on loopback (Review: two Managers on the LAN → the worker sees both and
    the pairing screen lists them).
  - `test_no_command_line_in_task`: `tasks/next` JSON has no `argv`/`cmd`/`command`
    key.
- [ ] **Steps 2–4:** Run them and see them fail, implement, run them and see them
  pass.
- [ ] **Step 5:** Commit: `Manager LAN API, pairing, discovery`.

### Task 8: Worker agent

**Files:**
- Create: `kiloframe/worker/agent.py`
- Test: `tests/test_agent.py`, `tests/fixtures/fake_renderer.py`

**Interfaces:**
- Consumes: `ManagerClient` (Task 7), `renderers.get` (Task 4), `match.pick_install`
  (Task 6), `paths.inside_roots` / `check_access` (Task 3), `hw` (Task 5),
  `energy.collect` (Task 9; until then a stub returning None).
- Produces: `WorkerAgent(client_factory, settings_fn)` with `.start()`, `.stop()`,
  `.status() -> dict` (state: idle|rendering|paused|no-manager|updating, task,
  progress) and `.pause(on: bool)`.
- Behaviour:
  - Loop: `hello` every 10 minutes and on start. When idle: `tasks/next` every 5 s.
  - It validates the TaskSpec locally: scene and output inside the roots, renderer
    known, install found. It builds argv with `command()`.
  - It creates the output folder. If that fails, it calls `fail(reason="Can't write
    to <folder>")` without starting the process.
  - It starts the process at below-normal priority, inside a Windows Job object
    (kill-on-close) so cancel kills the whole tree. stdout and stderr go to a line
    reader.
  - It sends a heartbeat every 10 s with the latest Progress and new lines (at most
    500 lines per beat). A `"cancel"` reply kills the job object.
  - On each `saved`, it makes a 320 px JPEG with Pillow (PNG/JPG/TIFF/BMP; skips
    others) and posts it.
  - Exit code 0 with all expected outputs → `finish(energy)`. Otherwise `fail(reason =
    last error line, oom = any is_oom line)`.
  - Tests inject a `renderer_override` that runs `fake_renderer.py`, which prints
    Blender-style lines and writes PNGs.

- [ ] **Step 1:** Tests (with a real Manager from Task 7 on an ephemeral port and the
  fake renderer):
  - `test_task_runs_to_done_with_thumbs`: a 4-frame job, chunk 2 → both tasks done,
    4 thumbnails stored, log file has lines.
  - `test_cancel_kills_process_tree`: the fake renderer sleeps 60 s; `cancel_job`
    while it runs → no process is left within 15 s (`psutil.pid_exists` False for the
    child and grandchild).
  - `test_unwritable_output_fails_clearly` (Review Focus 3): output under a file path
    (not a folder) → the task fails with a reason that starts with `Can't write to`,
    and the renderer was never started.
  - `test_scene_outside_roots_refused`: a scene outside the roots → fail reason
    contains `outside the shared folders`.
  - `test_oom_reported`: the fake renderer prints `CUDA error: Out of memory`, exit 1
    → the task's last failure has `oom=True`.
- [ ] **Steps 2–4:** Run them and see them fail, implement, run them and see them
  pass.
- [ ] **Step 5:** Commit: `Worker agent: run, report, cancel, thumbnails`.

### Task 9: Cost from Kilowatcher

**Before starting:** message the PowerCost session (`local_30d56a7e-012d-402b-a366-
37ac22b10fd1`) with the exact Kilowatcher change below, and wait for its OK. It owns
`D:\PowerCost` and may do the Kilowatcher half itself.

**Files (Kilowatcher, `D:\PowerCost`):** modify `kilowatcher/sampler.py`
(`_label`/sample: tagged keys), `kilowatcher/db.py` (table + flush + prune),
`kilowatcher/server.py` (endpoint); test `tests/test_kiloframe_energy.py`.
**Files (Kiloframe):** create `kiloframe/energy.py`; test `tests/test_energy.py`.

**Interfaces:**
- Kilowatcher:
  - For processes named `blender.exe`, `UnrealEditor-Cmd.exe` or `UnrealEditor.exe`
    whose cmdline contains `--kiloframe-task=<tag>` (tag `[A-Za-z0-9_-]{1,64}`), the
    sampler also adds that process's CPU and GPU watts under key `kiloframe:<tag>`.
    It flushes them into `app_minute(minute TEXT 'YYYY-MM-DD HH:MM', key TEXT,
    cpu_wh REAL, gpu_wh REAL, PRIMARY KEY(minute, key))`, plus one row per minute
    with key `"(base)"` holding base Wh and `"(active)"` holding total active CPU+GPU
    Wh. Rows older than 90 days are pruned daily.
  - `GET /api/kiloframe/energy?since=<unix>` on 127.0.0.1:8787 with the existing
    Host check. It returns `{"version", "currency", "symbol", "price_per_kwh",
    "tasks": {tag: {"cpu_wh", "gpu_wh", "base_share_wh", "first", "last"}}}`.
    `base_share_wh` is computed per minute as base × task active / minute active
    (§9).
- Kiloframe: `energy.collect(tag: str, since: float, port: int = 8787) -> dict | None`
  (None if Kilowatcher is unreachable, returns 404, or has no data for the tag);
  `energy.cost(e: dict, price_per_kwh: float) -> dict` → `{"kwh", "cost",
  "render_kwh", "base_kwh"}`; `energy.job_totals(tasks: list[dict]) -> dict` (job
  total, per worker, per frame = task kWh / frames in the task; tasks without energy
  are counted in `unmeasured_tasks`, never as 0).

- [ ] **Step 1:** Tests:
  - (Kilowatcher) `test_tagged_process_booked_under_task_key`: a fake sample with a
    `blender.exe` whose cmdline has `--kiloframe-task=42` → `kiloframe:42` gets its
    watts, and `blender.exe` still gets them in `app_daily`.
  - (Kilowatcher) `test_endpoint_base_share`: one minute with base 1.0 Wh, active
    4.0 Wh, task 1.0 Wh → `base_share_wh == 0.25`.
  - `test_collect_returns_none_when_kilowatcher_down` (Review Focus 4): port with no
    listener → None, and `job_totals` with that task → `unmeasured_tasks == 1` and no
    `kwh` key for that worker.
  - `test_cost_maths`: 500 Wh render + 100 Wh base at 8.5/kWh → kwh 0.6, cost 5.1.
  - `test_collect_against_fake_kilowatcher`: a fake server returns the JSON above →
    the task's dict matches.
- [ ] **Steps 2–4:** Run them and see them fail, implement both halves, run them and
  see them pass (both test suites: `D:\PowerCost` `pytest -q` and Kiloframe).
- [ ] **Step 5:** Commit in each repo separately (Kilowatcher: `Kiloframe per-task
  energy endpoint`; only if the PowerCost session agreed I commit there).

### Task 10: Local UI and roles wired together

**Files:**
- Create: `kiloframe/ui_server.py`, `kiloframe/static/index.html` (copy the logos into
  `static/`); modify `kiloframe/app.py`
- Test: `tests/test_ui_server.py`

**Interfaces:**
- Consumes: everything above.
- Produces local JSON endpoints (Host must be `127.0.0.1:8789` or `localhost:8789`;
  POST needs `application/json`; same checks as Kilowatcher's `server.py`):
  `GET /api/state` (role, onboarded, worker status, manager status, version),
  `GET /api/jobs`, `GET /api/jobs/<id>` (tasks, frame strip, log tail of the
  selected task, thumbnail URLs, cost), `GET /api/thumbs/<job>/<file>`,
  `GET /api/workers` (caps, hw, versions, state, shared-drive state),
  `POST /api/jobs` (the job form: validates with the renderer and match; returns
  `{"problems": [...], "suggest_version": ...}` or `{"job_id"}`),
  `POST /api/jobs/<id>/{pause,resume,cancel,priority}`, `POST /api/tasks/<id>/requeue`,
  `POST /api/settings`, `POST /api/pair/code` (Manager: new code),
  `POST /api/pair/join {host, code}` (Worker), `POST /api/pick-file` (native file
  dialog via `webview.windows[0].create_file_dialog`; returns UNC via `to_unc`).
- UI pages:
  - First run: role, primary app (Blender/Unreal; Maya, 3ds Max and Cinema 4D greyed
    "coming later"), start with Windows, auto update.
  - **Queue:** a job list with state, progress bar, ETA, kWh and cost.
  - **Job:** a frame strip coloured by state, a thumbnail grid, task table, live log
    and a cost card (total, per PC, per frame, base share line, "not measured" note).
  - **Workers:** one card per PC with version, apps, hardware, shared-drive state,
    "Update all PCs" and pause.
  - **Settings:** shared roots, render on this PC, device, GPU-busy apps, scripts,
    pairing.
  - Plain words throughout; no command lines shown.
- `app.py` starts: the Manager (if the role is manager or both), the Worker (if worker
  or both), the UI server, the updater (Task 12), the tray (Open, Pause rendering on
  this PC, Check for updates, Quit) and the window. The close button hides to the
  tray.

- [ ] **Step 1:** Tests: `test_host_check` (a bad Host → 403);
  `test_submit_job_validation` (a scene outside the roots → `problems` non-empty, no
  job created); `test_submit_job_suggests_version` (file 4.2, farm has 5.1 →
  `suggest_version == "5.1"`).
- [ ] **Step 2–4:** Run them and see them fail, implement, run them and see them
  pass. Then open `http://127.0.0.1:8789` in the browser pane (dev run, `--role
  both`), check each page in light and dark, and fix what looks off.
- [ ] **Step 5:** Commit: `UI: queue, job, workers, settings, first run`.

### Task 11: Automatic shared-drive setup

**Files:**
- Create: `kiloframe/shares.py`; modify `ui_server.py` (endpoints), `worker/agent.py`
  (run `ensure_roots` after pairing and on start)
- Test: `tests/test_shares.py`

**Interfaces:**
- Produces: `status(roots: list[str], letters: dict) -> list[dict]` (per root:
  `{"root", "letter", "connected", "read", "write", "problem"}`; `problem` in plain
  words);
  `connect(root: str, letter: str | None, prompt=True) -> dict` uses
  `win32wnet.WNetAddConnection2` with `CONNECT_UPDATE_PROFILE`. On
  `ERROR_ACCESS_DENIED`/`ERROR_LOGON_FAILURE` it calls `CredUIPromptForWindowsCredentials`
  through ctypes and retries with `CONNECT_INTERACTIVE`, so Windows stores the
  password. If the letter is taken by another path, it connects with no letter and
  reports `letter=None`.
  `ensure_roots(roots, letters) -> list[dict]` (connects any root that isn't
  reachable);
  `share_folder(folder: str, name: str) -> dict` (Manager only, on a user click: runs
  `New-SmbShare -Name <name> -Path <folder> -FullAccess <DOMAIN\user>` elevated
  through `ShellExecuteW(..., "runas", "powershell", ...)`, waits, then verifies
  `\\<this PC>\<name>`).
- Never store or log a password. Kiloframe code never handles one: the prompt is
  Windows'.

- [ ] **Step 1:** Tests:
  - `test_status_reports_reachable_root` (skipped unless `\\192.168.1.240\e` is
    reachable): connected and read True.
  - `test_letter_taken_falls_back_to_unc`: mock `WNetGetConnection` saying `Z:` →
    `\\other\x` → `connect` is called with no letter and the result has
    `letter=None`.
  - `test_access_denied_prompts_once`: mock `WNetAddConnection2` to raise 5 then
    succeed → the prompt function is called once.
  - `test_share_folder_command`: the built PowerShell command quotes a folder with
    spaces and uses `-FullAccess` with the current user, never `Everyone`.
- [ ] **Steps 2–4:** Run them and see them fail, implement, run them and see them
  pass. Don't run `share_folder` for real.
- [ ] **Step 5:** Commit: `Automatic shared-drive setup`.

### Task 12: Farm updates (GitHub for the Manager, LAN for workers)

**Files:**
- Create: `kiloframe/updater.py` (from Kilowatcher's, including its
  `asset`-manifest change), `tools/release.py` (from Kilowatcher's: `keygen`, `repo`,
  `bump`, `sign`; key dir `%USERPROFILE%\.kiloframe-release\`; app id `"kiloframe"`;
  assets `Kiloframe.exe` and `Kiloframe-update.exe`); modify `manager/api.py`
  (`update/manifest`, `update/exe`) and `worker/agent.py` (update between tasks).
- Test: `tests/test_updater.py`

**Interfaces:**
- Produces: `Updater(source: Callable[[], tuple[bytes, bytes, Callable[[], bytes]]])`.
  It verifies the manifest against `update_pubkey.txt`, checks the exe SHA-256 and
  size, then swaps and restarts (`--wait-for-pid`, `--hidden`).
  `github_source()` and `manager_source(client)` are the two sources. The Manager
  serves the manifest and signature bytes it verified, plus its own exe (only when
  frozen and the exe matches the manifest's SHA-256).
- The worker checks the Manager's `version` in the `hello` reply. If it differs, it
  updates through `manager_source` after the current task. If that fails, it falls
  back to `github_source`. Until then it takes no tasks.
- `POST /api/v1/...` adds `update_all` (Manager UI) → every worker updates within a
  minute (its next hello carries `update: true`).

- [ ] **Step 1:** Tests: copy and adapt Kilowatcher's updater tests (good update,
  tampered manifest, swapped exe, same-size swapped exe, wrong key, unexpected asset
  name), plus:
  - `test_worker_updates_from_manager`: a fake Manager serves a signed 9.9.9 →
    `Updater(manager_source)` gets to `ready`.
  - `test_fake_manager_cannot_push`: a manifest signed with another key → `error`,
    exe unchanged.
  - `test_worker_waits_for_task_end`: an agent in `rendering` with an update pending →
    no install until the task finishes.
- [ ] **Steps 2–4:** Run them and see them fail, implement, run them and see them
  pass.
- [ ] **Step 5:** Commit: `Signed updates from GitHub and from the Manager`.

### Task 13: Build, end-to-end Blender render, README

**Files:**
- Create: `build.ps1` (from Kilowatcher's: `--onefile --windowed --name Kiloframe`,
  icon, version file, bundles `static`, `update_pubkey.txt` and `release.json` when
  present), `run_kiloframe.py`, `version_info.txt`, `README.md`,
  `tests/test_e2e_blender.py`
- Modify: none

- [ ] **Step 1:** `test_e2e_blender` (marked `e2e`; skipped without Blender or the
  share):
  - Generate the test scene into `\\192.168.1.240\e\Kiloframe\test\e2e-<date>\`.
  - Start a Manager and two workers in-process: this PC's worker plus a second one
    with its own data dir, both on loopback.
  - Submit frames 1–4, chunk 2, device `cpu`, and wait at most 10 minutes.
  - Assert: 4 PNGs exist; the two tasks are done, by two different workers; the job
    page shows 4 thumbnails; each task has energy (if Kilowatcher with Task 9 is
    running) or `unmeasured`.
- [ ] **Step 2:** Run `pytest -m e2e -v`. Expected: PASS. Check GPU training's
  `nvidia-smi` utilization stays ~100% throughout (no GPU use by the render).
- [ ] **Step 3:** Run `build.ps1`, start `dist\Kiloframe.exe`, go through the first
  run, submit the same job from the UI, and look at the result in the native window
  (screenshot for the user). Check the tray, the autostart toggle and the single
  instance.
- [ ] **Step 4:** Write the README for non-technical users: what it is, install,
  first run, adding a PC (pairing code), shared drives, first Blender job, costs and
  Kilowatcher, updates, privacy, MIT and trademark note.
- [ ] **Step 5:** Commit: `Build, end-to-end Blender test, README`.

### Task 14: Unreal renderer

**Files:**
- Create: `kiloframe/renderers/unreal.py`, `kiloframe/renderers/unreal_exec.py`
  (Python run inside UE), `tools/make_test_uproject.py`
- Test: `tests/test_unreal.py`

**Interfaces:**
- Produces an Unreal `Renderer`:
  - `detect()` reads `%PROGRAMDATA%\Epic\UnrealEngineLauncher\LauncherInstalled.dat`
    plus `D:\Unreal Engines\UE_*` and returns `Install(app="unreal", version="5.8",
    exe=".../Engine/Binaries/Win64/UnrealEditor-Cmd.exe", devices=["GPU"])`.
  - `file_version(uproject)` reads `EngineAssociation`.
  - `JobSpec.options`: `map`, `sequence`, `preset` (asset paths).
  - `split()`: chunks by frame range when `options["chunk_frames"]` is on, else one
    task.
  - `command()` → `[exe, uproject, map, "-game", f"-LevelSequence={seq}",
    f"-MoviePipelineConfig={preset}", "-windowed", "-log", "-stdout",
    "-unattended", "-nosplash", "-NoLoadingScreen", "-ResX=1280", "-ResY=720",
    f"-ExecutePythonScript={unreal_exec_path} {json}",
    f"--kiloframe-task={tag}"]`. `unreal_exec.py` applies the custom start and end
    frame from the JSON to the preset's output setting. If that doesn't take effect
    with `-game`, the builder switches Unreal to one task per job, notes it in the
    README, and drops the range args.
  - `parse_line` understands MRQ's `LogMovieRenderPipeline: ... Frame X/Y` and
    `Saved`-style lines (captured from a real run into
    `tests/fixtures/unreal_log.txt`).
- Unreal tasks always need the GPU, so they are not eligible while `gpu_busy`, unless
  the job has `options["ignore_gpu_busy"]`. That option is used only for the
  approved test run here.

- [ ] **Step 1:** Tests: `test_unreal_command_args`, `test_detect_local_ue`
  (skipped without UE), `test_parse_fixture_log`,
  `test_unreal_not_eligible_when_gpu_busy`.
- [ ] **Step 2:** Make a minimal UE 5.8 project with `make_test_uproject.py`: a
  blank map, one 24-frame level sequence with a moving cube and camera, and an MRQ
  preset writing 640×360 PNGs. Put it in `\\192.168.1.240\e\Kiloframe\test\ue\`.
- [ ] **Step 3:** Implement, run it once for real (approved: short, small), capture
  the log fixture, and run the tests. Expected: PASS and 24 PNGs (or the documented
  fallback).
- [ ] **Step 4:** Commit: `Unreal Movie Render Queue renderer`.

### Task 15: Landing page and GitHub (only with the user's yes)

**Files:**
- Create: `site/index.html`, `site/privacy.html`, `site/terms.html`, `site/CNAME`
  (`kiloframe.thezenithstudio.com`), `.github/workflows/pages.yml` (copied from
  Kilowatcher's)

- [ ] **Step 1:** Build the site from Kilowatcher's `site/`: same tokens and
  structure, with Kiloframe text (farm, Blender + Unreal, cost per job, any number of
  PCs), screenshots from Task 13, and a download button for the latest release.
  Preview it in the browser pane, light and dark.
- [ ] **Step 2:** Ask the user to create the empty repo
  `The-Zenith-AVGC-XR-LLP/Kiloframe` (no `gh` here) and to say whether it's public.
  On their yes, add the remote and push `main`. Run `tools/release.py repo
  The-Zenith-AVGC-XR-LLP/Kiloframe` and `keygen` (back up the key), and commit
  `update_pubkey.txt` and `release.json`.
- [ ] **Step 3:** Tell the user the DNS record to add (CNAME
  `kiloframe` → `the-zenith-avgc-xr-llp.github.io`) and to enable Pages. The first
  signed release is a separate yes.
- [ ] **Step 4:** Commit: `Landing page`.
