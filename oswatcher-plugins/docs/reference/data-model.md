# Data model

The filesystem (`Branch`, `Commit`, `Tree`, `Blob`) is in the
[data model of neogit](../../../neogit/docs/reference/data-model.md). The extractors attach
their nodes to the `Blob` of a file.

Every node has a unique `hash`, and every relationship a `name`. The same tables, as data, are the `Manifest` nodes of
the graph: `MATCH (m:Manifest) RETURN m.name, m.json`.

`Blob.extracted_<extractor>` is the version of the extractor that processed the file, or its opposite if the file was
unavailable for this version. On the root `Tree` of a commit, it is the version that analyzed every file of the commit.

## filetype

| Relationship | `name` |
|---|---|
| `(Blob)-[:HAS_MIME_TYPE]->(MimeType)` | `mime` |

| Node | Property | Type | Description |
|---|---|---|---|
| `MimeType` | `mime` | string | `text/plain`, `application/vnd.microsoft.portable-executable`, ... |

## winreg

| Relationship | `name` |
|---|---|
| `(Blob)-[:HAS_WINREG]->(WinRegKey)` | Name of the root key |
| `(WinRegKey)-[:HAS_CHILD]->(WinRegKey)` | Name of the subkey |
| `(WinRegKey)-[:HAS_CHILD]->(WinRegValue)` | Name of the value |

| Node | Property | Type | Description |
|---|---|---|---|
| `WinRegValue` | `type` | string | `REG_SZ`, `REG_DWORD`, ... |
| | `value` | string | The data as text, binary data as hexadecimal. Text is cut after 256 characters, but `hash` covers all of it |

| File, ignoring case (`/WINNT` also works) | Root key |
|---|---|
| `/Windows/System32/config/SAM` | `SAM` |
| `/Windows/System32/config/SECURITY` | `SECURITY` |
| `/Windows/System32/config/SOFTWARE` | `SOFTWARE` |
| `/Windows/System32/config/SYSTEM` | `SYSTEM` |
| `/Windows/System32/config/DEFAULT` | `.Default` |
| `/Boot/BCD`, `/EFI/Microsoft/Boot/BCD` | `BCD00000000` |

## symbols

Windows: `ntoskrnl.exe`, `ntdll.dll`, `kernel32.dll`, `win32kfull.sys`, `win32kbase.sys` and `win32k.sys`, from the PDBs of
the Microsoft symbol server. Linux: the Ubuntu kernels `/boot/vmlinuz-*`, from the debug packages of `ddebs.ubuntu.com`.

| Relationship | `name` |
|---|---|
| `(Blob)-[:HAS_SYMBOL]->(Symbol)` | Name of the symbol |
| `(Blob)-[:HAS_STRUCT]->(Struct)` | Name of the type |
| `(Struct)-[:HAS_FIELD]->(StructField)` | Name of the field, or of the constant of an enum |

| Node | Property | Type | Description |
|---|---|---|---|
| `Symbol` | `address` | string | Decimal, because Neo4j has no unsigned 64 bits integer |
| `Struct` | `size` | integer | In bytes |
| | `kind` | string | `Struct`, `Union` or `Enum` |
| `StructField` | `offset` | integer | In bytes, or the value of the constant |
| | `data_type` | string | JSON, see below |

- Mangled names (`?`, `$`) are skipped on Windows, and names with a leading `__` on Linux.
- Types without fields are skipped.
- The anonymous types of a PDB are named after their content, so that an unchanged type has the same name in every build.

`data_type` holds the complete type as a JSON string:

##### 1. Base Types
Primitive C types like `int`, `unsigned long`, `void`, `char`, etc.

```json
{
  "kind": "Base",
  "name": "unsigned long"
}
```

##### 2. Pointer Types
Pointers to other types (e.g., `void*`, `struct FOO*`).

```json
{
  "kind": "Pointer",
  "subtype": {
    "kind": "Base",
    "name": "void"
  }
}
```

##### 3. Array Types
Fixed-size arrays (e.g., `int[10]`, `char[256]`).

```json
{
  "kind": "Array",
  "count": 10,
  "subtype": {
    "kind": "Base",
    "name": "int"
  }
}
```

##### 4. Bitfield Types
Bitfields within structs (e.g., `unsigned int flags : 3`).

```json
{
  "kind": "Bitfield",
  "bit_length": 3,
  "bit_position": 5,
  "type": {
    "kind": "Base",
    "name": "unsigned int"
  }
}
```

