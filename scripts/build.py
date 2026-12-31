#!/usr/bin/env python3
"""Builds the POSIX layer of Nomad: the front door of the graph in out/build.ninja
(README.md)."""

import argparse
import fcntl
from pathlib import Path
import shutil
import subprocess
import sys

sys.dont_write_bytecode = True
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "build"))

from common import COMMON, OUT, ROOT, USER, BuildError, clean_env
import fetch
import ports
import toolchain


def check_host():
    tools = ["ninja", "objcopy", "cp"]
    for port in ports.names():
        tools += ports.load(port)["tools"]
    toolchain.check_tools(tools)
    try:
        import yaml  # noqa: F401  (the generator of libc's headers)
    except ImportError:
        raise BuildError("не хватает модуля Python: PyYAML") from None
    toolchain.check_rust()
    toolchain.zig()


def run(command, cwd=ROOT, **env):
    done = subprocess.run([str(c) for c in command], cwd=cwd, env=clean_env(**env))
    if done.returncode:
        raise SystemExit(done.returncode)


def ninja(target, args):
    command = ["ninja", "-f", "out/build.ninja", target]
    if args.jobs:
        command += ["-j", args.jobs]
    if args.verbose:
        command.append("-v")
    run(command)


def fetch_all():
    """Everything the build downloads: after it no network is needed."""
    for name in ports.names():
        for source in ports.load(name)["source"]:
            print(fetch.archive(source))
    run(["cargo", "fetch", "--locked"], cwd=USER)


def run_tests(args):
    """The tests that run on this machine: libposix over the real file server
    in memory, and the memory allocator under it."""
    command = ["cargo", "test", "--locked", "-p", "mimoza-libposix", "-p", "mimoza-libmalloc"]
    run(command + (["-j", args.jobs] if args.jobs else []), cwd=USER)


def main():
    parser = argparse.ArgumentParser(description="Сборка POSIX-слоя Nomad для x86_64")
    common = argparse.ArgumentParser(add_help=False)
    common.add_argument("-j", "--jobs", type=int, help="число параллельных задач")
    common.add_argument("-v", "--verbose", action="store_true", help="показывать команды целиком")
    tasks = parser.add_subparsers(dest="task", required=True)
    for name, text in (("posix", "библиотека и все порты: out/posix, как они лежат на корневом томе"),
                       ("sdk", "только заголовки, libc и libposix: out/common/sdk"),
                       ("smoke", "проверочные программы, которые запускают в Nomad: out/common/files"),
                       ("test", "тесты libposix на машине сборки"),
                       ("fetch", "заранее скачать всё для сборки без сети"), ("clean", "удалить out/")):
        tasks.add_parser(name, help=text, parents=[common])
    tasks.add_parser("port", help="один порт", parents=[common]).add_argument("name", choices=ports.names())
    args = parser.parse_args()

    if args.task == "fetch":
        toolchain.zig()
        toolchain.check_rust()
        return fetch_all()
    if args.task == "test":
        toolchain.check_rust()
        return run_tests(args)

    OUT.mkdir(exist_ok=True)
    with (OUT / ".lock").open("a") as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            print("Жду другую сборку в этом дереве…", flush=True)
            fcntl.flock(lock, fcntl.LOCK_EX)
        if args.task == "clean":
            for path in OUT.iterdir():
                if path.name != ".lock":
                    shutil.rmtree(path) if path.is_dir() and not path.is_symlink() else path.unlink()
            return
        check_host()
        run([sys.executable, "-B", ROOT / "build/configure.py"])
        target, place = {"posix": ("volume", OUT / "posix"), "sdk": ("sdk", COMMON / "sdk"),
                         "smoke": ("smoke", COMMON / "files")}.get(args.task) or (
                             f"port/{args.name}", COMMON / "ports" / args.name / "files")
        ninja(target, args)
        print(place.relative_to(ROOT))


if __name__ == "__main__":
    try:
        main()
    except (BuildError, OSError) as error:
        sys.exit(f"Ошибка: {error}")
    except subprocess.CalledProcessError as error:
        sys.exit(error.returncode if error.returncode > 0 else 1)
    except KeyboardInterrupt:
        sys.exit(130)
