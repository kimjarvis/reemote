::: reemote.actions
    options:
      show_root_heading: false
      show_root_toc_entry: false
      members:
        - ActionInDeployError
        - ConnectionTimeoutError
      filters:
        - "!^"

::: reemote.commands
    options:
      show_root_heading: false
      show_root_toc_entry: false
      members:
        - WaitTimeoutError
      filters:
        - "!^"

::: reemote.core
    options:
      show_root_heading: false
      show_root_toc_entry: false
      members:
        - DeployRequestError
        - OperationError
        - UnhashableArgumentError
      filters:
        - "!^"

::: reemote.drivers
    options:
      show_root_heading: false
      show_root_toc_entry: false
      members:
        - DeterminismError
      filters:
        - "!^"

::: reemote.hosts
    options:
      show_root_heading: false
      show_root_toc_entry: false
      members:
        - CommandError
        - CommandNotFoundError
        - HostConnectionError
        - InventoryError
        - PrivilegeError
        - PrivilegeUnavailableError
      filters:
        - "!^"

::: reemote.rolevars
    options:
      show_root_heading: false
      show_root_toc_entry: false
      members:
        - RoleVarsError
      filters:
        - "!^"

::: reemote.stages
    options:
      show_root_heading: false
      show_root_toc_entry: false
      members:
        - RoleRecursionError
      filters:
        - "!^"
