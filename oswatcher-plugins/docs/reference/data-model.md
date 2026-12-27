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
