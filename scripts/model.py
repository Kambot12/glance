"""Install, switch and run the local vision model glance talks to.

    python scripts/model.py list             sizes, what fits, what is installed
    python scripts/model.py install          the size recommended for this machine
    python scripts/model.py install 4b       a size of your choice (2b 4b 8b 30b)
    python scripts/model.py use 8b           switch to another size (installs it if needed)
    python scripts/model.py start | stop | status
    python scripts/model.py remove 4b        delete a size's files

`install` does everything between "pick a size" and "glance gets answers":
downloads llama.cpp and the model (resumable, checksum-verified), locks the
server with an API key and same-origin CORS, and points config.yaml at it
with provider.local_server on - so from then on starting glance starts the
model server too.
"""
from __future__ import annotations

import argparse
import shutil
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from glance import local_model as lm  # noqa: E402
from glance.hardware import TIERS, describe, detect, recommend, tier  # noqa: E402


#: What each size is like to use, for the choice in the installer.
GOOD_FOR = {
    "2b": "fast on small machines; summaries and reading text, simple maths",
    "4b": "noticeably better at reasoning, maths and code",
    "8b": "what glance's prompts are tuned on; strong all round",
    "30b": "the smartest; needs a big machine",
}


def cmd_list(_args) -> int:
    hw = detect()
    rec = recommend(hw)
    state = lm.State.load()
    print("Your machine")
    for line in describe(hw):
        print(f"  {line}")
    print(f"  Model runs on  {rec.runs_on}")
    print(f"\nRecommended: {rec.tier.short}" + ("" if rec.fits else "  (tight - close other apps)"))
    for r in rec.reasons:
        print(f"  - {r}")
    print("\nAvailable models (bigger is smarter, and slower):")
    print("       size  download  needs RAM")
    for t in TIERS:
        marks = []
        if t == rec.tier:
            marks.append("RECOMMENDED")
        elif t.peak_gb > rec.budget_gb:
            marks.append("too big for this machine - it would swap and crawl")
        if lm.installed(t):
            marks.append("installed")
        if state and state.model == t.model:
            marks.append("in use")
        pointer = " -> " if t == rec.tier else "    "
        print(f"  {pointer} {t.short:4}  {t.disk_gb:5.1f} GB  ~{t.peak_gb:4.1f} GB  "
              f"{GOOD_FOR.get(t.short, '')}")
        if marks:
            print(f"                                  [{', '.join(marks)}]")
    return 0


def _install(t, *, start: bool, cpu: bool) -> int:
    rec = recommend(detect())
    if t.peak_gb > rec.tier.peak_gb:
        print(f"note: {t.short} wants ~{t.peak_gb} GB; this machine suits {rec.tier.short}. "
              "It will run, but slowly if it has to swap.")
    lm.stop()  # a running server holds the old model
    if lm.health() != "down":
        print(f"port {lm.PORT} is held by a model server glance did not start (or by "
              "another program). Close it - or restart the computer - and run this again.")
        return 1
    state = lm.install(t, ROOT, timeout_s=rec.timeout_s, max_edge=rec.max_edge,
                       prefer_gpu=not cpu)
    print(f"\nlinked: config.yaml -> http://{lm.HOST}:{lm.PORT}/v1 ({t.model}), "
          f"key in .env as {lm.KEY_ENV}, port locked to this machine")
    if start:
        return cmd_start(None, state)
    return 0


def cmd_install(args) -> int:
    t = tier(args.size) if args.size else recommend(detect()).tier
    return _install(t, start=not args.no_start, cpu=args.cpu)


def cmd_use(args) -> int:
    return _install(tier(args.size), start=True, cpu=args.cpu)


def cmd_start(_args, state: lm.State | None = None) -> int:
    status = lm.health()
    if status == "other":
        print(f"port {lm.PORT} is taken by another program; stop it and run this again")
        return 1
    if status in ("ready", "loading"):
        print(f"model server already {status}")
        return 0
    print(lm.ensure_running())
    print("waiting for the model to load...", flush=True)
    if lm.wait_ready():
        print(f"ready: {(state or lm.State.load()).model} on http://{lm.HOST}:{lm.PORT}")
        return 0
    print(f"the server did not come up; see {lm.log_file()}")
    return 1


def cmd_stop(_args) -> int:
    if lm.stop():
        print("model server stopped")
        return 0
    print("no model server started by glance is running")
    return 0


def cmd_status(_args) -> int:
    state = lm.State.load()
    print(f"server : {lm.health()} on http://{lm.HOST}:{lm.PORT}")
    if state:
        print(f"model  : {state.model} ({'GPU' if state.gpu else 'CPU'})")
        print(f"files  : {Path(state.model_path).parent}")
    else:
        print("model  : none installed (python scripts/model.py install)")
    print(f"log    : {lm.log_file()}")
    return 0


def cmd_remove(args) -> int:
    t = tier(args.size)
    state = lm.State.load()
    if state and state.model == t.model:
        print(f"{t.short} is in use; switch first:  python scripts/model.py use <size>")
        return 1
    d = lm.models_dir() / t.gguf
    if d.exists():
        shutil.rmtree(d)
        print(f"removed {d}")
    else:
        print(f"{t.short} is not installed")
    return 0


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    sub = ap.add_subparsers(dest="cmd")
    sub.add_parser("list")
    p = sub.add_parser("install")
    p.add_argument("size", nargs="?", help="2b, 4b, 8b or 30b (default: recommended)")
    p.add_argument("--no-start", action="store_true", help="do not start the server")
    p.add_argument("--cpu", action="store_true", help="never use the GPU build")
    p = sub.add_parser("use")
    p.add_argument("size")
    p.add_argument("--cpu", action="store_true")
    sub.add_parser("start")
    sub.add_parser("stop")
    sub.add_parser("status")
    p = sub.add_parser("remove")
    p.add_argument("size")
    args = ap.parse_args(argv)
    handlers = {
        "list": cmd_list, "install": cmd_install, "use": cmd_use, "start": cmd_start,
        "stop": cmd_stop, "status": cmd_status, "remove": cmd_remove, None: cmd_list,
    }
    try:
        return handlers[args.cmd](args)
    except (RuntimeError, ValueError) as e:
        print(f"error: {e}", file=sys.stderr)
        return 1
    except KeyboardInterrupt:
        print("\ninterrupted; run the same command again to resume")
        return 130


if __name__ == "__main__":
    raise SystemExit(main())
