#!/usr/bin/env python3
"""Writes out/build.ninja: the graph of the POSIX layer.

The inputs are data: build/components.toml (the test programs),
ports/*/recipe.toml and build/versions.toml. cargo and zig keep their own
dependency graphs: the graph runs them every time and goes on only from
outputs that changed.
"""

import hashlib
import json
from pathlib import Path
import shlex
import sys
import tomllib

sys.dont_write_bytecode = True

import fetch
import ports
import toolchain
from common import BUILD, COMMON, KERNEL, OUT, PORTS, ROOT, TARGET, USER, BuildError, write_if_changed

sys.path.append(str(USER / "libc"))


def rel(path):
    """Paths in the graph are relative to the root, where ninja runs."""
    path = Path(path)
    if not path.is_absolute():
        return str(path)
    path = Path(*_normal(path.parts))
    return str(path.relative_to(ROOT)) if path.is_relative_to(ROOT) else str(path)


def _normal(parts):
    out = []
    for part in parts:
        if part == "..":
            out.pop()
        else:
            out.append(part)
    return out


def esc(text):
    return str(text).replace("$", "$$").replace(" ", "$ ").replace(":", "$:")


def command(*words):
    """A shell command line. `$in`, `$out` and other ninja variables
    stay as they are."""
    return " ".join(str(w) if str(w).startswith("$") else shlex.quote(str(w)).replace("$", "$$") for w in words)


class Graph:
    def __init__(self):
        self.lines = []
        self.made = {}

    def rule(self, name, cmd, **options):
        self.lines.append(f"rule {name}\n  command = {cmd}")
        self.lines += [f"  {k} = {v}" for k, v in options.items()]
        self.lines.append("")

    def build(self, outputs, rule, inputs=(), implicit=(), order_only=(), **variables):
        """One edge; asking again for the same outputs is no error, the
        parts are shared. Returns the first output."""
        outputs = [rel(o) for o in ([outputs] if isinstance(outputs, (str, Path)) else outputs)]
        text = f"build {' '.join(map(esc, outputs))}: {rule}"
        for mark, paths in (("", inputs), (" |", implicit), (" ||", order_only)):
            if paths:
                text += mark + "".join(f" {esc(rel(p))}" for p in paths)
        text += "".join(f"\n  {k} = {v}" for k, v in variables.items())
        if outputs[0] in self.made:
            if self.made[outputs[0]] != text:
                raise BuildError(f"два способа собрать {outputs[0]}")
            return outputs[0]
        self.made[outputs[0]] = text
        self.lines += [text, ""]
        return outputs[0]

    def phony(self, name, *inputs):
        self.build(name, "phony", inputs)


def files_in(directory, *patterns):
    """Files below `directory` and the directories themselves: a new or
    a removed file changes its directory's mtime."""
    found = [p for pattern in patterns or ("*",) for p in directory.rglob(pattern) if p.is_file()]
    below = [p for p in directory.rglob("*") if p.is_dir()]
    return [directory, *sorted(p for p in below if p.name != "__pycache__"),
            *sorted(p for p in found if "__pycache__" not in p.parts)]