##### 5. Struct/Union/Enum References
References to user-defined types.

```json
{
  "kind": "Struct",
  "name": "_LINKED_LIST"
}
```

**Note:** This references the struct definition but does NOT create a relationship to the corresponding Struct node.

##### 6. Function Types
Function pointer types.

```json
{
  "kind": "Function"
}
```

## syscalls

The x86-64 syscalls of the kernels `/boot/vmlinuz-*`, from the upstream sources of the same version (Linux 3.3 and later).

| Relationship | `name` |
|---|---|
| `(Blob)-[:HAS_SYSCALL]->(Syscall)` | Name of the syscall |

| Node | Property | Type | Description |
|---|---|---|---|
| `Syscall` | `index` | integer | Number of the syscall |
| | `entry_point` | string | Function of the kernel, `sys_newstat` for `stat` |
| | `parameters` | string | JSON list of the C parameters. Absent if `include/linux/syscalls.h` does not declare the function |

## kmod

`modules.alias` of every kernel, and the files of `modprobe.d` in `/etc`, `/lib` and `/usr/lib`.

| Relationship | `name` |
|---|---|
| `(Blob)-[:HAS_KMOD_ALIASES]->(KmodAliasClass)` | What triggers the loading: `net-pf`, `fs`, `crypto`, ..., a device bus (`pci`, `usb`, ...), or `other` |
| `(KmodAliasClass)-[:HAS_KMOD_ALIAS]->(KmodAlias)` | The alias. The modules that share one are `<alias>`, `<alias>#2`, ... in alphabetical order |
| `(Blob)-[:HAS_MODPROBE_RULE]->(ModprobeRule)` | `<command> <target>`, then `<command> <target>#2`, ... if the arguments differ |

| Node | Property | Type | Description |
|---|---|---|---|
| `KmodAlias` | `alias` | string | A pattern, `net-pf-40` or `pci:v00008086d000010B5sv*sd*bc*sc*i*` |
| | `module` | string | |
| `ModprobeRule` | `command` | string | `alias`, `blacklist`, `install`, `options`, `remove`, `softdep` or `weakdep` |
| | `target` | string | Module or alias |
| | `args` | string | Rest of the line. Empty for `blacklist` |

A distribution blocks a module with `blacklist` (ignores its aliases), `install <module> /bin/true`, or
`alias <alias> off`.

## polkit

`/usr/share/polkit-1/actions/*.policy`, and `/usr/share/PolicyKit/policy/*.policy` for the versions before 0.92 (2009).

| Relationship | `name` |
|---|---|
| `(Blob)-[:HAS_POLKIT_ACTION]->(PolkitAction)` | Identifier of the action |

| Node | Property | Type | Description |
|---|---|---|---|
| `PolkitAction` | `action` | string | Identifier of the action |
| | `allow_any`, `allow_inactive`, `allow_active` | string | `yes`, `no`, `auth_admin`, ... polkit reads an absent one as `no` |
| | `exec_path` | string | Program that `pkexec` runs with this action. Can be absent |
| | `vendor` | string | Can be absent |

## dbus

The system bus only: `dbus-1/system.conf` and `dbus-1/system.d/*.conf` in `/etc` and `/usr/share`, and
`/usr/share/dbus-1/system-services/*.service`.

| Relationship | `name` |
|---|---|
| `(Blob)-[:HAS_DBUS_SERVICE]->(DbusService)` | Bus name |
| `(Blob)-[:HAS_DBUS_POLICY]->(DbusPolicy)` | Who it applies to: `default`, `mandatory`, `user=<name>`, `group=<name>` or `at_console=<bool>` |
| `(DbusPolicy)-[:HAS_DBUS_RULE]->(DbusRule)` | The rule, with its attributes in alphabetical order |

| Node | Property | Type | Description |
|---|---|---|---|
| `DbusService` | `bus_name` | string | |
| | `exec`, `user`, `systemd_service` | string | Can be absent |
| `DbusRule` | `rule` | string | Same as the name |
| | `position` | integer | Order of the rule among the ones of its `DbusPolicy`, from 0 |
| | `effect` | string | `allow` or `deny` |
| | `own`, `send_destination`, `send_interface`, `send_member`, `receive_sender` | string | Attributes of the rule |

The last rule that matches wins. `position` orders the rules of one policy, not the ones of different files or policies.

## systemd

`*.service`, `*.socket`, `*.timer`, `*.path` and `*.mount` in the `systemd/system` directories of `/usr/lib`, `/lib` and
`/etc`, without the drop-ins (`ssh.service.d/*.conf`).

