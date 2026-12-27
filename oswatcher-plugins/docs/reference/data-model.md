# Data model

The filesystem (`Branch`, `Commit`, `Tree`, `Blob`) is in the
[data model of neogit](../../../neogit/docs/reference/data-model.md). The extractors attach
their nodes to the `Blob` of a file.

Every node has a unique `hash`, and every relationship a `name`. The same tables, as data, are the `Manifest` nodes of
the graph: `MATCH (m:Manifest) RETURN m.name, m.json`.

`Blob.extracted_<extractor>` is the version of the extractor that processed the file, or its opposite if the file was
unavailable for this version.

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
| | `canary`, `nx`, `stripped` | integer | Flags |
| | `cet_ibt`, `cet_shstk` | integer | Flags, x86 only |
| | `fortified` | integer | Number of imported `*_chk` functions |
| | `rpath`, `runpath`, `interp`, `build_id` | string | |
| | `comment` | string | The compilers, from `.comment`, separated by `; ` |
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
| | `guard_flags` | string | Hexadecimal, from the load configuration |
| | `linker_version` | string | |
| | `timestamp` | integer | Of the header. A hash in a reproducible build |
| | `pdb_name` | string | As recorded by the linker: may be a full path |
| | `signed` | integer | 1 with an embedded signature, which is not verified. Most Windows files are signed in a catalog instead |
| | `signer` | string | Subject of the certificate that signed. Absent if lief cannot read the signature, such as the ones of `sbsign` |
| | `file_version` | string | The four numbers |
| | `original_filename`, `company` | string | |
| `PeImport` | `dll` | string | In lower case |
| | `function` | string | |
| | `delay` | integer | 1 if delay-loaded |
| `PeExport` | `function`, `forwarder` | string | |
| | `ordinal` | integer | |
| `PeSection` | `size`, `virtual_size` | integer | |
| | `characteristics` | string | Hexadecimal |
| `PeRichEntry` | `product`, `build`, `count` | integer | |

## strings

Only stored by `runner extract <commit> strings`. The runs of at least 6 printable ASCII characters in `.rodata*` (ELF) or
`.rdata` (PE, there in UTF-16 too).

| Relationship | `name` |
|---|---|
| `(Blob)-[:HAS_STRING]->(BinString)` | The string |

| Node | Property | Type | Description |
|---|---|---|---|
| `BinString` | `text` | string | The string. After 200 characters, `~` and the start of its SHA-256 replace the rest |
