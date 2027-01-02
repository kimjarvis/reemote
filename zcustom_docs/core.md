::: reemote.core
    options:
      show_root_heading: false
      show_root_toc_entry: false
      members:
        - WhenPredicate
        - FactCache
        - HostRuntime
        - OpContext
        - OperationRequest
        - Privilege
        - compose
        - op
        - sub_deploy
      # Classes render their fields as an Attributes table in the docstring;
      # exceptions are on exceptions.md. FactCache.get and
      # OperationRequest.when_failure render as method sections; other
      # methods and dataclass fields stay hidden.
      filters:
        - "!^_"
        - "!^(?!get$|when_failure$).+$"