| Relationship | `name` |
|---|---|
| `(Blob)-[:HAS_UNIT_SECTION]->(UnitSection)` | `Unit`, `Service`, `Install`, ... |
| `(UnitSection)-[:HAS_UNIT_DIRECTIVE]->(UnitDirective)` | The key, then `<key>#2`, `<key>#3`, ... when it is repeated |

| Node | Property | Type | Description |
|---|---|---|---|
| `UnitDirective` | `key` | string | |
| | `value` | string | Empty when the unit resets a list |

## autoload

What the kernel can load by itself, from `modules.alias`, `modules.dep`, `modules.builtin` and `modules.builtin.modinfo`
of the newest kernel of the system, and the files of `modprobe.d`. Attached to the root `Tree`.

| Relationship | `name` |
|---|---|
| `(Tree)-[:HAS_AUTOLOAD_MODULE]->(AutoloadModule)` | `<trigger> <module>`, without the version of the kernel. A module that the kernel renamed (`af_rxrpc`, now `rxrpc`) has its last name |

| Node | Property | Type | Description |
|---|---|---|---|
| `AutoloadModule` | `trigger` | string | What the kernel asks for: `net-pf`, `fs`, `tty-ldisc`, ... `algif` is for the modules that `AF_ALG` asks for by name, and `net-act`, `net-cls` and `net-sch` for traffic control, which did the same before Linux 6.9. The aliases of devices are only in `kmod` |
| | `module` | string | The same name as in the edge, with `_`, never `-` |
| | `old_name` | string | Its name in this kernel, for modprobe, when it is not `module` |
| | `state` | string | `loadable`, `blocked` by a rule of modprobe, or `builtin`: always there, and no rule can block it |
| | `reach` | string | How an ordinary user could trigger it: `socket`, `mount`, `tty`, `netlink admin` or `other` |
| | `blocked_by` | string | The rules, with their files |
| | `aliases` | string | What the kernel asks for: the aliases of this trigger (`net-pf-33`), or the name of the module |

- `reach` is a table made by hand, and an **upper bound**: capabilities, user namespaces, sysctl or an LSM decide too.
- A module that is only blocked for some of its aliases is `loadable`.
- **A module that a distribution keeps from being loaded by removing its alias from the kernel has no row**, like one that never
  had an alias: Debian does it for `rds`, `ax25`... No file of the image tells one from the other.
- Traffic control is the only one of the classes requested by name that has rows without an alias, with `algif`. The kernel also
  asks by name for some modules of netfilter (`xt_*`) and of TCP (`tcp_*`): they are not listed.
- What is compiled without the option to be a module is in none of these files. Before Linux 5.2 nothing tells the aliases
  of what is built in: only the ones listed in `autoload.py` have a row. CentOS 6 has no `modules.builtin`.

## services

One row per service of the systemd system manager, and one per address that a socket unit listens on, with their drop-ins.
Attached to the root `Tree`. Without the other names of a unit, the masked ones, and the links to a file outside of the
`systemd/system` directories.

| Relationship | `name` |
|---|---|
| `(Tree)-[:HAS_SYSTEMD_SERVICE]->(SystemdService)` | `ssh.service` |
| `(Tree)-[:HAS_SYSTEMD_SOCKET]->(SystemdSocket)` | `<unit> <kind> <address>`: `cups.socket stream /run/cups/cups.sock` |

| Node | Property | Type | Description |
|---|---|---|---|
| `SystemdService` | `service` | string | Same as the name |
| | `user` | string | `root` by default, `dynamic` for `DynamicUser=` without a name |
| | `ProtectSystem`, `PrivateTmp`, `SystemCallFilter`, ... | string | The directives of `systemd.exec` that confine a service, absent when they are not set. Booleans are `yes` or `no`, and the values of a list are separated by spaces |
| `SystemdSocket` | `socket` | string | The unit |
| | `kind` | string | `stream`, `datagram`, `sequential packet`, `fifo`, `netlink`, `message queue`, `special file` or `usb function` |
| | `address` | string | A path (`%t` is `/run`), a port with or without an address, or a name in the abstract namespace: `@name` |
| | `mode`, `user`, `group` | string | Of the file that systemd creates. Absent for the other addresses. `group` is also absent when only the user is set: it is then the one of the user |
| | `any_user` | integer | Flag: whether the mode lets everybody write, which is what connecting needs. Absent with `mode`: any local user can connect to an abstract name |
| | `service` | string | What a connection starts, the template of an instance |
| | `service_user` | string | `user` of this service. Absent when it is not in the image |

