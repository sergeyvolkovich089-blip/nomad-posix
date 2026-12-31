# POSIX для Nomad

Слой совместимости операционной системы [Nomad](https://github.com/sergeyvolkovich089-blip/nomad) с Unix: библиотека `libposix` и программы, которые на ней работают. Сама Nomad не похожа на Unix: программа видит только то, на что ей дали право, а обычных `open`, `fork` и сигналов в ядре нет. Их даёт `libposix`, поверх серверов системы.

```sh
python3 scripts/build.py posix
```

Готовое окажется в `out/posix`, так, как лежит на корневом томе Nomad:

| Порт | Что это | Где |
| --- | --- | --- |
| [busybox](ports/busybox/recipe.toml) 1.38.0 | `sh`, `tar`, `grep`, `sed`, `awk`, `vi`, `gzip` и ещё около ста команд | `system/posix/bin` |
| [make](ports/make/recipe.toml) 4.4.1 | GNU make | `system/posix/bin` |
| [gnu-hello](ports/gnu-hello/recipe.toml) 2.10 | образец порта с общей `libposix.so` | `system/posix/bin`, `system/posix/lib` |
| [lynx](ports/lynx/recipe.toml) 2.9.2 | текстовый браузер, с ncurses | `apps/lynx` |
| [jove](ports/jove/recipe.toml) 5.0.0 | редактор | `apps/jove` |
| [nethack](ports/nethack/recipe.toml) 3.6.7 | игра | `games/nethack` |

Рядом с каждой программой, в `.forks/<программа>/nomad.manifest`, лежит её манифест: какие службы ей доступны и сколько памяти она может занять. Без него система её не запустит. На томе HLFS это форк файла, то есть второй поток с именем `nomad.manifest`.

## Что нужно для сборки

- Linux на x86_64.
- `rustup`: версию Rust он возьмёт из `rust-toolchain.toml`.
- Python 3.12 или новее с модулем PyYAML, Ninja, GNU Binutils.
- Для портов: `git`, `make`, `gcc`, `patch`, `tic` и `infocmp` из ncurses, `nroff` из groff.

Zig (он же компилятор C) и исходники портов сборка скачает сама и сверит контрольные суммы. `python3 scripts/build.py fetch` скачивает всё заранее, дальше сеть не нужна.

## Команды

```sh
python3 scripts/build.py posix       # всё: out/posix
python3 scripts/build.py port lynx   # один порт
python3 scripts/build.py sdk         # только заголовки, libc и libposix: out/common/sdk
python3 scripts/build.py test        # тесты libposix на машине сборки
python3 scripts/build.py smoke       # проверочные программы, которые запускают в самой Nomad
```

Собрать свою программу, когда готов `sdk`:

```sh
NOMAD_SDK=$PWD/out/common/sdk out/common/sdk/bin/nomad-posix-cc hello.c -o hello
```

Как описать порт, сказано в [ports/README.md](ports/README.md).

## Что где лежит

| Папка | Что в ней |
| --- | --- |
| `user-servers/libposix` | сам слой: файлы, процессы и `fork`, сигналы, потоки, сокеты, терминалы, `mmap`; заголовки — в `include`, часть на C — в `c` |
| `user-servers/vendor/musl` | `regex`, `glob`, `fnmatch`, `getopt`, `nftw`, `strptime` из musl |
| `ports` | рецепты и правки портов |
| `user-servers/libc`, `vendor/llvm-libc` | libc (ISO C23), на которой стоит `libposix` |
| `user-servers/libmalloc`, `libnomad`, `nomad-rt`, `libshared` | память, вызовы системы, среда выполнения, загрузка библиотек |
| `user-servers/abi`, `include`, `kernel/userspace` | протоколы серверов и вызовы ядра |
| `user-servers/servers/fs`, `fs` | файловый сервер: тесты `libposix` идут на нём, в памяти |
| `user-servers/libwayland` | вызовы Wayland: они входят в `libposix.a` |
| `user-servers/tools` | обёртки компилятора и `nomad-bundle`, который пишет манифесты |
| `build`, `scripts` | сборка |

Устройство слоя описано в [user-servers/POSIX.md](user-servers/POSIX.md), libc — в [user-servers/LIBC.md](user-servers/LIBC.md).

## Откуда код

Срез дерева Nomad на коммите `eadba455`, пути те же. Изменены сборка (`build`, `scripts`), список крейтов и описание портов: из них убрано всё, что к POSIX не относится. Код правится в Nomad и переносится сюда. Библиотеки для C++, Rust и окон — в [nomad-sdk](https://github.com/sergeyvolkovich089-blip/nomad-sdk).

Исходников портов здесь нет: у них свои авторы и лицензии, сборка берёт их у авторов. Лицензии кода в `vendor` лежат рядом с ним.
