::: reemote.drivers
    options:
      show_root_heading: false
      show_root_toc_entry: false
      members:
        - LogEntry
        - PlannedOperation
        - StageRecord
        - WaveReport
      # Classes render their fields as an Attributes table in the docstring;
      # dataclass fields and methods are not shown as separate doc sections.
      # Exceptions and driver functions are implementation plumbing here.
      filters:
        - "!^"
