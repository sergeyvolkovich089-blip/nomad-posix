#!/usr/bin/env python3
"""The build steps that are more than one command. Ninja runs them
(build/configure.py writes the calls); each reads the named inputs and
writes the named outputs."""

import argparse
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys

sys.dont_write_bytecode = True

sys.path.append(str(Path(__file__).resolve().parents[1] / "user-servers/libc"))

import contents
import fetch
import ports
from common import USER, BuildError, clean_env, sync_tree, write_if_changed


def quiet(command, cwd, env, outputs):
    """Runs a tool with its own freshness check on every build. What it
    prints is shown if it rebuilt an output or failed."""
    before = [p.stat().st_mtime_ns if p.exists() else None for p in outputs]
    done = subprocess.run(command, cwd=cwd, env=env, stdout=subprocess.PIPE, stderr=subprocess.STDOUT)
    after = [p.stat().st_mtime_ns if p.exists() else None for p in outputs]
    if done.returncode or before != after:
        sys.stdout.buffer.write(done.stdout)
        sys.stdout.flush()
    if done.returncode:
        sys.exit(done.returncode)
    if None in after:
        raise BuildError(f"{command[0]} не создал {outputs[after.index(None)]}")


def cargo(args):
    env = dict(pair.split("=", 1) for pair in args.env)
    quiet(args.command, args.cwd, clean_env(CARGO_TARGET_DIR=args.target_dir.resolve(), CARGO_TERM_COLOR="never", **env),
          [p.resolve() for p in args.out])


def stamp(path, changed):
    if changed or not path.exists():
        path.write_text("")


def libc_headers(args):
    """Generates the headers aside and takes over the ones that differ."""
    scratch = args.out / "generated"
    fresh = scratch / "include"
    subprocess.run([sys.executable, "-B", USER / "libc/contents.py", scratch / "stage", fresh, args.out / "gaps.txt"],
                   check=True)
    files = {str(p.relative_to(fresh)): p for p in fresh.rglob("*") if p.is_file()}
    stamp(args.out / "headers.stamp", sync_tree(args.out / "include", files))


def sdk(args):
    """The SDK for C and POSIX without its libraries: headers and drivers.
    The graph links lib/*.a and lib/crt1.o into place."""
    files = {}

    def tree(source, dest, skip=()):
        for path in sorted(source.rglob("*")):
            if path.is_file() and path.name not in skip:
                files[f"{dest}/{path.relative_to(source)}"] = path

    tree(args.libc_include, "include")
    files["include/nomad.h"] = USER.parent / "kernel/userspace/libuserspace/include/nomad.h"
    # The wire headers; session.h is libposix's C transport, not libc's.
    tree(USER / "include/nomad", "include/nomad", skip=("session.h",))
    tree(USER / "libwayland/c/include", "include")
    tree(USER / "libposix/include", "posix/include", skip=("README",))
    toolchain = USER / "tools/toolchain"
    for name in ("nomad-clang", "nomad-cc", "nomad-posix-cc"):
        files[f"bin/{name}"] = toolchain / name
    files["bin/nomad-posix-ld"] = toolchain / "nomad-posix-cc"
    files["lib/libc.exports"] = contents.shared_exports().encode()
    # Owned by the graph: kept.
    for name in ("crt1.o", "crt1-shared.o", "libc.a", "libc.so", "libmalloc.a", "libposix.a", "libposix.so"):
        if (lib := args.out / "lib" / name).is_file():
            files[f"lib/{name}"] = lib
    changed = sync_tree(args.out, files)
    for path in (args.out / "bin").iterdir():
        path.chmod(0o755)
    stamp(args.stamp, changed)


def volume(args):
    """The tree that goes onto the root volume."""
    sync_tree(args.out, json.loads(args.plan.read_text()))
    args.stamp.write_text("")


def archive(args):
    """A Rust static library with C objects added."""
    part = args.out.with_name(f".{args.out.name}.part")
    shutil.copyfile(args.base, part)
    subprocess.run([args.zig, "ar", "rs", part, *args.objects], check=True, stderr=subprocess.DEVNULL)
    part.replace(args.out)


def fetch_source(args):
    fetch.archive(json.loads(args.source))


def port(args):
    work = args.dir.resolve() / "work"
    sdk_dir = args.sdk.resolve()
    if args.phase == "prepare":
        ports.prepare(args.name, work, sdk_dir, args.zig)
        (args.dir / "prepared.stamp").write_text("")
    else:
        ports.build(args.name, work, sdk_dir, args.zig, args.dir.resolve() / "files")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    steps = parser.add_subparsers(required=True)

    def step(function, *paths, **kinds):
        p = steps.add_parser(function.__name__.replace("_", "-"))
        p.set_defaults(run=function)
        for name in paths:
            p.add_argument(f"--{name.replace('_', '-')}", type=Path, required=True)
        for name, options in kinds.items():
            p.add_argument(name if options.pop("positional", False) else f"--{name.replace('_', '-')}", **options)

    many = {"positional": True, "nargs": "*"}
    step(cargo, "cwd", "target_dir", out={"type": Path, "action": "append", "required": True},
         env={"action": "append", "default": []}, command=dict(many))
    step(libc_headers, "out")
    step(sdk, "out", "stamp", "libc_include")
    step(volume, "out", "plan", "stamp")
    step(archive, "out", "base", zig={"required": True}, objects={**many, "type": Path})
    step(fetch_source, source={"positional": True})
    step(port, "dir", "sdk", zig={"required": True}, phase={"choices": ("prepare", "build"), "required": True},
         name={"required": True})
    args = parser.parse_args()
    try:
        args.run(args)
    except (BuildError, OSError) as error:
        sys.exit(f"Ошибка: {error}")
    except subprocess.CalledProcessError as error:
        sys.exit(error.returncode or 1)


if __name__ == "__main__":
    main()
