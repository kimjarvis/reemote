::: reemote.drivers
    options:
      show_root_heading: false
      show_root_toc_entry: false
      members:
        - ApplyReport
        - LogEntry
        - PlannedOperation
        - StageRecord
        - WaveReport
        - command_shell
        - format_log
        - format_plan
        - format_results
        - format_table
        - format_waves
        - gather_fact
        - materialize
        - run
        - run_apply
        - run_prepare
        - run_waves
        - send_command
      # Classes render their fields as an Attributes table in the docstring;
      # dataclass fields and methods are not shown as separate doc sections.
      # Driver exceptions are on exceptions.md.
      filters:
        - "!^"
