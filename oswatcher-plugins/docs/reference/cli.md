# CLI reference

The storage settings of neogit (`NEOGIT_*` variables) must be the ones used for the capture.

## `runner extract [OPTIONS] COMMIT_HASH [EXTRACTORS]...`

Runs extractors on the files of a commit: `filetype`, `winreg`, `symbols`, `syscalls`, `kmod`, `polkit`, `dbus`,
`systemd`, `autoload`, `services`, `bus`, `sudo`, `elf`, `pe`, `bootimage`, `revocation`, `cipolicy`, `component`, `strings`.
Without a name, all of them run except `strings`, which would store thousands of nodes per binary. The order of the names
does not matter: `symbols`, `elf`, `pe`, `bootimage` and `strings` always run after `filetype`, whose MIME types they need.

| Option | Effect |
|---|---|
| `-f`, `--force` | Extract again what is already extracted |
| `--retry-unavailable` | Extract again the files recorded as unavailable, such as a binary without a PDB on the symbol server |
| `-d`, `--debug` | Debug output |

It prints one line per extractor, with the number of files: extracted, already done, unavailable, failed. `autoload`,
`services` and `bus` read many files, but count as one: the whole filesystem. When none is left, it
records that the extractor analyzed the whole commit: a census only counts such commits. An extractor that needs MIME types
does not, when some files have none.

The exit status is 1 if a file failed. A failure does not stop the other files, and the next run tries the file again.

### Dictionary of the manifests

Since Windows 10, the manifests that `component` reads are compressed with a dictionary, that is only in `wcp.dll`. It is a file
of Microsoft, so it is not in this repository. Take it from the `wcp.dll` of any version, with one of its manifests:

```bash
msdelta decompress --wcp-dll wcp.dll --output /dev/null any.manifest    # writes ~/.cache/msdelta/base-0ad8f100f1c56f4a.bin
export GPLUGINS_MANIFEST_DICTIONARY=~/.cache/msdelta/base-0ad8f100f1c56f4a.bin
```

- It is the same from Windows 10 1507 to Windows 11 26H1: 9,066 bytes, SHA-256
  `0ad8f100f1c56f4a1aad990defade9191f7d5be929b930a04160ebbf99cd6b46`. The compressed files have no checksum of their own.
- Without `msdelta` or the dictionary, or with another one, each compressed manifest is a failed file, not an unavailable one:
  the commit stays partly analyzed, and the next run tries again.
- The manifests of the older versions are not compressed, and need neither.

## `runner migrate [OPTIONS]`

Brings a graph written by version 0.14 or older up to date. Run it once, before `runner extract`: it stores the
manifests, records which files are already extracted, gives the `MimeType` nodes a hash, names the `HAS_MIME_TYPE`
relationships, and deletes the `PluginRun` nodes. It prints the number of changes of each step.

It can be interrupted: run it again to finish. On a migrated graph, it changes nothing.

## Debugging

An unhandled exception opens an `ipdb` prompt. A file that fails does not: its traceback is in the log.
