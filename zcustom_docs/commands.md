::: reemote.commands
    options:
      show_root_heading: false
      show_root_toc_entry: false
      members:
        - Command
        - StringCommand
        - TransferCommand
        - WaitCommand
      # Command-descriptor fields are documented once by the class signature
      # or Attributes table; fields and plumbing methods are not separate sections.
      filters:
        - "!^"
