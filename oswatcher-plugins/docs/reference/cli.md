# CLI reference

The storage settings of neogit (`NEOGIT_*` variables) must be the ones used for the capture.

## `runner extract [OPTIONS] COMMIT_HASH [EXTRACTORS]...`

Runs extractors on the files of a commit: `filetype`, `winreg`, `symbols`, `syscalls`, `kmod`, `polkit`, `dbus`,
`systemd`, `autoload`, `services`, `bus`, `sudo`, `elf`, `pe`, `bootimage`, `revocation`, `cipolicy`, `strings`. Without a
name, all of them run except `strings`, which would store thousands of nodes per binary. The order of the names does not
matter: `symbols`, `elf`, `pe`, `bootimage` and `strings` always run after `filetype`, whose MIME types they need.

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

## `runner migrate [OPTIONS]`

Brings a graph written by version 0.14 or older up to date. Run it once, before `runner extract`: it stores the
manifests, records which files are already extracted, gives the `MimeType` nodes a hash, names the `HAS_MIME_TYPE`
relationships, and deletes the `PluginRun` nodes. It prints the number of changes of each step.

It can be interrupted: run it again to finish. On a migrated graph, it changes nothing.

## Debugging

An unhandled exception opens an `ipdb` prompt. A file that fails does not: its traceback is in the log.
