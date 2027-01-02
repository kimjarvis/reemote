::: reemote.rolevars
    options:
      show_root_heading: false
      show_root_toc_entry: false
      members:
        - VarsSet
        - resolve_vars
      # VarsSet renders its fields as an Attributes table in the docstring;
      # VarsSet.for_host renders as a method section, other fields/methods stay hidden.
      filters:
        - "!^_"
        - "!^(?!for_host$).+$"
