# apk, apt and buildx developer reference

Developer documentation for `src/reemote/modules/apk/apk.py`, `src/reemote/modules/apt/apt.py` and `src/reemote/modules/buildx/buildx.py`.

This build differs from the user documentation (`zcustom.toml`):

- it includes private helpers and internal plumbing methods such as `parse`,
  `process`, `command`, `shell` and `transfer`;
- it renders every exported command descriptor, not just the operations and
  fact classes;
- `Implementation details` docstring notes (hidden on the user site) render
  inline here, and every rendered symbol includes its full source code.

Browse the modules above:

- `apk`: [apk facts](apk/facts.md), [apk operations](apk/operations.md), [apk internals](apk/internals.md)
- `apt`: [apt facts](apt/facts.md), [apt operations](apt/operations.md), [apt internals](apt/internals.md)
- `buildx`: [buildx facts](buildx/facts.md), [buildx operations](buildx/operations.md), [buildx internals](buildx/internals.md)
