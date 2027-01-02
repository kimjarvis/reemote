::: reemote.hosts
    options:
      show_root_heading: false
      show_root_toc_entry: false
      members:
        - Host
        - InventoryEntry
        - validate_inventory
      # Classes render their fields as an Attributes table in the docstring;
      # all 15 public Host methods render as sections while InventoryEntry
      # fields and Host attributes stay out of member headings.
      filters:
        - "!^_"
        - "!^(?!from_inventory$|connect$|run_shell|privilege_|upload_file$|download_file$|aclose$).+$"
