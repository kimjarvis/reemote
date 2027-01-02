::: reemote.stages
    options:
      show_root_heading: false
      show_root_toc_entry: false
      members:
        - Barrier
        - Deploy
        - StageItem
        - ActionRequest
        - CheckpointRequest
        - ControlRequest
        - FactRequest
        - act
        - checkpoint
        - control
        - fact
        - scoped
      # Type aliases render first (group_by_category), then classes and
      # functions. Request classes render their fields as an Attributes
      # table in the docstring; fields are not separate doc sections.
      filters:
        - "!^"
