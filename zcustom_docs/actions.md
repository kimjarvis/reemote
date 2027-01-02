
::: reemote.actions
    options:
      show_root_heading: false
      members:
        - Script
        - Shell
        - WaitForConnection
        - gather_action
      # Render each action's signature and docstring only; the process and
      # preview_result classmethods are implementation plumbing, not separate
      # doc sections.
      filters:
        - "!^_"
        - "!^(process|preview_result)$"