`any_user` is an **upper bound**: a directory above the file, or the service, can refuse. A unit with two addresses has two rows.

The drop-ins of one instance (`getty@tty1.service.d`) are not read.

## bus

One row per name that a service can have on the D-Bus system bus, from the activation files, the policies and the units.
Attached to the root `Tree`.

| Relationship | `name` |
|---|---|
| `(Tree)-[:HAS_BUS_NAME]->(BusName)` | The bus name |

| Node | Property | Type | Description |
|---|---|---|---|
| `BusName` | `bus_name` | string | Same as the name |
| | `user` | string | Who runs the service: the user of its unit, else of its activation file, else who the policies let have the name |
| | `activatable` | integer | 1 if the bus starts the service when it is called |
| | `any_user` | string | Whether the policies let a user without any special group call `all`, `some` or `none` of its methods |

- A service can still refuse a call, most often by asking polkit.
- D-Bus reads the files of a directory in no order: they are read by name here.

## sudo

What sudo reads: `/etc/sudoers`, or `/usr/etc/sudoers` without it, and the files that it includes, in this order. A copy in
`/usr/share` does not count. Attached to the root `Tree`. The aliases of a file (`User_Alias`) are not replaced.

| Relationship | `name` |
|---|---|
| `(Tree)-[:HAS_SUDO_RULE]->(SudoRule)` | The rule, one per command |
| `(Tree)-[:HAS_SUDO_DEFAULT]->(SudoDefault)` | The setting |

| Node | Property | Type | Description |
|---|---|---|---|
| `SudoRule` | `who`, `host`, `runas`, `command` | string | |
| | `nopasswd` | integer | 1 if no password is asked |
| | `file` | string | Where it is |
| `SudoDefault` | `setting` | string | `targetpw`: a rule for `ALL` then asks for the password of root |
| | `scope` | string | `:user`, `@host`, `!command` or `>runas`. Absent when it is for all |
| | `file` | string | Where it is |

## elf