class Build:
    def __init__(self):
        self.g = Graph()
        self.parts = tomllib.loads((BUILD / "components.toml").read_text())
        self.zig = toolchain.zig(download=False)
        self.lib_dir = toolchain.zig_lib_dir(self.zig)
        # Files whose change means another graph.
        self.sources = [BUILD, *sorted(BUILD.glob("*.py")), *sorted(BUILD.glob("*.toml")), PORTS, USER / "libc/contents.py", USER / "libc/iso-c.txt"]

    # --- rules -------------------------------------------------------------

    def rules(self):
        g = self.g
        g.lines += ["ninja_required_version = 1.10", f"builddir = {rel(OUT)}", "",
                    # cargo locks its target directory anyway.
                    "pool cargo_user\n  depth = 1", "",
                    "pool port\n  depth = 1", ""]
        step = f"{shlex.quote(sys.executable)} -B build/steps.py"
        zig = shlex.quote(str(self.zig))
        cache = f"ZIG_GLOBAL_CACHE_DIR={shlex.quote(str(COMMON / 'zig-cache'))}"
        tools = f"env {cache} ZIG={zig} NOMAD_SDK={shlex.quote(str(COMMON / 'sdk'))}"
        clang = f"{tools} {rel(USER / 'tools/toolchain/nomad-clang')}"
        self.bundle = rel(COMMON / "cargo/user/release/nomad-bundle")
        g.rule("configure", f"{shlex.quote(sys.executable)} -B build/configure.py", generator=1, description="граф сборки")
        g.rule("step", f"env {cache} {step} $args", restat=1, description="$what $out")
        g.rule("cargo_user", f"{step} cargo --target-dir {rel(COMMON / 'cargo/user')} $args", restat=1, pool="cargo_user",
               description="CARGO $what")
        g.rule("port", f"env {cache} {step} port $args", pool="port", restat=1, description="ПОРТ $what")
        g.rule("libc_cxx", f"env {cache} {zig} clang -x c++ $flags -MD -MF $out.d -c $in -o $out", depfile="$out.d",
               deps="gcc", description="LIBC $in")
        g.rule("cc", f"{clang} compile $flags -MD -MF $out.d $in -o $out", depfile="$out.d", deps="gcc",
               description="CC $in")
        g.rule("compiler_rt", f"env {cache} {zig} build-obj -target x86_64-freestanding-none -O ReleaseSmall -fPIC -fcompiler-rt -femit-bin=$out.raw && objcopy --strip-symbol=__stack_chk_guard --strip-symbol=__stack_chk_fail $out.raw $out && rm -f $out.raw",
               description="COMPILER-RT $out")
        g.rule("link", f"{clang} $mode $in $libs -o $out", description="LINK $out")
        # `zig ar` adds to an archive that is there.
        g.rule("ar", f"rm -f $out && env {cache} {zig} ar rcs $out @$out.rsp", rspfile="$out.rsp", rspfile_content="$in",
               description="AR $out")
        g.rule("bundle", f"{self.bundle} $args", description="BUNDLE $out")
        g.rule("copy", "cp -f $in $out", description="COPY $out")
        # A phony edge without inputs: what depends on it always runs.
        g.build("always", "phony")

    def step(self, outputs, name, args, what, **edges):
        edges["implicit"] = [*edges.get("implicit", ()), BUILD / "steps.py", BUILD / "common.py"]
        return self.g.build(outputs, "step", args=f"{name} {command(*args)}", what=what, **edges)

    def make(self, output, name, args, inputs=()):
        """An edge of the build-bundle tool."""
        self.host_tool("build-bundle", "nomad-bundle")
        return self.g.build(output, "bundle", implicit=[*inputs, self.bundle], args=command(name, *args))

    # --- Rust --------------------------------------------------------------

    def cargo(self, output, cwd, args, env=None, rule="cargo_user", tool=("cargo", "build", "--locked"), implicit=(),
              order_only=()):
        words = ["--cwd", rel(cwd), "--out", rel(output)]
        for key, value in (env or {}).items():
            words.append(f"--env={key}={value}")
        return self.g.build(output, rule, implicit=["always", *implicit], order_only=order_only,
                            args=command(*words, "--", *tool, *args), what=Path(output).name)

    def host_tool(self, package, binary):
        return self.cargo(COMMON / "cargo/user/release" / binary, USER, ["--release", "-p", package, "--bin", binary])

    def rust_library(self, package, library):
        return self.cargo(COMMON / "cargo/user" / TARGET / "release" / library, USER,
                          ["--release", "-p", package, "--target", TARGET])

    # --- the libraries and their headers -----------------------------------

    def sdk(self):
        """Returns (the stamp of the headers and drivers, the libraries)."""
        import contents
        g, out, sdk = self.g, COMMON / "libc", COMMON / "sdk"
        overlay, vendor = contents.OVERLAY, contents.VENDOR
        headers = self.step(
            out / "headers.stamp", "libc-headers", ["--out", rel(out)], "HEADERS",
            implicit=[USER / "libc/contents.py", USER / "libc/iso-c.txt", *files_in(overlay / "include"),
                      *files_in(vendor / "include"), *files_in(vendor / "utils/hdrgen", "*.py")])
        flags = command(*map(self.local, contents.cflags(self.lib_dir / "include", out / "include")))

        def compile_cxx(source, pic=False):
            base, tag = (overlay, "nomad") if source.is_relative_to(overlay) else (vendor, "vendor")
            obj = out / ("pic" if pic else "obj") / tag / source.relative_to(base).with_suffix(".o")
            pic_flags = " -fPIC -ftls-model=global-dynamic" if pic else ""
            return g.build(obj, "libc_cxx", [source], implicit=[headers], flags=flags + pic_flags)

        objects = sorted(compile_cxx(s) for s in contents.contents()[2])
        self.sources += [p for p in files_in(overlay) if p.is_dir()]

        stamp = self.step(
            COMMON / "sdk.stamp", "sdk",
            ["--out", rel(sdk), "--stamp", rel(COMMON / "sdk.stamp"), "--libc-include", rel(out / "include")], "SDK",
            implicit=[headers, USER / "libc/contents.py", USER / "libc/iso-c.txt", KERNEL / "userspace/libuserspace/include/nomad.h",
                      *files_in(USER / "include/nomad"), *files_in(USER / "libwayland/c/include"), *files_in(USER / "libposix/include"),
                      *sorted((USER / "tools/toolchain").glob("nomad-*"))])
        self.sdk_stamp = stamp
        lib = sdk / "lib"
        self.libc = [g.build(lib / "crt1.o", "copy", [compile_cxx(contents.CRT1)], order_only=[stamp]),
                     g.build(lib / "libc.a", "ar", objects, order_only=[stamp])]
        # Shared native C runtime. The guard and the allocator are owned by
        # the early executable bootstrap, not copied into the DSO.
        startup = overlay / "startup"
        stack_chk = overlay / "src/__support/OSUtil/nomad/stack_chk.cpp"
        pic = [compile_cxx(source, pic=True) for source in contents.contents()[2] if source != stack_chk]
        pic.append(compile_cxx(startup / "shared-entry.cpp", pic=True))
        self.shared_crt = g.build(lib / "crt1-shared.o", "copy", [compile_cxx(startup / "crt1-shared.cpp")], order_only=[stamp])
        builtins = g.build(out / "compiler-rt-pic.o", "compiler_rt", implicit=[self.lib_dir / "compiler_rt.zig"])
        self.shared_libc = g.build(lib / "libc.so", "link", [*pic, builtins],
                                   mode=command("shared", "--soname", "libc.so", "--gc-sections", "--version-script", rel(lib / "libc.exports")),
                                   implicit=[stamp])
        # libwayland's variadic half goes into both Rust archives (the
        # Rust half is already in them: libwayland/c).
        wayland = self.object(USER / "libwayland/c/wayland-c.c",
                              ["-std=c11", "-O2", "-Wall", "-Wextra", "-Werror", "-Wno-unused-parameter"])
        musl = USER / "vendor/musl"
        ours = ["-std=c23", "-O2", "-Wall", "-Wextra", "-Werror"]
        theirs = ["-std=gnu17", "-O2", "-w", "-I", rel(musl / "shim"), "-include", rel(musl / "shim/nomad.h")]
        sources = [*((USER / f"libposix/c/{name}.c", ours) for name in ("names", "net", "exec", "unix")),
                   *((source, theirs) for source in sorted((musl / "src").glob("*.c")))]
        posix = [self.object(source, ["--posix", *flags]) for source, flags in sources]
        posix_pic = [self.object(source, ["--posix", "--pic", *flags, "-D__llvm_libc_errno=__nomad_posix_errno_slot"])
                     for source, flags in sources]
        self.libc.append(g.build(lib / "libposix.so", "link", posix_pic,
                                 mode="shared --soname libposix.so", implicit=[stamp]))
        for name, package, extra in (("libmalloc", "mimoza-libmalloc-c", [wayland]),
                                     ("libposix", "mimoza-libposix-c", [*posix, wayland])):
            base = self.rust_library(package, f"{name}.a")
            self.libc.append(self.step(
                lib / f"{name}.a", "archive", ["--out", rel(lib / f"{name}.a"), "--base", base, "--zig", self.zig, *extra],
                "AR", implicit=[base, *extra], order_only=[stamp]))
        return stamp, [*self.libc, self.shared_crt, self.shared_libc]

    @staticmethod
    def local(flag):
        """Compiler flags with the tree's paths made relative."""
        for prefix in ("-I", ""):
            if flag.startswith(f"{prefix}{ROOT}/"):
                return prefix + rel(flag[len(prefix):])
        return flag

    # --- C programs ----------------------------------------------------------

    def object(self, source, flags, include=()):
        """One object per source and set of flags, shared by all programs."""
        words = [*flags, *(f"-I{rel(USER / i)}" for i in include)]
        place = rel(source).removesuffix(".c").removesuffix(".cpp")
        if Path(place).is_absolute():  # zig's own libc++ sources
            place = f"zig/{Path(place).relative_to(self.lib_dir)}"
        variant = hashlib.sha256(json.dumps(words).encode()).hexdigest()[:8]
        obj = COMMON / "obj" / f"{place}.{variant}.o"
        return self.g.build(obj, "cc", [source], implicit=[self.sdk_stamp], flags=command(*words))

    def smoke(self, name, about):
        """A test program of `libposix`."""
        objects = [self.object(USER / source, [*self.parts["flags"], *(f"-D{d}" for d in about.get("define", ()))])
                   for source in about["sources"]]
        elf = self.g.build(COMMON / "programs" / name, "link", objects, mode=command("link", *about["link"]),
                           implicit=[self.sdk_stamp, *self.libc, self.shared_crt, self.shared_libc])
        libs = [self.shared_posix] if "--posix-shared" in about["link"] else []
        return self.trimmed(name, elf), self.app_manifest(
            name, about["grants"], libs, about.get("posix_root", False), about.get("plugin_dirs", ()))

    def plugin(self, name, about):
        objects = [self.object(USER / source, about["flags"]) for source in about["sources"]]
        return self.trimmed(name, self.g.build(COMMON / "programs" / name, "link", objects,
                                               mode=command("shared", "--soname", name), implicit=[self.sdk_stamp]))

    # --- a program on the volume ------------------------------------------------

    def trimmed(self, name, elf):
        out = rel(COMMON / "files" / name)
        return self.make(out, "trim", [elf, out], [elf])

    def app_manifest(self, name, grants, libs=(), posix_root=False, plugin_dirs=(), memory=None):
        """What srv-exec reads before it starts the program: its services, its
        libraries by their contents, its memory."""
        out = rel(COMMON / "files" / f"{name}.mf")
        words = [w for g in grants for w in ("--grant", g)] + [w for lib in libs for w in ("--lib", lib)]
        if posix_root:
            words += ["--fs-root", "posix"]
        if memory:
            words += ["--memory", str(memory)]
        words += [w for d in plugin_dirs for w in ("--plugin-dir", d)]
        return self.make(out, "manifest", [out, name, *words], [BUILD / "components.toml", *libs])

    def installed(self, name):
        """{path on the root volume: file} of a port."""
        recipe, built = self.port(name)
        prefix, (binary, *beside) = recipe["prefix"], recipe["files"]
        scoped = recipe.get("posix_root", False)
        libs = [self.shared_posix] if scoped else []
        files = {f"{prefix}/{binary}": self.trimmed(binary, built[binary]),
                 f"{prefix}/.forks/{binary}/nomad.manifest":
                     self.app_manifest(binary, recipe["grants"], libs, scoped, recipe.get("plugin_dirs", ()), recipe.get("memory"))}
        # `#!/its/path`: whoever starts programs starts the port's own and says
        # by which name it was asked for.
        if recipe.get("names"):
            script = COMMON / "files" / f"{name}.name"
            write_if_changed(script, f"#!/{prefix}/{binary}\n")
            files |= {f"{prefix}/{n}": rel(script) for n in recipe["names"]}
        return files | {f"{prefix}/{f}": built[f] for f in beside} | {
            f"system/posix/lib/{Path(lib).name}": lib for lib in libs}

    def volume(self):
        """out/posix: all of it as it lies on the root volume of Nomad."""
        files = {}
        for name in ports.names():
            files |= self.installed(name)
        plan = COMMON / "volume.json"
        write_if_changed(plan, json.dumps(files, indent=1, sort_keys=True))
        done = self.step(COMMON / "volume.stamp", "volume",
                         ["--out", rel(OUT / "posix"), "--plan", rel(plan), "--stamp", rel(COMMON / "volume.stamp")], "VOLUME",
                         implicit=[plan, *(files[k] for k in sorted(files))])
        self.g.phony("volume", done)

    # --- ports -----------------------------------------------------------------

    def fetch(self, source):
        path = fetch.path_of(source)
        if path.exists():
            return str(path)
        return self.step(path, "fetch-source", [json.dumps(source, sort_keys=True)], "FETCH")

    def port(self, name):
        """(the recipe, {file name: path}) of a port."""
        recipe, place = ports.load(name), COMMON / "ports" / name
        stamp = self.sdk_stamp
        libs = [*self.libc, self.shared_crt, self.shared_libc]
        archives = [self.fetch(s) for s in recipe["source"]]
        own = [*files_in(PORTS / name), BUILD / "ports.py"]
        args = command("--dir", rel(place), "--sdk", rel(COMMON / "sdk"), "--zig", self.zig, "--name", name)
        prepared = self.g.build(place / "prepared.stamp", "port", implicit=[*own, *archives, stamp], order_only=libs,
                                args=f"{args} --phase prepare", what=f"{name}: подготовка")
        files = {f: rel(place / "files" / f) for f in ports.outputs(recipe)}
        self.g.build(list(files.values()), "port", implicit=[prepared, *libs], args=f"{args} --phase build",
                     what=f"{name}: сборка")
        self.g.phony(f"port/{name}", *files.values())
        return recipe, files

    def write(self):
        self.rules()
        stamp, libs = self.sdk()
        self.g.phony("sdk", stamp, *libs)
        self.shared_posix = self.trimmed("libposix.so", rel(COMMON / "sdk/lib/libposix.so"))
        self.volume()
        self.g.phony("smoke", *(f for name, about in self.parts["program"].items() for f in self.smoke(name, about)),
                     *(self.plugin(name, about) for name, about in self.parts["plugin"].items()))
        for name in ports.names():
            self.sources += [PORTS / name, PORTS / name / "recipe.toml"]
        self.g.build(OUT / "build.ninja", "configure", implicit=list(dict.fromkeys(self.sources)))
        OUT.mkdir(exist_ok=True)
        (OUT / "build.ninja").write_text("\n".join(self.g.lines) + "\n")


def main():
    Build().write()


if __name__ == "__main__":
    try:
        main()
    except BuildError as error:
        sys.exit(f"Ошибка: {error}")
