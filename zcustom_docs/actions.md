::: reemote.actions
    options:
      show_root_heading: false
      show_root_toc_entry: false
      members:
        - Script
        - Shell
        - WaitForConnection
        - gather_action
      # process stays hidden as transport plumbing; preview_result is the
      # public dry-preview hook rendered for custom-action authors.
      filters:
        - "!^_"
        - "!^process$"