The executables and shared objects. Relocatable objects (kernel modules) are skipped. A property that does not apply is
absent. The flags are 0 or 1, and have the meaning of [checksec.py](https://github.com/Wenzel/checksec.py).

| Relationship | `name` |
|---|---|
| `(Blob)-[:HAS_ELF]->(Elf)` | `elf` |
| `(Elf)-[:HAS_NEEDED]->(ElfNeeded)` | Name of the library |
| `(Elf)-[:HAS_IMPORT]->(ElfImport)`, `(Elf)-[:HAS_EXPORT]->(ElfExport)` | `symbol@VERSION`, or `symbol` without a version |
| `(Elf)-[:HAS_SECTION]->(ElfSection)` | Name of the section. A second one with the same name is `name (2)` |

| Node | Property | Type | Description |
|---|---|---|---|
| `Elf` | `type` | string | `exec` or `dyn` |
| | `machine` | string | `x86_64`, `aarch64`, ... |
| | `pie` | integer | Absent for a shared library |
| | `relro` | string | `none`, `partial` or `full` |
| | `canary` | integer | Flag: a function has a stack protector. `__stack_chk_fail` tells, or on x86-64 a read of the canary in `.text`: a static program, or one whose only such function never returns, does not name `__stack_chk_fail` |
| | `stack` | string | `executable` or `not executable`, from the `GNU_STACK` header, or `no header`: the kernel then decides, by architecture |
| | `stripped` | integer | Flag |
| | `cet_ibt`, `cet_shstk` | integer | Flags, x86 only |
| | `fortified` | integer | Number of imported `*_chk` functions |
| | `fortifiable` | integer | Number of imported functions that have such a variant in glibc, and are called without it. A fortified binary has some: the compiler keeps a call that it proves safe, or cannot check. With `fortified` = 0 too, there is nothing to fortify |
| | `rpath`, `runpath`, `interp`, `build_id` | string | |
| | `comment` | string | The compilers, from `.comment`, separated by `; ` |
| | `go` | integer | Flag: linked by Go. Its own code has no canary, by design |
| | `rust` | integer | Flag: has the standard library of Rust, whose panic messages have the path of its sources, so at least a part of it is in Rust. The compiler gives no canary to this part, and calls no `*_chk` function |
| | `ifunc` | integer | Number of `GNU_IFUNC` symbols |
| | `init_array` | integer | Number of constructors |
| | `text_size`, `bss_size` | integer | Size of `.text` and `.bss` |
| `ElfNeeded` | `lib` | string | |
| `ElfImport` | `symbol`, `version` | string | |
| `ElfExport` | `symbol`, `version` | string | |
| | `type` | string | `func`, `object`, `ifunc`, `tls` or `notype` |
| `ElfSection` | `size` | integer | |
| | `flags` | string | The letters of `readelf -S` |

## pe

The files with an executable section: not the `.mui`, nor the DLLs that only forward to others. A property that does not
apply is absent.

| Relationship | `name` |
|---|---|
| `(Blob)-[:HAS_PE]->(Pe)` | `pe` |
| `(Pe)-[:HAS_SIGNER]->(PeSigner)` | Subject of the certificate |
| `(Pe)-[:HAS_IMPORT]->(PeImport)` | `dll!function`, or `dll!#ordinal` |
| `(Pe)-[:HAS_EXPORT]->(PeExport)` | Name of the function, or `#ordinal` |
| `(Pe)-[:HAS_SECTION]->(PeSection)` | Name of the section |
| `(Pe)-[:HAS_RICH_ENTRY]->(PeRichEntry)` | `<product>.<build>` |

A second child with the same name and other properties is `name (2)`.

| Node | Property | Type | Description |
|---|---|---|---|
| `Pe` | `machine`, `subsystem` | string | `amd64`, `windows_gui`, ... |
| | `dll`, `dynamic_base`, `nx_compat`, `force_integrity`, `appcontainer`, `no_seh` | integer | Flags of the headers |
| | `guard_cf` | integer | Control Flow Guard, and the ASLR it needs |
| | `high_entropy_va` | integer | 64 bits only |
| | `safe_seh` | integer | i386 only |
| | `cet_compat` | integer | i386 and amd64 only |
| | `gs` | integer | 1 with a security cookie |
| | `xfg`, `ehcont` | integer | 64 bits only. eXtended Flow Guard, and the table of EH continuation targets: bits `0x800000` and `0x400000` of `guard_flags` |
| | `guard_flags` | string | Hexadecimal, from the load configuration |
| | `linker_version` | string | |
| | `timestamp` | integer | Of the header. A hash in a reproducible build |
| | `reproducible` | integer | 1 with a debug entry of type `IMAGE_DEBUG_TYPE_REPRO` (16): `timestamp` is then a hash, not a date. A linker that writes a constant instead leaves no such entry |
| | `managed` | integer | 1 with a CLR header: .NET, where flags such as `guard_cf` or `cet_compat` say little |
| | `rust` | integer | 1 if it has the standard library of Rust, whose panic messages have the path of its sources: at least a part of it is in Rust |
| | `pdb_name` | string | As recorded by the linker: may be a full path |
| | `signed` | integer | 1 with an embedded signature, which is not verified. Most Windows files are signed in a catalog instead |
| | `signer`, `issuer` | string | Subject of the certificate that signed, and of the one that issued it. Absent if lief cannot read the signature, such as the ones of `sbsign` |
| | `authenticode_sha1`, `authenticode_sha256` | string | What a signature, a catalog or a code integrity policy names the file by. Not the hash of the file. → [`CiFileRule`](#cipolicy) |
| | `file_version` | string | The four numbers |
| | `original_filename`, `internal_name`, `description`, `product`, `company` | string | |
| `PeSigner` | `subject`, `issuer` | string | Common names. One node per certificate of the embedded signature, and of the ones nested in it, without those of the timestamp |
| | `role` | string | `signer`, or `chain` for the certificates above it that the signature has |
| | `tbs_hash` | string | Hash of the signed part of the certificate, with the algorithm of its own signature. → [`CiSigner`](#cipolicy) |
| | `publisher`, `oem`, `ekus` | string | Of the signature, the same on each of its certificates: common name and usages of the certificate that signed, and name given by who made the signature. A rule tests them together with `tbs_hash` |
| `PeImport` | `dll` | string | In lower case |
| | `function` | string | |
| | `delay` | integer | 1 if delay-loaded |
| `PeExport` | `function`, `forwarder` | string | |
| | `ordinal` | integer | |
| `PeSection` | `size`, `virtual_size` | integer | |
| | `characteristics` | string | Hexadecimal |
| `PeRichEntry` | `product`, `build`, `count` | integer | |

## bootimage

The PE files with an EFI subsystem: shim, GRUB, the tools of shim, Linux kernels with an EFI stub, Windows boot managers.
And the ones with the subsystem of the Windows boot applications: `bootmgr.efi`, `winload`, `winresume`, `memtest`.
Whether one is revoked is not stored, because it changes and the file does not: the properties marked → refer to the nodes
of [revocation](#revocation), and readers look for the first list that has the same value.

| Relationship | `name` |
|---|---|
| `(Blob)-[:HAS_BOOT_IMAGE]->(BootImage)` | `image` |
| `(BootImage)-[:HAS_SBAT_ENTRY]->(SbatEntry)` | The component: `grub`, `grub.debian` |
| `(BootImage)-[:HAS_SIGNER]->(BootSigner)` | Subject of the certificate |
| `(BootImage)-[:HAS_VENDOR_CERTIFICATE]->(VendorCertificate)` | Subject. What a shim trusts in addition to the firmware |
| `(BootImage)-[:HAS_VENDOR_HASH]->(VendorHash)` | The Authenticode hash that a shim accepts, whoever signed it |
| `(BootImage)-[:HAS_DENIED_CERTIFICATE]->(DeniedCertificate)` | Subject. What a shim refuses (its vendor dbx) |
| `(BootImage)-[:HAS_DENIED_HASH]->(DeniedHash)` | The Authenticode hash that a shim refuses |
| `(BootImage)-[:HAS_SBAT_POLICY]->(SbatPolicy)` | `<policy> <component>` |

A second child with the same name is `name#2`.

| Node | Property | Type | Description |
|---|---|---|---|
| `BootImage` | `authenticode_sha256` | string | What a signature signs and the dbx lists. Not the hash of the file. → `RevokedImage`, `DeniedHash`, `CiFileRule` |
| | `machine`, `subsystem` | string | `amd64`, `efi_application`, ... |
| | `signatures` | integer | How many. They are not verified |
| | `signer`, `issuer` | string | Common names of the certificates that signed, and of the ones that issued them. Several are joined by ` + ` |
| | `signature_matches` | integer | 1 if every signature has the digest of this file. Absent without a signature |
| | `shim_version` | string | Shim since 0.7 only |
| | `sbat` | integer | 1 if it has SBAT metadata |
| | `svn` | string | Security version of a Windows boot manager, `12.0`, from its resource `BOOTMGRSECURITYVERSIONNUMBER`. Absent from the older ones, and from the other boot applications |
| | `svn_level` | string | `<GUID of the boot manager>,<svn>`. → `RevokedSvn` |
| `SbatEntry` | `component`, `vendor`, `package`, `version`, `url` | string | |
| | `generation` | integer | |
| | `level` | string | `<component>,<generation>`. → `RevokedSbat` |
| `BootSigner` | `role` | string | `signer`, or `chain` for the other certificates of the signature |
| | `sha256` | string | Of the certificate. → `RevokedCertificate`, `DeniedCertificate` |
| | `sha1` | string | Of the certificate: the JSON of Microsoft has no other name for it. → `RevokedCertificate` |
| `BootSigner`, `VendorCertificate`, `DeniedCertificate` | `subject`, `issuer`, `not_before`, `not_after` | string | Common names, and days |
| `VendorHash`, `DeniedHash` | `sha256` | string | |
| `SbatPolicy` | `policy` | string | `automatic` is what shim writes in the firmware, `latest` what it writes when told to |
| | `component`, `date` | string | |
| | `generation` | integer | The oldest one that can run |

## revocation

What Secure Boot refuses, from the three forms of the lists: the signed updates of the UEFI variable dbx, the JSON
description of the same list by Microsoft, and the SBAT levels of shim. Windows has the first and the last in
`System32/SecureBootUpdates` (`dbxupdate*.bin`, `SbatLevel.txt`): what this build can write in the firmware, not what it did.

| Relationship | `name` |
|---|---|
| `(Blob)-[:HAS_REVOCATION]->(RevokedImage)` | The Authenticode hash |
| `(Blob)-[:HAS_REVOCATION]->(RevokedCertificate)` | SHA-256 of the certificate, or SHA-1 in the JSON |
| `(Blob)-[:HAS_REVOCATION]->(RevokedSbat)` | `<component>,<generation>`: one node per refused generation |
| `(Blob)-[:HAS_REVOCATION]->(RevokedSvn)` | `<application>,<version>`: one node per refused security version of a Windows boot application |
| `(Blob)-[:HAS_REVOCATION]->(RequiredSvn)` | GUID of the application |

| Node | Property | Type | Description |
|---|---|---|---|
| `RevokedImage` | `sha256` | string | The only property in a dbx update. The others come from the JSON |
| | `machine`, `file`, `company`, `description`, `authority` | string | As Microsoft wrote them |
| | `added` | string | When Microsoft says that it was added |
| | `optional` | integer | 1 if the default update does not have it |
| `RevokedCertificate` | `sha256`, `sha1`, `subject`, `issuer`, `not_before`, `not_after`, `description`, `added` | string | |
| `RevokedSbat` | `level`, `component` | string | |
| | `generation` | integer | |
| `RevokedSvn` | `level`, `application`, `version` | string | Before 12.0, the major versions are listed with the minor version 0 only: no other one was ever seen |
| `RequiredSvn` | `application`, `version` | string | The oldest version that can run |
| | `file`, `description`, `added` | string | `added` is the day of the last change of the version |

The firmware does not check a security version: the boot manager itself compares its own with the one of the dbx, and
[refuses to run](https://support.microsoft.com/en-us/topic/kb5025885-how-to-manage-the-windows-boot-manager-revocations-for-secure-boot-changes-associated-with-cve-2023-24932-41a975df-beb2-40c1-99a3-b3ff139f832d).
One that is older than this feature has no security version, and no reference.

A reference to these kinds is dated by the branches `revocations/*` only: the copies that Windows has are of another date.

## cipolicy

The code integrity policies of Windows (App Control for Business): the driver block list `driversipolicy.p7b`, the other
`*SiPolicy.p7b`, and `CIPolicies/Active/*.cip`, signed or not. A policy that is in WinSxS only, compressed (`DCS`), is read too.
The other files there under these names have no node: the patches (`f`, `r`, `n`), and the stubs (`DCH`) of a file that is not there.

**A policy that is on the disk is not always applied.** An administrator
[has to deploy](https://support.microsoft.com/en-us/topic/kb5042562-guidance-for-blocking-rollback-of-virtualization-based-security-vbs-related-security-updates-b2e7ebf4-f64d-4884-a390-38d63171b8d3)
the `SKUSiPolicy.p7b` of `System32/SecureBootUpdates`.

| Relationship | `name` |
|---|---|
| `(Blob)-[:HAS_CI_POLICY]->(CiPolicy)` | `policy` |
| `(CiPolicy)-[:HAS_FILE_RULE]->(CiFileRule)` | The file name, or else the other name, path or hash that the rule has. Then ` from <min_version>`, if there is one |
| `(CiPolicy)-[:HAS_SIGNER]->(CiSigner)` | Hash of the certificate, publisher and OEM |
| `(CiSigner)-[:HAS_FILE_RULE]->(CiFileRule)` | Same as above. Only what is in these files: the rules `attribute`. The others are exceptions |

A second rule with the same name is `name (2)`, a second signer `name#2`. The rules that are twice in a policy have one node.

| Node | Property | Type | Description |
|---|---|---|---|
| `CiPolicy` | `name`, `version` | string | As the policy says |
| | `format` | integer | Of the binary: 2 to 11 are read. `max_version` exists since 3 |
| | `policy_type`, `platform`, `policy_id`, `base_policy_id` | string | GUIDs. The last two since the format 6 |
| | `options` | string | Hexadecimal |
| | `audit` | integer | 1 if what it denies is logged, and runs |
| | `deny_rules`, `allow_rules`, `attribute_rules`, `signer_rules` | integer | How many, repeated ones included |
| | `signer`, `issuer` | string | Who signed the policy. Several are joined by ` + `. Absent without a signature |
| `CiFileRule` | `action` | string | `deny`, `allow`, or `attribute`: what a signer signed must be this file |
| | `scenarios` | string | Where it applies: `kernel`, `user`. **Without any, the rule is written in the policy and has no effect by itself**: 50 of the 1,713 deny rules of the driver block list of 2026-04 |
| | `file_name`, `internal_name`, `description`, `product` | string | Of the version resource of the file. `file_name` is its `original_filename`, not its name on the disk |
| | `min_version`, `max_version` | string | Both included. A deny rule with a `min_version` and no `max_version` denies the versions up to it, [says Microsoft](https://learn.microsoft.com/en-us/windows/security/application-security/application-control/app-control-for-business/design/select-types-of-rules-to-create). Absent with a hash |
| | `digest`, `algorithm` | string | A hash, see below |
| | `package`, `package_version`, `path`, `app_ids` | string | |
| `CiSigner` | `action` | string | `allow`, `deny`, `sign an update of the policy`, `sign a supplemental policy`, `code integrity signer`, or `unused`. A signer with two actions has two nodes |
| | `scenarios` | string | |
| | `tbs_hash` | string | Of the signed part of a certificate, of the signer or above it |
| | `known_root` | integer | Instead of a hash: the number that Windows gives to a root of Microsoft |
| | `ekus`, `issuer`, `publisher`, `oem`, `signed_after` | string | What else must match |

**The type of a `digest` is not in the policy.** The tools of Microsoft
[write four per file](https://learn.microsoft.com/en-us/windows/security/application-security/application-control/app-control-for-business/design/select-types-of-rules-to-create#more-information-about-hashes):
its Authenticode SHA-1 and SHA-256, and the ones of its first page. Nothing in the binary tells them apart, and only the first
two can be equal to the `authenticode_*` of a file. In the driver block list of 2026-04, whose XML names them, 578 of the
1,702 are hashes of a page. So a digest that leads to no stored file does not mean that the denied file is not stored: look for
another rule about it.

**A reference from a certificate is not a denial**, even to a deny rule: it is one for each action, `deny` and `allow`. Most signer rules also want a publisher, an OEM or a file with a version: compare
them all. A file that is only signed by a catalog has no `PeSigner`, and most files of Windows are, so such a rule cannot be
decided for them.

## component

The components of Windows, from their manifests in `/Windows/WinSxS/Manifests`. A manifest has one component. Its dependencies
are not stored.

| Relationship | `name` |
|---|---|
| `(Blob)-[:HAS_COMPONENT]->(Component)` | Name of the component |
| `(Component)-[:HAS_FILE]->(ComponentFile)` | `path`, or `name` for a file that is only in WinSxS |
| `(Component)-[:HAS_KEY]->(ComponentKey)` | `key` |
| `(ComponentKey)-[:HAS_VALUE]->(ComponentValue)` | `name`, or `(default)` |
| `(Component)-[:HAS_DESCRIPTOR]->(ComponentDescriptor)` | `name` |

A second child with the same name is `name#2`.

| Node | Property | Type | Description |
|---|---|---|---|
| `Component` | `name`, `version`, `language`, `public_key_token`, `version_scope`, `type` | string | Its identity, as declared |
| | `architecture` | string | `amd64`, `x86`, `msil`, or `wow64`: the 32-bit files of a 64-bit system |
| `ComponentFile` | `name` | string | In the directory of the component in WinSxS |
| | `path` | string | Where it is installed: `/Windows/System32/ci.dll`. A file with hard links has one node per path |
| | `digest`, `algorithm` | string | Of the whole file, `sha256` except in Windows XP. Not the hash of a `Blob`, which is a SHA-1 |
| | `descriptor` | string | Name of a `ComponentDescriptor` of the same component |
| `ComponentKey` | `key` | string | `HKEY_LOCAL_MACHINE\SOFTWARE\...` |
| | `descriptor` | string | As above |
| `ComponentValue` | `name` | string | Absent for the default value |
| | `type`, `value` | string | As written in the manifest: `REG_DWORD`, `0x00000001`. Cut after 256 characters, but `hash` covers all of it, and the key |
| `ComponentKey`, `ComponentValue` | `owner` | integer | 1 or 0 if the manifest tells whether the component owns it: before Windows 10 mostly |
| `ComponentDescriptor` | `name`, `sddl` | string | |

- **A manifest declares, it does not prove.** WinSxS also has the manifests of features that are turned off and of versions that
  were replaced. A file is installed if the commit has its path.
- The values are the defaults of Microsoft, not the content of a registry.
- The variables of the paths, such as `$(runtime.system32)`, are replaced by what they are on a 64-bit system: `/Windows/SysWOW64` for
  the architectures `x86` and `wow64`. One that is not known is kept. The case is the one of the manifest: ignore it to
  compare with the path of a file.

[Which component owns a path](../how-to/query-data.md#which-component-owns-a-path).

## strings

Only stored by `runner extract <commit> strings`. The runs of at least 6 printable ASCII characters in `.rodata*` (ELF) or
`.rdata` (PE, there in UTF-16 too).

| Relationship | `name` |
|---|---|
| `(Blob)-[:HAS_STRING]->(BinString)` | The string |

| Node | Property | Type | Description |
|---|---|---|---|
| `BinString` | `text` | string | The string. After 200 characters, `~` and the start of its SHA-256 replace the rest |
