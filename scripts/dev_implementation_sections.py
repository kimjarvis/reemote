"""Developer-only Griffe extension for core and module Examples:/Implementation: sections.

Registered only in ``zcustom_dev.toml``.

- Core symbols in ``_CORE_SHORT_NAMES``: replaces each symbol's ``Note: Implementation details``
  admonition with an ``Examples``-kind section whose title is ``Implementation:``
  immediately after ``Examples:`` (or in the note's place when the symbol has no
  ``Examples:``). The body holds the inlined notes followed by a source-only
  nested autodoc block of the symbol itself.
- Modules configured in ``_MODULE_CONFIGS`` (all 53 modules plus the docker
  connector): for
  each mapped symbol (facts, operations, exported command descriptors, and only
  the mapped internal functions — classes/constants on ``internals.md`` stay
  unmapped), appends an expandable pytest source block to ``Examples:`` (after
  inline code examples; creating ``Examples:`` when absent), then adds
  ``Implementation:`` immediately after ``Examples:`` with the inlined notes and
  the symbol's single expandable source block at the end. Response ``TypedDict``
  classes embedded by mapped symbols have their note admonitions stripped from
  ``Returns:`` embeds (folded into the embedding symbol's ``Implementation:``)
  and their bottom source blocks suppressed.

In all cases the companion template overrides in ``zcustom_templates`` suppress
the outer symbol's duplicate bottom source block on developer builds. User and
main builds load neither this extension nor the template overrides, so their
pages render unchanged.
"""

from __future__ import annotations

import re
from typing import Any

from griffe import DocstringSectionExamples, DocstringSectionKind, Extension, Kind

_CORE_SHORT_NAMES = {
    "actions",
    "commands",
    "core",
    "drivers",
    "handlers",
    "hosts",
    "rolevars",
    "stages",
}

_SOURCE_OPTIONS = (
    ("heading", '"__dev_impl_source__"'),
    ("show_root_heading", "false"),
    ("show_root_toc_entry", "false"),
    ("show_source", "true"),
    ("show_signature", "false"),
    ("show_docstring_description", "false"),
    ("show_docstring_parameters", "false"),
    ("show_docstring_other_parameters", "false"),
    ("show_docstring_returns", "false"),
    ("show_docstring_raises", "false"),
    ("show_docstring_warns", "false"),
    ("show_docstring_examples", "false"),
    ("show_docstring_attributes", "false"),
    ("show_docstring_functions", "false"),
    ("show_docstring_classes", "false"),
    ("show_docstring_type_aliases", "false"),
    ("show_docstring_modules", "false"),
    ("show_docstring_receives", "false"),
    ("show_docstring_yields", "false"),
    ("show_docstring_type_parameters", "false"),
    ("merge_init_into_class", "false"),
)


_PYTEST_OPTIONS = tuple(
    pair
    for pair in _SOURCE_OPTIONS
    if pair[0] not in ("heading", "merge_init_into_class")
)

# Exported facts, operations and command descriptors, plus only the functions
# listed on zcustom_docs/apk/internals.md (classes/constants there excluded).
_APK_PYTESTS = {
    # facts
    "ApkAutoremovablePackages": "test_apk_autoremovable_reads_the_seam",
    "ApkExplicitPackages": "test_gather_fact_apk_explicit_packages_over_canned_shells",
    "ApkHeldPackages": "test_gather_fact_apk_held_packages_over_canned_shells",
    "ApkInstalledPackages": "test_gather_fact_apk_packages_over_canned_shells",
    "ApkPackage": "test_gather_fact_apk_package_over_canned_shells",
    "ApkRepositories": "test_gather_fact_apk_repositories_over_canned_shells",
    "ApkRepositoriesFile": "test_apk_repositories_file_fact_reads_the_simulated_seam",
    "ApkUpgradable": "test_gather_fact_apk_upgradable_forwards_arguments_over_canned_shells",
    # operations
    "autoremove": "test_apk_autoremove_end_to_end_purge_then_noop",
    "hold": "test_apk_hold_end_to_end_hold_then_noop",
    "packages": "test_apk_packages_end_to_end_install_then_noop",
    "repository": "test_apk_repository_end_to_end_add_then_noop_under_doas",
    "update": "test_apk_update_end_to_end_elevates_with_doas",
    "upgrade": "test_apk_upgrade_repeat_in_one_deploy_converges_under_doas",
    "virtual": "test_apk_virtual_end_to_end_create_then_noop",
    # command descriptors
    "ApkHoldCommand": "test_apk_hold_seam_pins_name_to_constraint",
    "ApkInstallCommand": "test_apk_install_command_defaults_render_no_modifiers",
    "ApkPurgeCommand": "test_apk_autoremove_seam_clears_the_fact_and_pops_installed",
    "ApkRemoveCommand": "test_apk_remove_command_takes_no_modifiers",
    "ApkRepoInstallCommand": "test_apk_repo_descriptors_render_the_spool_and_install_pair",
    "ApkRepoUploadCommand": "test_apk_repo_descriptors_render_the_spool_and_install_pair",
    "ApkSystemUpgradeCommand": (
        "test_apk_system_upgrade_applies_pending_actions_to_installed_state"
    ),
    "ApkUpdateCommand": "test_apk_update_end_to_end_elevates_with_doas",
    "ApkUpgradeCommand": "test_apk_upgrade_seam_leaves_versions",
    "ApkVirtualCommand": "test_apk_virtual_add_seam_mutates_world_and_packages",
    # internal functions
    "_add_repo_line": "test_apk_repo_add_transform_is_pure_and_idempotent",
    "_apk_package_spec": "test_apk_package_spec_translates_a_glob_pin",
    "_is_version_glob": "test_apk_version_glob_pin_helpers",
    "_normalize_constraint": "test_apk_hold_end_to_end_hold_then_noop",
    "_pin_satisfied_by": "test_apk_version_glob_pin_helpers",
    "_pin_satisfied_by_any": "test_apk_version_glob_pin_helpers",
    "_remove_repo_line": "test_apk_repo_remove_transform_keeps_other_lines",
    "_repo_line_pattern": "test_apk_repo_remove_transform_keeps_other_lines",
    "_repo_spool_path": "test_apk_repo_spool_path_is_deterministic_per_dest",
    "_split_constraint": "test_apk_hold_seam_pins_name_to_constraint",
    "_split_version": "test_apk_package_spec_translates_a_glob_pin",
    "_split_world_line": "test_gather_fact_apk_held_packages_over_canned_shells",
    "_to_int": "test_gather_fact_apk_package_over_canned_shells",
}

# Same coverage rules for apt: 14 facts, 15 operations, 20 command descriptors
# and the 20 functions on zcustom_docs/apt/internals.md (excluding _AptProvide,
# _AptProvides and _FETCH_USER_AGENT).
_APT_PYTESTS = {
    # facts
    "AptAutocleanPending": "test_apt_autoclean_pending_real_transport_and_seam",
    "AptAutoremovable": "test_gather_fact_apt_autoremovable_over_canned_shells",
    "AptBrokenDependencies": (
        "test_apt_broken_dependencies_real_transport_and_simulated_seam"
    ),
    "AptBrokenPackages": "test_apt_broken_packages_real_transport_and_simulated_seam",
    "AptHeldPackages": "test_gather_fact_apt_held_packages_over_canned_shells",
    "AptKeys": "test_gather_fact_apt_keys_forwards_directories",
    "AptPackages": "test_gather_fact_apt_packages_over_canned_shells",
    "AptPolicy": "test_gather_fact_apt_policy_forwards_package",
    "AptSources": "test_gather_fact_apt_sources_over_canned_shells",
    "AptSourcesFile": "test_apt_sources_file_fact_reads_the_simulated_seam",
    "AptUpdateStamp": "test_apt_update_stamp_gather_fact_fans_out",
    "AptUpgradable": "test_gather_fact_apt_upgradable_over_canned_shells",
    "DebPackage": "test_deb_package_reads_the_simulated_seam",
    "SimulateOperationWillChange": "test_gather_fact_simulate_over_canned_shells",
    # operations
    "auto_remove": "test_apt_auto_remove_end_to_end_remove_then_noop",
    "autoclean": "test_apt_autoclean_end_to_end_remove_then_noop",
    "build_dep": "test_apt_build_dep_end_to_end_install_then_noop",
    "clean": "test_apt_clean_remains_stateless_on_every_run",
    "deb": "test_apt_deb_end_to_end_install_then_noop",
    "dist_upgrade": "test_apt_dist_upgrade_end_to_end_upgrade_then_noop",
    "fix_broken": "test_apt_fix_broken_simulated_mutation_converges",
    "key": "test_apt_key_end_to_end_installs_over_run",
    "mark": "test_apt_mark_end_to_end_hold_then_noop",
    "packages": "test_apt_packages_end_to_end_install_then_noop",
    "ppa": "test_apt_ppa_end_to_end_over_run",
    "repo": "test_apt_repo_end_to_end_add_then_noop",
    "sources_file": "test_apt_sources_file_end_to_end_write_then_noop",
    "update": "test_apt_update_end_to_end_stays_non_idempotent",
    "upgrade": "test_apt_upgrade_end_to_end_upgrade_then_noop",
    # command descriptors
    "AptAutoRemoveCommand": "test_apt_auto_remove_command_shell_and_elevation",
    "AptBuildDepCommand": (
        "test_apt_build_dep_command_quotes_package_and_renders_lock_timeout"
    ),
    "AptCleanCommand": "test_apt_clean_command_renders_both_ansible_modes",
    "AptDistUpgradeCommand": "test_apt_dist_upgrade_command_shell_matches_baseline",
    "AptInstallCommand": "test_apt_packages_command_shells_and_elevation",
    "AptInstallFixCommand": "test_apt_install_fix_command_shell_matches_baseline",
    "AptKeyInstallCommand": "test_apt_key_install_command_shell_and_elevation",
    "AptKeyUploadCommand": "test_apt_key_upload_command_renders_as_an_unprivileged_scp",
    "AptMarkHoldCommand": "test_apt_mark_command_shell_and_elevation",
    "AptMarkUnholdCommand": "test_apt_mark_command_shell_and_elevation",
    "AptPpaCommand": "test_apt_ppa_command_shell_matches_baseline",
    "AptRemoveCommand": "test_apt_remove_command_shell_matches_baseline",
    "AptRepoInstallCommand": "test_apt_repo_descriptors_render_the_spool_and_install_pair",
    "AptRepoUploadCommand": "test_apt_repo_descriptors_render_the_spool_and_install_pair",
    "AptSourcesFileInstallCommand": (
        "test_apt_sources_file_install_command_shell_and_elevation"
    ),
    "AptSourcesFileRemoveCommand": (
        "test_apt_sources_file_remove_command_shell_matches_baseline"
    ),
    "AptSourcesFileUploadCommand": (
        "test_apt_sources_file_upload_command_renders_as_an_unprivileged_scp"
    ),
    "AptUpdateCommand": "test_apt_update_command_shell_and_elevation",
    "AptUpgradeCommand": "test_apt_upgrade_command_shell_and_elevation",
    "DebInstallCommand": "test_deb_install_command_shell_and_elevation",
    # internal functions
    "_add_repo_line": "test_apt_repo_add_transform_is_pure_and_idempotent",
    "_apt_lock_timeout": (
        "test_apt_build_dep_command_quotes_package_and_renders_lock_timeout"
    ),
    "_as_list": "test_apt_sources_file_end_to_end_write_then_noop",
    "_clean_keyid": "test_clean_keyid_normalizes_the_ansible_spellings",
    "_fetch_url_bytes": "test_apt_fetch_url_bytes_sends_the_project_user_agent",
    "_is_version_glob": "test_version_glob_pin_helpers",
    "_key_spool_path": "test_apt_key_install_command_quotes_unsafe_paths",
    "_matches_keyid": "test_matches_keyid_accepts_every_id_form",
    "_noninteractive_apt": "test_apt_install_fix_command_shell_matches_baseline",
    "_parse_key_records": "test_gather_fact_apt_keys_forwards_directories",
    "_pin_satisfied_by": "test_version_glob_pin_helpers",
    "_pin_satisfied_by_any": "test_version_glob_pin_helpers",
    "_ppa_owner_name": "test_apt_ppa_end_to_end_over_run",
    "_remove_repo_line": "test_apt_repo_remove_transform_keeps_other_lines",
    "_repo_line_pattern": "test_apt_repo_remove_transform_keeps_other_lines",
    "_repo_spool_path": "test_apt_repo_spool_path_is_deterministic_per_dest",
    "_same_repository": "test_apt_repo_end_to_end_add_then_noop",
    "_source_is_ppa": "test_apt_ppa_end_to_end_over_run",
    "_sources_spool_path": (
        "test_apt_sources_file_upload_command_renders_as_an_unprivileged_scp"
    ),
    "_split_version": "test_apt_packages_pinned_end_to_end_converges",
}


# Pytest mappings for buildx: facts, operations, command descriptors, and the
# internal functions listed on zcustom_docs/buildx/internals.md.
_BUILDX_PYTESTS = {
    # facts
    "BuildxActiveBuilder": "test_elevated_facts_use_separate_stores_and_forward_all_flags",
    "BuildxAvailable": "test_all_fact_seams_bypass_shell_and_return_copies",
    "BuildxBuilders": "test_elevated_facts_use_separate_stores_and_forward_all_flags",
    "BuildxDiskUsage": "test_elevated_facts_use_separate_stores_and_forward_all_flags",
    # operations
    "build": "test_builder_and_build_seams_converge_facts",
    "builder": "test_repeated_builder_is_noop_during_apply_not_prepare",
    "prune": "test_operations_absorb_unknown_kwargs",
    "use": "test_operations_absorb_unknown_kwargs",
    # command descriptors
    "BuildxBuildCommand": "test_elevated_builder_and_image_stores_are_independent",
    "BuildxBuilderCommand": "test_prune_and_remove_seams_clear_fact_state",
    "BuildxPruneCommand": "test_prune_and_remove_seams_clear_fact_state",
    # internal functions
    "_empty_disk_usage": "test_prune_and_remove_seams_clear_fact_state",
    "_parse_active_builder": "test_prune_and_remove_seams_clear_fact_state",
    "_parse_buildx_builders": "test_prune_and_remove_seams_clear_fact_state",
    "_parse_disk_usage": "test_prune_and_remove_seams_clear_fact_state",
    "_platforms_from": "test_prune_and_remove_seams_clear_fact_state",
    "_status_from": "test_prune_and_remove_seams_clear_fact_state",
    "_strip_node_marker": "test_prune_and_remove_seams_clear_fact_state",
    "_tuple_option": "test_builder_and_build_seams_converge_facts",
}


# Pytest mappings for caddy: facts, operations, command descriptors, and the
# internal functions listed on zcustom_docs/caddy/internals.md.
_CADDY_PYTESTS = {
    # facts
    "CaddyConfig": "test_config_metadata_change_and_remove",
    "CaddyConfigValidation": "test_validation_missing_executable_raises",
    "CaddyServiceEnabled": "test_service_facts_share_systemd_seams",
    "CaddyServiceState": "test_service_facts_share_systemd_seams",
    "CaddyVersion": "test_fact_seams_and_validation_copy",
    # operations
    "config": "test_config_validates_spooled_bytes_before_install",
    "packages": "test_packages_latest_uses_dnf_upgradable",
    "service": "test_service_send_command_converges_running_and_enabled",
    "validate": "test_operations_absorb_unknown_kwargs",
    # command descriptors
    "CaddyConfigInstallCommand": "test_config_install_is_atomic_and_cleans_spool_on_failure",
    "CaddyConfigRemoveCommand": "test_config_metadata_change_and_remove",
    "CaddyConfigUploadCommand": "test_config_stages_validates_installs_and_reloads",
    "CaddyConfigValidateCommand": "test_staged_validation_shell_only_removes_spool_on_failure",
    "CaddyPackageCommand": "test_packages_quoting_and_command_shell",
    "CaddyServiceCommand": "test_service_send_command_converges_running_and_enabled",
    "CaddyUpdateCommand": "test_packages_quoting_and_command_shell",
    "CaddyValidateCommand": "test_config_stages_validates_installs_and_reloads",
    # internal functions
    "_copy_validation": "test_fact_seams_and_validation_copy",
    "_mode_number": "test_run_prepare_and_apply_converges",
    "_spool_path": "test_staged_commands_reject_missing_spool",
    "_validation_result": "test_fact_seams_and_validation_copy",
}


# Pytest mappings for cargo: facts, operations, command descriptors, and the
# internal functions listed on zcustom_docs/cargo/internals.md.
_CARGO_PYTESTS = {
    # facts
    "CargoAvailableVersion": "test_cargo_available_version_registry_failure_is_not_not_found",
    "CargoConfig": "test_gather_fact_cargo_config_fans_out",
    "CargoPackages": "test_gather_fact_cargo_packages_fans_out",
    # operations
    "cache_clean": "test_cargo_module_exports",
    "packages": "test_cargo_packages_glob_pin_end_to_end_converges",
    # command descriptors
    "CargoCacheRemoveCommand": "test_cargo_cache_clean_seam_is_a_noop",
    "CargoCleanCommand": "test_cargo_cache_clean_seam_is_a_noop",
    "CargoInstallCommand": "test_cargo_packages_glob_pin_end_to_end_converges",
    "CargoRemoveCommand": "test_cargo_remove_seam_glob_pin_drops_a_matching_version",
    # internal functions
    "_cargo_package_spec": "test_cargo_package_spec_translates_the_pin_to_cargo_grammar",
    "_cargo_split_spec": "test_cargo_split_spec_inverts_the_translation",
    "_is_version_glob": "test_cargo_version_glob_pin_helpers",
    "_pin_satisfied_by": "test_cargo_version_glob_pin_helpers",
    "_pin_satisfied_by_any": "test_cargo_version_glob_pin_helpers",
    "_split_version": "test_split_version_splits_at_the_last_equals",
}


# Pytest mappings for core: facts, operations, command descriptors, and the
# internal functions listed on zcustom_docs/core/internals.md.
_CORE_PYTESTS = {
    # facts
    "Shell": "test_shell_normalizes_bytes_and_none_fields",
    # internal functions
    "_as_text": "test_shell_accepts_the_command_as_a_keyword",
    "_env_prefix": "test_env_renders_a_shell_quoted_prefix",
}


# Pytest mappings for crontab: facts, operations, command descriptors, and the
# internal functions listed on zcustom_docs/crontab/internals.md.
_CRONTAB_PYTESTS = {
    # facts
    "CronFile": "test_cron_file_fact_reads_the_remote_files_seam",
    "CronFileEntries": "test_cron_file_entries_reads_through_raw_fact",
    "CronFiles": "test_cron_files_projects_only_direct_non_hidden_regular_files",
    "Crontab": "test_crontab_read_picks_the_store_the_flags_address",
    "CrontabEntries": "test_crontab_entries_is_cached_by_the_fact_cache",
    # operations
    "cron_file": "test_cron_file_operation_round_trips_through_the_install_seam",
    "crontab": "test_send_command_mutates_the_crontab_text_seam",
    # command descriptors
    "CronFileInstallCommand": "test_cron_file_descriptors_render_and_hash",
    "CronFileRemoveCommand": "test_cron_file_descriptors_render_and_hash",
    "CronFileUploadCommand": "test_cron_file_descriptors_render_and_hash",
    "CrontabInstallCommand": "test_crontab_install_command_wraps_the_chain_in_sh",
    "CrontabUploadCommand": "test_crontab_upload_command_is_a_non_shell_transfer",
    # internal functions
    "_comma_sep": "test_schedule_value_defaults_and_comma_join",
    "_cron_file_path": "test_cron_file_path_resolves_relative_names",
    "_cron_file_spool_path": "test_cron_file_descriptors_render_and_hash",
    "_desired_fields": "test_desired_fields_special_time_overrides_the_five_fields",
    "_edit_cron_file": "test_edit_cron_file_add_update_and_remove_preserves_other_lines",
    "_edit_crontab": "test_edit_crontab_remove_is_idempotent",
    "_fields_differ": "test_fields_differ_compares_digits_as_ints",
    "_find_cron_file_entry": "test_find_cron_file_entry_distinguishes_users",
    "_find_entry": "test_find_entry_by_command_and_by_name_marker",
    "_join": "test_edit_cron_file_add_update_and_remove_preserves_other_lines",
    "_parse_cron_file_line": "test_parse_cron_file_line_requires_and_extracts_user",
    "_parse_line": "test_parse_line_skips_comments_blanks_and_env",
    "_render": "test_render_schedule_and_special_time_lines",
    "_render_cron_file": "test_render_cron_file_places_user_before_command",
    "_schedule_value": "test_schedule_value_defaults_and_comma_join",
    "_spool_path": "test_spool_path_is_entry_derived_and_lives_in_a_subdir",
    "_try_int": "test_edit_cron_file_add_update_and_remove_preserves_other_lines",
}


# Pytest mappings for crowdsec: facts, operations, command descriptors, and the
# internal functions listed on zcustom_docs/crowdsec/internals.md.
_CROWDSEC_PYTESTS = {
    # facts
    "CrowdSecAcquisConfigFile": "test_acquis_config_seam_distinguishes_absent_empty_and_bytes",
    "CrowdSecBouncers": "test_simulated_bouncer_apply_and_key_cleanup",
    "CrowdSecCollections": "test_simulated_facts_are_copied_and_identity_aware",
    "CrowdSecDecisions": "test_simulated_decision_apply_and_typed_delete",
    "CrowdSecHubStatus": "test_simulated_facts_are_copied_and_identity_aware",
    "CrowdSecMachines": "test_simulated_machine_apply_spool_cleanup_and_removal",
    "CrowdSecVersion": "test_simulated_facts_are_copied_and_identity_aware",
    # operations
    "acquis_config": "test_acquis_config_install_and_convergence_on_simulated_host",
    "bouncer": "test_simulated_bouncer_apply_and_key_cleanup",
    "collection": "test_collection_and_exact_set_reconciliation",
    "collections": "test_collection_and_exact_set_reconciliation",
    "decision": "test_simulated_decision_apply_and_typed_delete",
    "hub_upgrade": "test_hub_upgrade_refreshes_and_only_upgrades_outdated_items",
    "machine": "test_simulated_machine_apply_spool_cleanup_and_removal",
    # command descriptors
    "CrowdSecAcquisInstallCommand": "test_acquis_config_install_and_convergence_on_simulated_host",
    "CrowdSecAcquisUploadCommand": "test_transfer_methods_prepare_private_spools_and_upload_bytes",
    "CrowdSecBouncerCommand": "test_secret_descriptors_hide_secrets_in_repr_and_logs",
    "CrowdSecCollectionCommand": "test_collection_and_exact_set_reconciliation",
    "CrowdSecDecisionCommand": "test_public_exports",
    "CrowdSecHubCommand": "test_collection_and_exact_set_reconciliation",
    "CrowdSecMachineAddCommand": "test_secret_descriptors_hide_secrets_in_repr_and_logs",
    "CrowdSecMachineCommand": "test_simulated_machine_apply_spool_cleanup_and_removal",
    "CrowdSecMachinePasswordCommand": "test_transfer_methods_prepare_private_spools_and_upload_bytes",
    # internal functions
    "_content": "test_content_stream_validation_edges",
    "_flags": "test_run_dry_apply_and_second_step_noop_logs",
    "_json": "test_simulated_facts_are_copied_and_identity_aware",
    "_named_rows": "test_simulated_facts_are_copied_and_identity_aware",
    "_require_text": "test_run_dry_apply_and_second_step_noop_logs",
    "_rows": "test_simulated_facts_are_copied_and_identity_aware",
    "_spool_path": "test_run_dry_apply_and_second_step_noop_logs",
}


# Pytest mappings for dnf: facts, operations, command descriptors, and the
# internal functions listed on zcustom_docs/dnf/internals.md.
_DNF_PYTESTS = {
    # facts
    "DnfAvailableGroups": "test_dnf_available_groups_reads_the_simulated_seam",
    "DnfDisabledModules": "test_dnf_disabled_modules_reads_the_simulated_seam",
    "DnfEnabledModules": "test_dnf_enabled_modules_reads_the_simulated_seam",
    "DnfGroups": "test_dnf_listing_facts_return_login_tier_result_without_elevating",
    "DnfInstalledModules": "test_dnf_installed_modules_reads_the_simulated_seam",
    "DnfPackages": "test_inventory_host_reaches_the_real_transport_boundary",
    "DnfRepoFile": "test_dnf_repofile_reads_the_simulated_seam",
    "DnfRepoList": "test_dnf_repolist_seam_read_copies_each_entry",
    "DnfRepositories": "test_dnf_repositories_reads_the_simulated_seam",
    "DnfUpgradable": "test_gather_fact_dnf_upgradable_returns_host_aligned_rows",
    "RpmGpgKeys": "test_dnf_key_import_seam_registers_an_rpmdb_entry",
    "RpmPackage": "test_rpm_package_reads_the_simulated_seam",
    "RpmProvides": "test_rpm_provides_real_and_simulated_paths_use_rpm_version_order",
    # operations
    "clean": "test_dnf_cache_ops_after_repo_write_in_one_deploy",
    "group": "test_dnf_group_install_then_noop_in_one_deploy",
    "key": "test_dnf_key_absorbs_unknown_kwargs",
    "makecache": "test_dnf_makecache_is_stateless_and_unscoped",
    "module": "test_dnf_module_enable_then_noop_in_one_deploy",
    "packages": "test_dnf_packages_absorbs_unknown_kwargs",
    "repo": "test_dnf_repo_absorbs_unknown_kwargs",
    "rpm": "test_dnf_rpm_remove_after_install_in_one_deploy",
    "update": "test_dnf_update_absorbs_unknown_kwargs",
    # command descriptors
    "DnfCleanCommand": "test_dnf_options_flow_through_run_and_format_log",
    "DnfDowngradeCommand": "test_dnf_downgrade_seam_retires_pending_upgrade_at_candidate",
    "DnfGroupInstallCommand": "test_dnf_group_end_to_end_install_then_noop",
    "DnfGroupMarkRemoveCommand": "test_dnf_group_end_to_end_mark_remove_keeps_group_packages",
    "DnfGroupRemoveCommand": "test_dnf_group_install_then_remove_in_one_deploy",
    "DnfInstallCommand": "test_send_command_raises_command_not_found_for_a_missing_tool",
    "DnfKeyImportCommand": "test_dnf_key_end_to_end_imports_over_run",
    "DnfKeyRemoveCommand": "test_dnf_key_remove_end_to_end_over_run",
    "DnfKeyUploadCommand": "test_dnf_key_upload_command_renders_as_an_unprivileged_scp",
    "DnfMakecacheCommand": "test_dnf_makecache_is_stateless_and_unscoped",
    "DnfModuleDisableCommand": "test_dnf_module_disable_simulated_seam_mutates_state",
    "DnfModuleEnableCommand": "test_dnf_module_end_to_end_enable_then_noop",
    "DnfRemoveCommand": "test_dnf_remove_seam_retires_pending_upgrade_when_package_is_removed",
    "DnfRepoInstallCommand": "test_dnf_repo_end_to_end_write_then_noop",
    "DnfRepoRemoveCommand": "test_dnf_repo_end_to_end_write_then_noop",
    "DnfRepoUploadCommand": "test_dnf_repo_upload_command_renders_as_an_unprivileged_scp",
    "DnfUpdateCommand": "test_dnf_update_end_to_end_over_run",
    "RpmInstallCommand": "test_dnf_rpm_end_to_end_install_then_noop",
    # internal functions
    "_compare_rpm_versions": "test_dnf_rpm_version_ordering_matches_rpm_semantics",
    "_dnf_listing_stdout": "test_dnf_listing_facts_return_login_tier_result_without_elevating",
    "_dnf_package_spec": "test_rpm_provides_seam_tracks_package_mutations",
    "_is_version_glob": "test_dnf_version_glob_pin_helpers",
    "_key_spool_path": "test_dnf_key_simulated_seam_spools_then_imports",
    "_newest_rpm_version": "test_dnf_remove_seam_uses_rpm_order_for_remaining_pending_version",
    "_normalize_group_types": "test_dnf_group_types_normalizer",
    "_normalize_repos": "test_dnf_cache_ops_after_repo_write_in_one_deploy",
    "_parse_group_list": "test_dnf_group_end_to_end_mark_remove_keeps_group_packages",
    "_pin_satisfied_by": "test_dnf_version_glob_pin_helpers",
    "_pin_satisfied_by_any": "test_dnf_version_glob_pin_helpers",
    "_repo_scope_args": "test_dnf_cache_ops_after_repo_write_in_one_deploy",
    "_repo_spool_path": "test_dnf_repo_simulated_seam_spools_then_installs",
    "_rpmvercmp": "test_dnf_rpm_version_ordering_matches_rpm_semantics",
    "_sort_rpm_versions": "test_dnf_rpm_version_ordering_matches_rpm_semantics",
    "_split_rpm_version": "test_dnf_rpm_version_ordering_matches_rpm_semantics",
    "_split_version": "test_dnf_virtual_provider_version_tracks_simulated_updates",
}


# Pytest mappings for docker_compose_v2: facts, operations, command descriptors, and the
# internal functions listed on zcustom_docs/docker_compose_v2/internals.md.
_DOCKER_COMPOSE_V2_PYTESTS = {
    # facts
    "ComposeProjectServices": "test_simulated_facts_separate_docker_identities",
    "ComposeProjects": "test_simulated_facts_separate_docker_identities",
    "ComposeRenderedConfig": "test_simulated_facts_separate_docker_identities",
    "ComposeServicesReady": "test_ready_predicate",
    "ComposeVersion": "test_simulated_facts_separate_docker_identities",
    # operations
    "compose": "test_compose_down_converges_after_send_command",
    "pull_or_build": "test_compose_command_rendering",
    "service_exec": "test_service_exec_rejects_privileged_and_tty",
    "up_check": "test_up_check_command_fields_and_wait",
    # command descriptors
    "ComposeCommand": "test_compose_command_rendering",
    "ComposeServiceExecCommand": "test_service_exec_send_command_leaves_project_state_unchanged",
    "ComposeUpCheckCommand": "test_simulated_lifecycle_and_waits_use_request_identity",
    # internal functions
    "_compose_command": "test_end_to_end_lifecycle_and_waits",
    "_compose_file": "test_end_to_end_lifecycle_and_waits",
    "_effective_project_name": "test_compose_down_converges_after_send_command",
    "_file_tuple": "test_end_to_end_lifecycle_and_waits",
    "_json_rows": "test_end_to_end_lifecycle_and_waits",
    "_project_args": "test_end_to_end_lifecycle_and_waits",
    "_project_key": "test_end_to_end_lifecycle_and_waits",
    "_project_present": "test_compose_down_converges_after_send_command",
    "_simulated_state": "test_simulated_facts_separate_docker_identities",
}


# Pytest mappings for fail2ban: facts, operations, command descriptors, and the
# internal functions listed on zcustom_docs/fail2ban/internals.md.
_FAIL2BAN_PYTESTS = {
    # facts
    "Fail2banBannedIps": "test_elevated_fact_transport_forwards_flags",
    "Fail2banJailStatus": "test_elevated_fact_transport_forwards_flags",
    "Fail2banJails": "test_fact_gather_preserves_host_order",
    # operations
    "ensure_ip_banned": "test_elevated_operation_reads_root_store_not_login_store",
    "ensure_ip_unbanned": "test_ban_operations_converge_and_update_status",
    "reload_config": "test_reload_apply_logs_scoped_sudo_command",
    # command descriptors
    "Fail2banReloadCommand": "test_descriptors_are_frozen_hashable_and_quoted",
    "Fail2banSetCommand": "test_descriptors_are_frozen_hashable_and_quoted",
}


# Pytest mappings for files: facts, operations, command descriptors, and the
# internal functions listed on zcustom_docs/files/internals.md.
_FILES_PYTESTS = {
    # facts
    "Directory": "test_directory_gather_fact_forwards_the_path",
    "DirectoryEntries": "tests.modules.files.test_files_find_info.test_directory_entries_gather_fact_forwards_the_path",
    "File": "test_file_gather_fact_forwards_the_path",
    "FileContents": "tests.core.test_privilege_auto.test_an_unreadable_file_reads_as_absent_without_a_tool",
    "FileExists": "tests.core.test_files_hidden_parent.test_file_exists_reprobes_a_hidden_path_elevated",
    "FileFlags": "tests.core.test_files_flags.test_fileflags_parses_the_flags_field",
    "FileLink": "tests.modules.dnf.test_dnf.test_gather_fact_forwards_args_and_kwargs",
    "FindDirectories": "tests.modules.files.test_files_find.test_find_seam_defaults_to_empty_and_bypasses_the_shell",
    "FindFiles": "tests.modules.files.test_files_find.test_find_gather_fact_forwards_path_and_filters",
    "FindFilesInfo": "tests.modules.files.test_files_find_info.test_find_files_info_gather_fact_forwards_path_and_filters",
    "FindInFile": "tests.modules.files.test_files_find_in_file.test_find_in_file_gather_fact_forwards_path_and_pattern",
    "FindInFiles": "tests.modules.files.test_files_find_in_files.test_find_in_files_gather_fact_forwards_path_and_pattern",
    "FindLinks": "tests.modules.files.test_files_find.test_find_seam_defaults_to_empty_and_bypasses_the_shell",
    "Link": "test_link_gather_fact_forwards_the_path",
    "Md5File": "tests.modules.files.test_files_hash.test_hash_family_derives_from_the_remote_files_store",
    "RemoteFileSha1": "tests.core.test_simulated_host.test_remove_file_clears_the_content_store",
    "SameFile": "test_same_file_gather_fact_forwards_both_arguments",
    "Sha256File": "tests.modules.files.test_files_hash.test_hash_gather_fact_forwards_the_path",
    "Sha384File": "tests.modules.files.test_files_hash.test_hash_family_derives_from_the_remote_files_store",
    "Socket": "tests.modules.files.test_files_socket.test_socket_gather_fact_forwards_the_path",
    # operations
    "copy": "tests.core.test_files_copy.test_copy_noop_equal_metadata_stays_a_no_op",
    "directory": "tests.core.test_files_directory.test_directory_dry_run_sends_nothing",
    "download": "tests.core.test_files_download.test_download_spools_under_temp_dir_when_asked",
    "download_url": "tests.core.test_files_download_url.test_download_rejects_a_non_http_url_before_fetching",
    "edit": "tests.core.test_files_edit.test_edit_rewrites_when_the_transform_changes_the_content",
    "fetch_url": "tests.core.test_files_fetch_url.test_fetch_url_propagates_a_urlerror",
    "file": "tests.modules.dnf.test_dnf.test_apply_sequential_facts_with_file_side_effects",
    "flags": "tests.core.test_files_flags.test_flags_set_already_set_is_a_noop",
    "get": "tests.core.test_files_get.test_get_command_materializes_through_the_op_context",
    "htpasswd": "tests.core.test_files_htpasswd.test_htpasswd_removes_an_entry",
    "htpasswd_entry": "tests.core.test_files_htpasswd.test_entry_rewrites_only_a_stale_line_and_preserves_the_rest",
    "htpasswd_hash": "tests.core.test_files_htpasswd.test_every_scheme_round_trips",
    "htpasswd_scheme": "tests.core.test_files_htpasswd.test_unimplemented_scheme_raises",
    "htpasswd_verify": "tests.core.test_files_htpasswd.test_htpasswd_end_to_end_plan_log_and_second_no_op",
    "ini_option": "tests.core.test_files_ini_option.test_ini_option_is_a_no_op_when_already_converged",
    "install": "tests.core.test_files_install.test_install_rewrites_when_the_content_differs",
    "link": "tests.core.test_files_link.test_link_end_to_end_elevated_plan_and_log",
    "move": "tests.core.test_files_move.test_repeating_a_move_is_not_a_no_op",
    "put": "tests.core.test_files_put.test_put_command_materializes_through_the_op_context",
    "transform": "tests.core.test_files_transform.test_transform_is_a_no_op_when_already_converged",
    "unarchive": "tests.core.test_files_unarchive.test_unarchive_mode_end_to_end_converges_the_tree",
    # command descriptors
    "ChattrCommand": "tests.core.test_files_flags.test_chattr_command_multi_flag_spec_is_concatenated_without_commas",
    "ChmodCommand": "tests.core.test_files_directory.test_command_shell_elevates_the_directory_commands",
    "ChownCommand": "tests.core.test_files_directory.test_command_shell_elevates_the_directory_commands",
    "CopyCommand": "tests.core.test_files_copy.test_copy_command_renders_quoted_cp",
    "DownloadChecksumCommand": "tests.core.test_files_download.test_checksum_command_tries_every_tool_spelling_then_fails_loudly",
    "FileCommand": "tests.core.test_files_file.test_file_delete_with_spaces_fixture",
    "GetCommand": "tests.core.test_files_get.test_get_plans_a_download_when_remote_is_absent",
    "HostDownloadCommand": "tests.core.test_files_download.test_download_command_renders_wget_with_its_own_flags",
    "InstallBinarySpoolCommand": "tests.core.test_files_install.test_send_command_dispatches_the_binary_spool_and_install",
    "InstallCommand": "tests.core.test_files_install.test_install_command_quotes_paths_with_spaces",
    "InstallSpoolCommand": "tests.core.test_files_download_url.test_spool_transfer_is_never_elevated_but_install_is",
    "InstallValidateCommand": "tests.core.test_files_install.test_install_validate_command_substitutes_and_quotes_both_placeholders",
    "LinkCommand": "tests.core.test_files_link.test_link_command_renders_ln_or_rm",
    "MkdirCommand": "tests.core.test_files_directory.test_command_shell_elevates_the_directory_commands",
    "MoveCommand": "tests.core.test_files_move.test_command_shell_elevates_the_move",
    "PutCommand": "tests.core.test_files_put.test_put_uploads_when_remote_is_absent",
    "RemoveTreeCommand": "tests.core.test_files_move.test_command_shell_elevates_the_move",
    "UnarchiveCommand": "tests.core.test_files_unarchive.test_spool_transfer_is_never_elevated_but_extraction_is",
    "UnarchiveSpoolCommand": "tests.core.test_files_unarchive.test_spool_transfer_is_never_elevated_but_extraction_is",
    # internal functions
    "_ancestor_dirs": "test_link_seam_is_separate_from_file_and_directory_stats",
    "_archive_format": "tests.core.test_files_unarchive.test_archive_format_matches_the_baseline_table",
    "_bcrypt_b64_decode": "tests.core.test_files_htpasswd.test_bcrypt_matches_crypt_blowfish",
    "_bcrypt_b64_encode": "tests.core.test_files_htpasswd.test_bcrypt_matches_crypt_blowfish",
    "_bcrypt_crypt": "tests.core.test_files_htpasswd.test_bcrypt_matches_crypt_blowfish",
    "_bcrypt_parse": "tests.core.test_files_htpasswd.test_entry_rewrites_only_a_stale_line_and_preserves_the_rest",
    "_bcrypt_salt": "tests.core.test_files_htpasswd.test_every_scheme_round_trips",
    "_bf_stream_word": "tests.core.test_files_htpasswd.test_bcrypt_matches_crypt_blowfish",
    "_blowfish_tables": "tests.core.test_files_htpasswd.test_bcrypt_matches_crypt_blowfish",
    "_des_bits": "tests.core.test_files_htpasswd.test_every_scheme_round_trips",
    "_des_block": "tests.core.test_files_htpasswd.test_every_scheme_round_trips",
    "_des_crypt": "tests.core.test_files_htpasswd.test_descrypt_matches_perl_crypt",
    "_des_feistel": "tests.core.test_files_htpasswd.test_every_scheme_round_trips",
    "_des_perm": "tests.core.test_files_htpasswd.test_every_scheme_round_trips",
    "_des_rotate28": "tests.core.test_files_htpasswd.test_every_scheme_round_trips",
    "_des_salt_pairs": "tests.core.test_files_htpasswd.test_every_scheme_round_trips",
    "_des_subkeys": "tests.core.test_files_htpasswd.test_every_scheme_round_trips",
    "_download_checksum_pins": "tests.core.test_files_download.test_checksum_pins_reject_a_short_digest",
    "_download_pairs": "tests.core.test_files_download.test_pairs_reject_malformed_entries",
    "_download_spool_path": "tests.core.test_files_download.test_spool_path_is_dest_derived_and_collision_free",
    "_download_tool_args": "tests.core.test_files_download.test_tool_args_follow_pyinfra_order",
    "_ensure_mode_int": "test_link_seam_is_separate_from_file_and_directory_stats",
    "_fetch_url_bytes": "tests.core.test_files_fetch_url.test_fetch_url_bytes_sends_the_project_user_agent",
    "_fetch_url_verified": "tests.core.test_files_fetch_url.test_download_shares_the_verified_fetch_seam",
    "_find_filter_args": "tests.modules.files.test_files_find.test_find_seam_defaults_to_empty_and_bypasses_the_shell",
    "_h64_encode": "tests.core.test_files_htpasswd.test_every_scheme_round_trips",
    "_h64_salt": "tests.core.test_files_htpasswd.test_every_scheme_round_trips",
    "_hidden_parent_command": "tests.core.test_files_hidden_parent.test_gate_command_leaves_a_leading_tilde_unquoted",
    "_ini_set_option": "tests.core.test_files_ini_option.test_helper_no_extra_spaces_controls_the_separator_style",
    "_install_spool_path": "tests.core.test_files_install.test_spool_path_is_deterministic_and_dest_derived",
    "_md5_crypt": "tests.core.test_files_htpasswd.test_apr_md5_crypt_matches_openssl",
    "_parse_checksum": "tests.core.test_files_download_url.test_parse_checksum_accepts_other_known_algorithms",
    "_parse_epoch": "test_link_seam_is_separate_from_file_and_directory_stats",
    "_parse_ls_line": "test_link_seam_is_separate_from_file_and_directory_stats",
    "_parse_ls_time": "test_link_seam_is_separate_from_file_and_directory_stats",
    "_parse_mode": "test_link_seam_is_separate_from_file_and_directory_stats",
    "_parse_size": "tests.modules.files.test_files_find.test_parse_size_accepts_ints_and_unit_spellings",
    "_path_hidden_from_login": "tests.core.test_files_hidden_parent.test_file_exists_reprobes_a_hidden_path_elevated",
    "_pi_hex_digits": "tests.core.test_files_htpasswd.test_bcrypt_matches_crypt_blowfish",
    "_quote_ancestor": "test_link_seam_is_separate_from_file_and_directory_stats",
    "_sha1_crypt": "tests.core.test_files_htpasswd.test_every_scheme_round_trips",
    "_sha1_of_source": "tests.core.test_files_put.test_sha1_of_source_hashes_the_stream_content",
    "_try_int": "test_link_seam_is_separate_from_file_and_directory_stats",
    "_unarchive_spool_path": "tests.core.test_files_unarchive.test_spool_path_is_deterministic_and_keeps_the_extension",
    "_unquote_stat_name": "test_link_seam_is_separate_from_file_and_directory_stats",
    "read_source_bytes": "tests.core.test_files_put.test_read_source_bytes_rewinds_and_normalizes",
    "write_dest_bytes": "tests.core.test_files_get.test_write_dest_bytes_decodes_for_a_text_stream",
}


# Pytest mappings for firewalld: facts, operations, command descriptors, and the
# internal functions listed on zcustom_docs/firewalld/internals.md.
_FIREWALLD_PYTESTS = {
    # facts
    "FirewalldDefaultZone": "test_gather_fact_fans_out_over_hosts",
    "FirewalldIpSets": "test_ipsets_seam_is_copied_on_read",
    "FirewalldPolicies": "test_policies_seam_is_copied_on_read",
    "FirewalldServices": "test_services_seam_is_copied_on_read",
    "FirewalldStatus": "test_missing_firewall_cmd_raises_command_not_found",
    "FirewalldZones": "test_denied_zones_read_reloads_elevated",
    # operations
    "default_zone": "test_branching_on_live_state_raises_determinism_error",
    "forward": "test_zone_boolean_end_to_end_change_then_noop",
    "forward_port": "test_port_end_to_end_add_then_noop",
    "icmp_block": "test_seam_zone_boolean_changes_only_the_selected_scope",
    "icmp_block_inversion": "test_zone_boolean_end_to_end_change_then_noop",
    "interface": "test_seam_interface_rebind_removes_from_other_zones",
    "ipset": "test_ipsets_seam_is_copied_on_read",
    "lockdown": "test_branching_on_live_state_raises_determinism_error",
    "masquerade": "test_seam_zone_boolean_changes_only_the_selected_scope",
    "panic": "test_seam_scalar_switches",
    "port": "test_port_end_to_end_add_then_noop",
    "protocol": "test_zone_boolean_end_to_end_change_then_noop",
    "reload": "test_zone_then_reload_composition",
    "rich_rule": "test_dry_run_plans_without_sending",
    "service": "test_membership_runs_across_hosts_in_lockstep",
    "source": "test_seam_interface_rebind_removes_from_other_zones",
    "zone": "test_zone_then_reload_composition",
    "zone_service": "test_membership_runs_across_hosts_in_lockstep",
    # command descriptors
    "FirewalldDefaultZoneCommand": "test_seam_scalar_switches",
    "FirewalldForwardCommand": "test_zone_boolean_end_to_end_change_then_noop",
    "FirewalldIcmpBlockInversionCommand": "test_zone_boolean_end_to_end_change_then_noop",
    "FirewalldIpsetCommand": "test_seam_zone_create_lands_permanent_only",
    "FirewalldIpsetEntryCommand": "test_seam_interface_rebind_removes_from_other_zones",
    "FirewalldLockdownCommand": "test_seam_scalar_switches",
    "FirewalldMasqueradeCommand": "test_seam_zone_boolean_changes_only_the_selected_scope",
    "FirewalldPanicCommand": "test_seam_scalar_switches",
    "FirewalldReloadCommand": "test_seam_runtime_to_permanent_copies_the_other_way",
    "FirewalldServiceCommand": "test_membership_runs_across_hosts_in_lockstep",
    "FirewalldServiceEntryCommand": "test_descriptor_shell_forms_ops_do_not_yield",
    "FirewalldServiceTextCommand": "test_service_definition_command_quotes_the_name",
    "FirewalldZoneCommand": "test_seam_reload_copies_permanent_to_runtime_with_active_marker",
    "FirewalldZoneEntryCommand": "test_port_end_to_end_add_then_noop",
    "FirewalldZoneTargetCommand": "test_descriptor_shell_forms_ops_do_not_yield",
    "FirewalldZoneTextCommand": "test_descriptor_shell_forms_ops_do_not_yield",
    # internal functions
    "_copy_record": "test_descriptor_shell_forms_ops_do_not_yield",
    "_definition_text_emit": "test_descriptor_shell_forms_ops_do_not_yield",
    "_drop_probe_tool_noise": "test_descriptor_shell_forms_ops_do_not_yield",
    "_failure_gate": "test_descriptor_shell_forms_ops_do_not_yield",
    "_info_blocks": "test_privilege_unavailable_reads_unobservable_fallback",
    "_info_listing_command": "test_privilege_unavailable_reads_unobservable_fallback",
    "_keyed_fields": "test_descriptor_shell_forms_ops_do_not_yield",
    "_manage_zone_member": "test_membership_runs_across_hosts_in_lockstep",
    "_permanent_flag": "test_seam_zone_boolean_changes_only_the_selected_scope",
    "_query_command": "test_branching_on_live_state_raises_determinism_error",
    "_root_read": "test_descriptor_shell_forms_ops_do_not_yield",
    "_root_read_shell": "test_descriptor_shell_forms_ops_do_not_yield",
    "_seam_denied": "test_seam_zone_boolean_changes_only_the_selected_scope",
    "_service_definition_command": "test_descriptor_shell_forms_ops_do_not_yield",
    "_service_record": "test_descriptor_shell_forms_ops_do_not_yield",
    "_status_command": "test_status_seam_is_copied_on_read",
    "_xml_unescape": "test_descriptor_shell_forms_ops_do_not_yield",
    "_yes": "test_seam_zone_boolean_changes_only_the_selected_scope",
    "_zone_record": "test_seam_zone_boolean_changes_only_the_selected_scope",
    "_zone_scopes": "test_seam_zone_boolean_changes_only_the_selected_scope",
    "_zones_composite_command": "test_seam_zone_boolean_changes_only_the_selected_scope",
}


# Pytest mappings for flatpak: facts, operations, command descriptors, and the
# internal functions listed on zcustom_docs/flatpak/internals.md.
_FLATPAK_PYTESTS = {
    # facts
    "FlatpakPackage": "test_gather_fact_flatpak_package_over_canned_shells",
    "FlatpakPackages": "test_gather_fact_flatpak_packages_over_canned_shells",
    "FlatpakUpdates": "test_flatpak_updates_scoped_seam_and_gather",
    # operations
    "latest": "test_flatpak_latest_end_to_end_installs_updates_then_converges",
    "packages": "test_flatpak_packages_end_to_end_remove_then_noop",
    # command descriptors
    "FlatpakInstallCommand": "test_flatpak_packages_end_to_end_install_then_noop",
    "FlatpakRemoveCommand": "test_flatpak_remove_seam_drops_the_name",
    "FlatpakUpdateCommand": "test_flatpak_latest_end_to_end_installs_updates_then_converges",
    # internal functions
    "_method_flag": "test_flatpak_latest_end_to_end_installs_updates_then_converges",
    "_packages": "test_flatpak_packages_install_and_remove_only_the_selected_scope",
    "_parse_application_ids": "test_flatpak_latest_end_to_end_installs_updates_then_converges",
}


# Pytest mappings for fluent_bit: facts, operations, command descriptors, and the
# internal functions listed on zcustom_docs/fluent_bit/internals.md.
_FLUENT_BIT_PYTESTS = {
    # facts
    "FluentBitBufferStats": "test_buffer_stats_simulated_seam_copies_dict",
    "FluentBitConfigCheck": "test_config_check_simulated_seam",
    "FluentBitPlugins": "test_plugins_simulated_seam_copies_list",
    "FluentBitVersion": "test_install_simulated_pin_and_removal_converge",
    # operations
    "configure": "test_configure_end_to_end_converges",
    "install": "test_install_simulated_pin_and_removal_converge",
    "pipeline_include": "test_pipeline_include_simulated_send_command_mutates_files",
    "service": "test_service_simulated_send_command_converges",
    # command descriptors
    "FluentBitPackageCommand": "test_install_simulated_package_seam_mutations",
    # internal functions
    "_binary_shell": "test_validation_executes_under_sudo_with_quoted_paths",
    "_installed_versions": "test_validation_executes_under_sudo_with_quoted_paths",
    "_service_commands": "test_service_simulated_send_command_converges",
    "_write_config": "test_validation_executes_under_sudo_with_quoted_paths",
}


# Pytest mappings for gem: facts, operations, command descriptors, and the
# internal functions listed on zcustom_docs/gem/internals.md.
_GEM_PYTESTS = {
    # facts
    "GemHome": "test_gem_home_seam_default_is_the_absent_answer",
    "GemPackages": "test_gem_packages_user_pin_falls_back_to_the_env_label",
    "GemRemoteVersions": "test_gem_remote_versions_reads_seam_and_gathers_per_host",
    "GemUserInstallDir": "test_gem_user_install_dir_seam_is_non_none",
    # operations
    "packages": "test_gem_packages_glob_pin_end_to_end_converges",
    # command descriptors
    "GemInstallCommand": "test_gem_commands_omit_empty_lists",
    "GemRemoveCommand": "test_gem_packages_removal_gate_asks_the_privileged_store",
    "GemUpdateCommand": "test_gem_commands_omit_empty_lists",
    # internal functions
    "_gem_env": "test_gem_env_renders_the_command_environment",
    "_gem_home_command": "test_gem_commands_omit_empty_lists",
    "_gem_package_spec": "test_gem_package_spec_translates_the_pin_to_gem_grammar",
    "_gem_privileged_shell": "test_gem_packages_removal_gate_asks_the_privileged_store",
    "_gem_remote_options": "test_gem_commands_omit_empty_lists",
    "_gem_split_spec": "test_gem_split_spec_inverts_the_translation",
    "_gem_user_dir_command": "test_gem_commands_omit_empty_lists",
    "_is_version_glob": "test_gem_version_glob_pin_helpers",
    "_pin_satisfied_by": "test_gem_version_glob_pin_helpers",
    "_pin_satisfied_by_any": "test_gem_version_glob_pin_helpers",
    "_scope_key": "test_scope_key_names_the_gem_store",
    "_split_version": "test_split_version_splits_at_the_last_equals",
}


# Pytest mappings for git: facts, operations, command descriptors, and the
# internal functions listed on zcustom_docs/git/internals.md.
_GIT_PYTESTS = {
    # facts
    "GitBranch": "test_git_branch_gathers_across_hosts",
    "GitConfig": "test_git_config_seam_returns_a_copy",
    "GitHeadDetached": "test_git_head_detached_reads_the_simulated_seam",
    "GitIsRepo": "test_git_is_repo_reads_the_simulated_seam",
    "GitLocalCommit": "test_git_local_commit_reads_the_simulated_seam",
    "GitRemoteBranchCommit": "test_git_remote_branch_commit_reads_the_simulated_seam",
    "GitRemoteUrl": "test_git_remote_url_gathers_across_hosts",
    "GitSshKeyConfigured": "test_git_ssh_key_configured_reads_the_simulated_seam",
    "GitStatus": "test_git_status_seam_returns_a_copy",
    "GitSubmodule": "test_git_submodule_seam_returns_a_copy",
    "GitTag": "test_git_tag_reads_the_simulated_seam",
    "GitTrackingBranch": "test_git_tracking_branch_reads_the_simulated_seam",
    # operations
    "config": "test_git_config_privilege_sudo_flows_into_the_log",
    "repo": "test_git_repo_privilege_sudo_flows_into_the_log",
    "worktree": "test_git_worktree_privilege_sudo_flows_into_the_log",
    # command descriptors
    "GitCheckoutCommand": "test_git_repo_commands_quote_operands_needing_it",
    "GitCloneCommand": "test_git_clone_command_renders_flags",
    "GitConfigCommand": "test_git_config_command_renders_the_scopes",
    "GitFetchCommand": "test_git_repo_reconcile_fetch_checkout_pull_commands_render",
    "GitPullCommand": "test_git_worktree_commands_quote_operands_needing_it",
    "GitRemoteSetUrlCommand": "test_git_repo_reconcile_fetch_checkout_pull_commands_render",
    "GitRepoPullCommand": "test_git_repo_commands_quote_operands_needing_it",
    "GitSubmoduleUpdateCommand": "test_git_repo_simulated_seam_clone_and_pull_mutate_state",
    "GitWorktreeAddCommand": "test_git_worktree_commands_quote_operands_needing_it",
    "GitWorktreeRemoveCommand": "test_git_worktree_remove_and_pull_commands_render",
    # internal functions
    "_normalize_config_key": "test_git_config_end_to_end_mixed_case_key_converges",
}


# Pytest mappings for go: facts, operations, command descriptors, and the
# internal functions listed on zcustom_docs/go/internals.md.
_GO_PYTESTS = {
    # facts
    "GoBinaryBuildInfo": "test_go_binary_build_info_seam_keys_by_path",
    "GoEnv": "test_go_env_seam_filters_and_copies",
    "GoInstalledSDKs": "test_go_installed_sdks_seam_whole_host",
    "GoLatestVersion": "test_go_latest_version_registry_failure_raises_command_error",
    "GoModuleInfo": "test_gather_fact_keys_the_parameterized_facts",
    "GoPackages": "test_gather_fact_go_packages_fans_out",
    "GoVersion": "test_gather_fact_keys_the_parameterized_facts",
    # operations
    "build": "test_go_build_normalizes_tags_and_absorbs_globals",
    "cache_clean": "test_go_cache_clean_end_to_end_always_fires",
    "env": "test_go_env_end_to_end_set_then_unset_cycle",
    "packages": "test_go_packages_glob_pin_end_to_end_converges",
    # command descriptors
    "GoBuildCommand": "test_go_build_command_minimal_and_bare_output",
    "GoCleanCommand": "test_go_clean_command_flags_follow_selection",
    "GoEnvSetCommand": "test_go_env_set_command_renders_sorted_pairs",
    "GoEnvUnsetCommand": "test_go_env_set_unset_seam_mutates_store",
    "GoInstallCommand": "test_go_commands_are_elevated_by_sudo",
    "GoRemoveCommand": "test_go_commands_are_elevated_by_sudo",
    # internal functions
    "_binary_name": "test_binary_name_strips_the_major_version_suffix",
    "_go_package_spec": "test_go_package_spec_translates_the_pin_to_go_grammar",
    "_go_split_spec": "test_go_split_spec_inverts_the_translation",
    "_is_version_glob": "test_go_version_glob_pin_helpers",
    "_pin_satisfied_by": "test_go_version_glob_pin_helpers",
    "_pin_satisfied_by_any": "test_go_version_glob_pin_helpers",
    "_split_version": "test_split_version_splits_at_the_last_equals",
}


# Pytest mappings for gpg: facts, operations, command descriptors, and the
# internal functions listed on zcustom_docs/gpg/internals.md.
_GPG_PYTESTS = {
    # facts
    "GpgKey": "test_gpg_key_gather_fact_forwards_src",
    "GpgKeyDetails": "test_gpg_key_details_seam_returns_copies",
    "GpgKeyrings": "test_gpg_keyrings_gather_fact_forwards_directories",
    "GpgKeys": "test_gpg_keys_gather_fact_fan_out",
    "GpgSecretKeys": "test_gpg_secret_keys_gather_fact_fan_out",
    "GpgTrust": "test_gpg_trust_gather_fact_fans_out",
    "GpgVerify": "test_gpg_verify_gather_fact_forwards_signature_and_file",
    # operations
    "dearmor": "test_gpg_dearmor_op_absorbs_unknown_kwargs",
    "delete_key": "test_gpg_delete_key_end_to_end_second_delete_is_noop",
    "export_key": "test_gpg_export_key_end_to_end_over_run",
    "gen_key": "test_gpg_gen_key_end_to_end_second_generation_is_noop",
    "import_key": "test_gpg_import_key_end_to_end_second_import_with_keyid_is_noop",
    "key": "test_gpg_key_end_to_end_second_install_is_noop_in_apply",
    "refresh_keys": "test_gpg_refresh_keys_end_to_end_over_run",
    "trust": "test_gpg_trust_end_to_end_second_set_is_noop",
    # command descriptors
    "GpgDearmorCommand": "test_gpg_dearmor_command_shell_and_elevation",
    "GpgDeleteKeyCommand": "test_gpg_delete_key_command_shell_and_elevation",
    "GpgExportCommand": "test_gpg_export_command_shell_variants",
    "GpgGenKeyCommand": "test_gpg_gen_key_command_quotes_unsafe_parameters",
    "GpgImportCommand": "test_gpg_import_command_keyring_quotes_unsafe_paths",
    "GpgImportUploadCommand": "test_gpg_import_upload_command_renders_as_an_unprivileged_scp",
    "GpgKeyDeleteKeysCommand": "test_gpg_key_delete_keys_command_joins_and_quotes",
    "GpgKeyEmptyCleanupCommand": "test_gpg_key_empty_cleanup_command_shell_and_elevation",
    "GpgKeyInstallCommand": "test_gpg_key_install_command_no_dearmor_copies_verbatim",
    "GpgKeyRemoveCommand": "test_gpg_key_remove_command_shell_and_elevation",
    "GpgKeyUploadCommand": "test_gpg_key_upload_command_renders_as_an_unprivileged_scp",
    "GpgRefreshKeysCommand": "test_gpg_refresh_keys_command_shell_and_elevation",
    "GpgTrustCommand": "test_gpg_trust_command_shell_and_elevation",
    # internal functions
    "_clean_keyid": "test_clean_keyid_strips_prefix_and_uppercases",
    "_copy_key_entries": "test_gpg_secret_keys_seam_returns_copies",
    "_import_spool_path": "test_import_spool_path_is_dest_scoped",
    "_key_spool_path": "test_gpg_key_install_command_quotes_unsafe_paths",
    "_keyring_removal_commands": "test_gpg_keys_command_keyring_isolates_keyboxd_configuration",
    "_matches_keyid": "test_matches_keyid_forms",
    "_parse_key_records": "test_gpg_secret_keys_seam_returns_copies",
}


# Pytest mappings for hardware: facts, operations, command descriptors, and the
# internal functions listed on zcustom_docs/hardware/internals.md.
_HARDWARE_PYTESTS = {
    # facts
    "BlockDevices": "test_block_devices_gather_fact_across_hosts",
    "CpuInfo": "test_cpu_info_gather_fact_across_hosts",
    "Cpus": "test_cpus_gather_fact_across_hosts",
    "DefaultIpv4Address": "test_default_ipv4_address_gather_fact_across_hosts",
    "DiskStats": "test_disk_stats_gather_fact_across_hosts",
    "DmiInfo": "test_dmi_info_gather_fact_across_hosts",
    "Ipv4Addrs": "test_ipv4_addrs_gather_fact_across_hosts",
    "Ipv6Addrs": "test_ipv6_addrs_gather_fact_across_hosts",
    "LsBlk": "test_lsblk_gather_fact_across_hosts",
    "Memory": "test_memory_gather_fact_across_hosts",
    "NetworkDevices": "test_network_devices_gather_fact_across_hosts",
    "SmbiosInfo": "test_smbios_info_gather_fact_across_hosts",
    "SwapEnabled": "test_swap_enabled_gather_fact_across_hosts",
    # internal functions
    "_addrs_from_json": "test_ipv6_addrs_gather_fact_across_hosts",
    "_addrs_from_text": "test_ipv6_addrs_gather_fact_across_hosts",
    "_copy_device": "test_network_devices_seam_returns_a_copy",
    "_copy_lsblk_nodes": "test_lsblk_seam_returns_a_deep_copy",
    "_devices_from_json": "test_network_devices_gather_fact_across_hosts",
    "_devices_from_text": "test_network_devices_gather_fact_across_hosts",
    "_mask": "test_network_devices_gather_fact_across_hosts",
}


# Pytest mappings for incus: facts, operations, command descriptors, and the
# internal functions listed on zcustom_docs/incus/internals.md.
_INCUS_PYTESTS = {
    # facts
    "IncusInstances": "test_incus_elevated_fact_reports_missing_binary",
    "IncusNetworks": "test_incus_elevated_fact_transport_forwards_flags",
    "IncusProfiles": "test_incus_elevated_fact_transport_forwards_flags",
    "IncusStoragePools": "test_incus_elevated_fact_transport_forwards_flags",
    # operations
    "ensure_instance": "test_ensure_instance_send_command_reconciles_config_and_power",
    "ensure_network": "test_ensure_network_send_command_creates_and_reconciles",
    "ensure_profile": "test_ensure_profile_send_command_creates_and_converges",
    "ensure_storage_pool": "test_ensure_storage_pool_applies_via_send_command_and_converges",
    # command descriptors
    "IncusInitCommand": "test_incus_descriptor_shells_quote_user_values",
    "IncusLaunchCommand": "test_incus_descriptor_shells_quote_user_values",
    "IncusNetworkCreateCommand": "test_incus_descriptor_shells_quote_user_values",
    "IncusProfileCreateCommand": "test_incus_descriptor_shells_quote_user_values",
    "IncusProfileDeviceAddCommand": "test_incus_descriptor_shells_quote_user_values",
    "IncusProfileDeviceSetCommand": "test_incus_descriptor_shells_quote_user_values",
    "IncusSetCommand": "test_incus_descriptor_shells_quote_user_values",
    "IncusStateCommand": "test_incus_descriptor_shells_quote_user_values",
    "IncusStorageCreateCommand": "test_incus_descriptor_shells_quote_user_values",
    # internal functions
    "_config_pairs": "test_ensure_instance_send_command_reconciles_config_and_power",
    "_device_pairs": "test_ensure_profile_device_set_preserves_type_and_stale_devices",
    "_parse_named_json": "test_incus_elevated_fact_transport_forwards_flags",
    "_project_flag": "test_incus_descriptor_shells_quote_user_values",
    "_render_pairs": "test_incus_descriptor_shells_quote_user_values",
}


# Pytest mappings for iptables: facts, operations, command descriptors, and the
# internal functions listed on zcustom_docs/iptables/internals.md.
_IPTABLES_PYTESTS = {
    # facts
    "Ip6tablesChains": "test_ip6_chains_seam_is_separate",
    "Ip6tablesPersistence": "test_persistence_seam_defaults_to_drifted",
    "Ip6tablesRules": "test_ip6_rules_seam_is_separate",
    "Ip6tablesRulesOrdered": "test_ip6_ordered_seam_is_separate",
    "Ip6tablesTables": "test_tables_seams_copy_on_read",
    "Ip6tablesVersion": "test_ip6_version_seam_is_separate",
    "IpSets": "test_ipsets_seam_copies_the_member_lists",
    "IptablesChains": "test_denied_chains_read_reloads_elevated",
    "IptablesModules": "test_modules_seam_copies_on_read",
    "IptablesPersistence": "test_persistence_seam_defaults_to_drifted",
    "IptablesRules": "test_missing_binary_raises_command_not_found",
    "IptablesRulesOrdered": "test_ip6_ordered_seam_is_separate",
    "IptablesTables": "test_gather_fact_tables_over_canned_shells",
    "IptablesVersion": "test_ip6_version_seam_is_separate",
    # operations
    "chain": "test_two_host_lockstep_chain_creation",
    "flush": "test_invalid_wait_fails_before_reading_facts",
    "ipset": "test_ipset_end_to_end_create_then_noop",
    "policy": "test_invalid_wait_fails_before_reading_facts",
    "restore": "test_restore_end_to_end_wait_true_restore_then_noop",
    "rule": "test_rule_end_to_end_add_then_noop",
    "save": "test_firewall_composition_end_to_end",
    "zero": "test_invalid_wait_fails_before_reading_facts",
    # command descriptors
    "IpsetCreateCommand": "test_ipset_commands_render_create_destroy_and_membership",
    "IpsetDestroyCommand": "test_ipset_commands_render_create_destroy_and_membership",
    "IpsetEntryCommand": "test_ipset_commands_render_create_destroy_and_membership",
    "IptablesChainCommand": "test_chain_command_renders_create_and_delete",
    "IptablesFlushCommand": "test_flush_and_zero_commands_render_the_scope",
    "IptablesPolicyCommand": "test_policy_command_renders_and_elevates",
    "IptablesRestoreCommand": "test_restore_command_wraps_the_redirect",
    "IptablesRuleCommand": "test_rule_command_renders_the_three_verbs",
    "IptablesSaveCommand": "test_save_command_wraps_the_redirect",
    "IptablesZeroCommand": "test_flush_and_zero_commands_render_the_scope",
    # internal functions
    "_binary": "test_wait_commands_render_native_xtables_options",
    "_canonical_extras": "test_canonical_extras_sorts_only_the_set_valued_flags",
    "_canonical_rule": "test_canonical_extras_sorts_only_the_set_valued_flags",
    "_copy_rule": "test_ip6_ordered_seam_is_separate",
    "_drop_probe_tool_noise": "test_invalid_wait_fails_before_reading_facts",
    "_normalize_host": "test_ip6_ordered_seam_is_separate",
    "_normalize_icmp_code": "test_normalize_icmp_type_symbolic_and_numeric",
    "_normalize_icmp_type": "test_normalize_icmp_type_symbolic_and_numeric",
    "_parse_extras": "test_parse_extras_sorts_and_joins_values",
    "_parse_iptables_rule": "test_parse_iptables_rule_negations_and_named_keys",
    "_persistence_command": "test_persistence_seam_defaults_to_drifted",
    "_root_read": "test_invalid_wait_fails_before_reading_facts",
    "_root_read_shell": "test_invalid_wait_fails_before_reading_facts",
    "_seam_denied": "test_invalid_wait_fails_before_reading_facts",
    "_wait_args": "test_wait_args_reject_invalid_values",
}


# Pytest mappings for logrotate: facts, operations, command descriptors, and the
# internal functions listed on zcustom_docs/logrotate/internals.md.
_LOGROTATE_PYTESTS = {
    # facts
    "LogrotateConfig": "test_config_simulated_projection_and_copy",
    "LogrotateStatus": "test_status_simulated_seam_and_copy",
    "LogrotateVersion": "test_version_simulated_seam",
    # operations
    "rotate": "test_operations_absorb_unknown_kwargs",
    "rule": "test_send_command_seams_apply_rule_removal_and_service_transitions",
    "service": "test_send_command_seams_apply_rule_removal_and_service_transitions",
    "validate": "test_operations_absorb_unknown_kwargs",
    # command descriptors
    "LogrotateInstallCommand": "test_send_command_seams_apply_rule_removal_and_service_transitions",
    "LogrotateRemoveCommand": "test_send_command_seams_apply_rule_removal_and_service_transitions",
    "LogrotateRotateCommand": "test_end_to_end_dry_run_apply_and_repeat_noop",
    "LogrotateServiceCommand": "test_end_to_end_dry_run_apply_and_repeat_noop",
    "LogrotateUploadCommand": "test_upload_creates_or_verifies_private_spool_directory",
    "LogrotateValidateCommand": "test_send_command_seams_apply_rule_removal_and_service_transitions",
    # internal functions
    "_config_records": "test_config_simulated_projection_and_copy",
    "_empty_rule": "test_config_simulated_projection_and_copy",
    "_parse_config_text": "test_config_simulated_projection_and_copy",
    "_render_rule": "test_send_command_seams_apply_rule_removal_and_service_transitions",
    "_spool_path": "test_upload_creates_or_verifies_private_spool_directory",
    "_validate_path": "test_config_simulated_projection_and_copy",
}


# Pytest mappings for lxc: facts, operations, command descriptors, and the
# internal functions listed on zcustom_docs/lxc/internals.md.
_LXC_PYTESTS = {
    # facts
    "LxcConfig": "test_all_simulated_seams_are_copied_and_elevation_selects_identity",
    "LxcConfigFile": "test_all_simulated_seams_are_copied_and_elevation_selects_identity",
    "LxcConfigPath": "test_all_simulated_seams_are_copied_and_elevation_selects_identity",
    "LxcContainerInfo": "test_all_simulated_seams_are_copied_and_elevation_selects_identity",
    "LxcContainers": "test_all_simulated_seams_are_copied_and_elevation_selects_identity",
    "LxcSnapshots": "test_all_simulated_seams_are_copied_and_elevation_selects_identity",
    "LxcTemplates": "test_all_simulated_seams_are_copied_and_elevation_selects_identity",
    # operations
    "attach": "test_operations_absorb_unknown_kwargs",
    "config": "test_operations_absorb_unknown_kwargs",
    "container": "test_container_missing_tools_still_fail_apply_and_unrelated_plan_errors",
    "snapshot": "test_operations_absorb_unknown_kwargs",
    "state": "test_operations_absorb_unknown_kwargs",
    # command descriptors
    "LxcCommand": "test_lxc_command_descriptor_pure_contracts",
    "LxcConfigInstallCommand": "test_merge_install_command_refuses_missing_dest",
    "LxcConfigUploadCommand": "test_spool_upload_rendering_and_deterministic_install",
    # internal functions
    "_config_file_command": "test_config_file_command_self_wraps_compound_for_elevation",
    "_config_pairs": "test_container_planning_without_installed_tools_plans_create_config_and_start",
    "_config_spool_path": "test_spool_upload_rendering_and_deterministic_install",
    "_fact_seam": "test_facts_route_shells_and_privilege_flags_without_seams",
    "_fact_shell": "test_facts_route_shells_and_privilege_flags_without_seams",
    "_parse_config": "test_all_simulated_seams_are_copied_and_elevation_selects_identity",
    "_tools_missing_at_plan_time": "test_container_missing_tools_still_fail_apply_and_unrelated_plan_errors",
    "_transform_config": "test_config_transform_preserves_comments_order_and_fixpoint",
    "_validate_container_name": "test_privileged_facts_propagate_command_and_privilege_errors",
}


# Pytest mappings for lxd: facts, operations, command descriptors, and the
# internal functions listed on zcustom_docs/lxd/internals.md.
_LXD_PYTESTS = {
    # facts
    "LxdContainers": "test_containers_reads_the_simulated_seam",
    "LxdImageAliases": "test_image_aliases_reads_the_simulated_seam",
    "LxdImages": "test_images_reads_the_simulated_seam",
    "LxdInstanceConfig": "test_instance_config_reads_the_simulated_seam",
    "LxdInstanceSnapshots": "test_instance_snapshots_reads_the_simulated_seam",
    "LxdInstanceState": "test_instance_state_reads_the_simulated_seam",
    "LxdInstances": "test_instances_reads_the_simulated_seam",
    "LxdNetworks": "test_networks_reads_the_simulated_seam",
    "LxdOperations": "test_operations_reads_the_simulated_seam",
    "LxdProfiles": "test_profiles_reads_the_simulated_seam",
    "LxdProjectConfig": "test_project_config_reads_the_simulated_seam",
    "LxdProjects": "test_projects_reads_the_simulated_seam",
    "LxdServerInfo": "test_server_info_reads_the_simulated_seam",
    "LxdServerResources": "test_server_resources_reads_the_simulated_seam",
    "LxdStoragePools": "test_storage_pools_reads_the_simulated_seam",
    "LxdStorageVolumes": "test_storage_volumes_reads_the_simulated_seam",
    # operations
    "container": "test_container_op_delete_absent_is_a_noop_and_absorbs_kwargs",
    "image": "test_image_and_alias_arms_keep_both_views_consistent",
    "image_alias": "test_lxd_namespace_exports_operations_and_descriptors",
    "instance": "test_launch_arm_fills_every_instance_view_then_noops",
    "instance_config": "test_lxd_namespace_exports_operations_and_descriptors",
    "instance_copy": "test_lxd_namespace_exports_operations_and_descriptors",
    "instance_snapshot": "test_lxd_lifecycle_pipeline_on_a_seeded_instance",
    "instance_state": "test_lxd_lifecycle_pipeline_on_a_seeded_instance",
    "network": "test_lxd_provisioning_pipeline_in_lockstep",
    "operation": "test_lxd_operation_end_to_end_cancel_then_wait",
    "profile": "test_lxd_provisioning_pipeline_in_lockstep",
    "project": "test_lxd_provisioning_pipeline_in_lockstep",
    "storage_pool": "test_lxd_determinism_violation_is_a_hard_error",
    "storage_volume": "test_lxd_provisioning_pipeline_in_lockstep",
    # command descriptors
    "LxdCopyCommand": "test_copy_command_renders_flags_and_the_dest_remote",
    "LxdDeleteCommand": "test_snapshot_restore_and_delete_arms",
    "LxdDeviceCommand": "test_device_command_renders_add_and_remove",
    "LxdImageAliasCommand": "test_image_and_alias_arms_keep_both_views_consistent",
    "LxdImageCommand": "test_image_command_renders_copy_and_delete",
    "LxdLaunchCommand": "test_launch_command_renders_baseline_parity_shells",
    "LxdNetworkCommand": "test_network_command_renders_type_and_creation_config",
    "LxdOperationCancelCommand": "test_operation_arms_prune_the_id_without_awaiting_wait",
    "LxdOperationWaitCommand": "test_operation_arms_prune_the_id_without_awaiting_wait",
    "LxdProfileAssignCommand": "test_config_device_and_profile_arms_refresh_the_expansion",
    "LxdProfileCommand": "test_config_device_and_profile_arms_refresh_the_expansion",
    "LxdProjectCommand": "test_project_command_renders_the_c_flags",
    "LxdRestoreCommand": "test_snapshot_and_restore_commands_render_stateful",
    "LxdSetCommand": "test_set_command_renders_set_and_unset_for_every_resource",
    "LxdSnapshotCommand": "test_snapshot_and_restore_commands_render_stateful",
    "LxdStateCommand": "test_state_command_renders_the_five_verbs_and_flags",
    "LxdStoragePoolCommand": "test_lxd_dry_run_sends_nothing",
    "LxdStorageVolumeCommand": "test_network_project_pool_and_volume_arms",
    # internal functions
    "_config_pairs": "test_config_pairs_splits_on_the_first_equals",
    "_device_props": "test_device_props_and_is_fingerprint",
    "_is_fingerprint": "test_device_props_and_is_fingerprint",
    "_lxc_command": "test_lxc_command_renders_the_project_flag_only_when_set",
    "_lxc_query": "test_lxd_lifecycle_pipeline_on_a_seeded_instance",
    "_parse_json": "test_parse_json_joins_lines_and_reads_empty_as_none",
    "_remote_name": "test_remote_name_prefixes_only_a_non_empty_remote",
}


# Pytest mappings for mysql: facts, operations, command descriptors, and the
# internal functions listed on zcustom_docs/mysql/internals.md.
_MYSQL_PYTESTS = {
    # facts
    "MysqlBinaryLogs": "test_mysql_binary_logs_seam_copy_on_read",
    "MysqlColumns": "test_mysql_columns_seam_copy_on_read",
    "MysqlConnections": "test_mysql_connections_seam_copy_on_read",
    "MysqlDatabases": "test_mysql_databases_denied_read_rereads_elevated",
    "MysqlEngines": "test_mysql_engines_seam_copy_on_read",
    "MysqlIndexes": "test_mysql_indexes_seam_copy_on_read_and_narrowing",
    "MysqlPlugins": "test_mysql_plugins_seam_copy_on_read",
    "MysqlReplication": "test_mysql_replication_seam_copy_on_read",
    "MysqlStatus": "test_mysql_status_and_variables_seam_copy_on_read",
    "MysqlTables": "test_mysql_tables_statement_error_does_not_elevate",
    "MysqlUserGrants": "test_mysql_user_grants_denied_guarded_read_rereads_elevated",
    "MysqlUsers": "test_mysql_users_seam_copy_on_read",
    "MysqlVariables": "test_gather_fact_fans_out_across_hosts",
    # operations
    "database": "test_database_noop_when_elevated_read_sees_existing_database",
    "dump": "test_mysql_top_level_exports",
    "index": "test_mysql_provisioning_pipeline_in_lockstep",
    "kill": "test_mysql_top_level_exports",
    "load": "test_mysql_top_level_exports",
    "optimize": "test_mysql_top_level_exports",
    "plugin": "test_mysql_top_level_exports",
    "privileges": "test_mysql_top_level_exports",
    "replica": "test_mysql_top_level_exports",
    "role": "test_seam_role_membership_round_trip",
    "sql": "test_operations_absorb_extra_global_arguments",
    "table": "test_mysql_determinism_violation_is_a_hard_error",
    "user": "test_mysql_provisioning_pipeline_in_lockstep",
    "variable": "test_variable_op_request_keeps_name_a_meta_parameter",
    # command descriptors
    "MysqlDatabaseCommand": "test_command_shell_elevated_forms",
    "MysqlDumpCommand": "test_dump_command_rendering",
    "MysqlIndexCommand": "test_index_command_rendering",
    "MysqlKillCommand": "test_seam_kill_connection_and_query",
    "MysqlLoadCommand": "test_load_command_rendering",
    "MysqlOptimizeCommand": "test_seam_dump_marker_and_stateless_pass_arms",
    "MysqlPluginCommand": "test_plugin_command_rendering",
    "MysqlPrivilegesCommand": "test_privileges_command_rendering",
    "MysqlReplicaCommand": "test_replica_command_rendering",
    "MysqlRoleCommand": "test_role_command_rendering",
    "MysqlSqlCommand": "test_sql_command_rendering_and_connection_tail",
    "MysqlTableCommand": "test_table_command_rendering",
    "MysqlUserCommand": "test_user_command_rendering",
    "MysqlVariableCommand": "test_variable_command_rendering",
    # internal functions
    "_account": "test_account_doubles_embedded_double_quotes",
    "_mysql_base": "test_seam_dump_marker_and_stateless_pass_arms",
    "_mysql_sql": "test_mysql_sql_defaults_file_is_first_and_guard_appends",
    "_parse_rows": "test_parse_rows_header_keyed_and_null_marker",
    "_privilege_plan": "test_seam_dump_marker_and_stateless_pass_arms",
    "_quote_ident": "test_quote_ident_doubles_embedded_backticks",
    "_quote_literal": "test_quote_literal_doubles_quotes_and_backslashes",
    "_try_int": "test_try_int_coerces_numeric_text_only",
}


# Pytest mappings for netplan: facts, operations, command descriptors, and the
# internal functions listed on zcustom_docs/netplan/internals.md.
_NETPLAN_PYTESTS = {
    # facts
    "NetplanConfig": "test_gather_fact_fans_out_across_hosts",
    "NetplanFile": "test_netplan_file_without_any_privilege_tool_reads_absent",
    "NetplanFiles": "test_absent_command_mutates_every_file_store",
    "NetplanRenderer": "test_netplan_renderer_parse_reduces_every_scalar_shape",
    # operations
    "absent": "test_absent_spares_a_file_it_cannot_read",
    "apply": "test_apply_try_window_reaches_the_transport",
    "config": "test_config_installs_and_converges_through_the_seams",
    # command descriptors
    "NetplanApplyCommand": "test_descriptors_are_hashable_and_freeze",
    "NetplanFileInstallCommand": "test_netplan_exports",
    "NetplanFileRemoveCommand": "test_absent_command_mutates_every_file_store",
    "NetplanFileUploadCommand": "test_upload_command_is_a_non_shell_transfer",
    "NetplanGenerateCommand": "test_netplan_exports",
    # internal functions
    "_dedent": "test_dedent_strips_the_common_indent_and_keeps_blank_rows",
    "_netplan_text": "test_netplan_text_maps_every_empty_view_to_none",
    "_root_read": "test_non_denial_stderr_trailing_newline_skips_privileged_fallback",
    "_spool_path": "test_config_installs_and_converges_through_the_seams",
    "_yaml_node": "test_yaml_node_returns_a_nested_block_dedented",
}


# Pytest mappings for nftables: facts, operations, command descriptors, and the
# internal functions listed on zcustom_docs/nftables/internals.md.
_NFTABLES_PYTESTS = {
    # facts
    "NftablesChains": "test_privilege_unavailable_falls_back_to_empty_state",
    "NftablesRules": "test_chain_policy_update_preserves_rules",
    "NftablesRuleset": "test_missing_binary_and_elevated_refusal_fail_loud",
    "NftablesSets": "test_set_definition_and_element_reconciliation",
    "NftablesTables": "test_table_create_noop_remove",
    # operations
    "chain": "test_chain_create_reconcile_and_remove",
    "rule": "test_rule_comment_reaches_nft_as_a_double_quoted_string",
    "ruleset": "test_ruleset_pipelines_are_one_privilege_wrapped_transaction",
    "set": "test_set_definition_change_is_one_atomic_replacement",
    "set_elements": "test_structured_set_elements_round_trip_and_delete_canonically",
    "table": "test_table_create_noop_remove",
    # command descriptors
    "NftablesChainCommand": "test_chain_definition_is_one_valid_privilege_wrapped_transaction",
    "NftablesElementsCommand": "test_elements_add_and_delete_are_one_atomic_transaction",
    "NftablesRuleCommand": "test_descriptor_shells",
    "NftablesRulesetCommand": "test_ruleset_pipelines_are_one_privilege_wrapped_transaction",
    "NftablesSetCommand": "test_descriptor_shells",
    "NftablesTableCommand": "test_descriptor_shells",
    # internal functions
    "_chain_definition": "test_chain_policy_update_preserves_rules",
    "_chain_state": "test_chain_policy_update_preserves_rules",
    "_element_text": "test_privilege_unavailable_falls_back_to_empty_state",
    "_empty_ruleset": "test_privilege_unavailable_falls_back_to_empty_state",
    "_expression_text": "test_rule_comment_identity_update_and_handle_removal",
    "_json_value": "test_privilege_unavailable_falls_back_to_empty_state",
    "_matches": "test_privilege_unavailable_falls_back_to_empty_state",
    "_nft_string": "test_privilege_unavailable_falls_back_to_empty_state",
    "_nft_transaction_shell": "test_descriptor_lazy_shell_value_errors",
    "_normalize_chain": "test_privilege_unavailable_falls_back_to_empty_state",
    "_normalize_element_text": "test_privilege_unavailable_falls_back_to_empty_state",
    "_normalize_rule": "test_rule_comment_identity_update_and_handle_removal",
    "_normalize_set": "test_privilege_unavailable_falls_back_to_empty_state",
    "_normalize_timeout": "test_privilege_unavailable_falls_back_to_empty_state",
    "_object_scope": "test_privilege_unavailable_falls_back_to_empty_state",
    "_parse_json": "test_privilege_unavailable_falls_back_to_empty_state",
    "_parse_ruleset": "test_privilege_unavailable_falls_back_to_empty_state",
    "_priority_value": "test_rule_comment_identity_update_and_handle_removal",
    "_quoted_comment": "test_rule_comment_reaches_nft_as_a_double_quoted_string",
    "_root_read": "test_privilege_unavailable_falls_back_to_empty_state",
    "_rule_comment": "test_rule_comment_identity_update_and_handle_removal",
    "_rule_text": "test_rule_comment_identity_update_and_handle_removal",
    "_rules_equal": "test_chain_policy_update_preserves_rules",
    "_scope": "test_privilege_unavailable_falls_back_to_empty_state",
    "_set_definition": "test_set_definition_and_element_reconciliation",
    "_validate_family": "test_privilege_unavailable_falls_back_to_empty_state",
    "_validate_name": "test_privilege_unavailable_falls_back_to_empty_state",
    "_validate_policy": "test_chain_policy_update_preserves_rules",
}


# Pytest mappings for npm: facts, operations, command descriptors, and the
# internal functions listed on zcustom_docs/npm/internals.md.
_NPM_PYTESTS = {
    # facts
    "NpmOutdated": "test_npm_outdated_simulated_seam_joins_current_versions",
    "NpmPackages": "test_gather_fact_npm_packages_fans_out",
    # operations
    "packages": "test_npm_packages_glob_pin_end_to_end_converges",
    # command descriptors
    "NpmCiCommand": "test_npm_ci_seam_supports_lockfile_v1",
    "NpmInstallCommand": "test_npm_packages_glob_pin_end_to_end_converges",
    "NpmPackageJsonCommand": "test_npm_package_json_seam_applies_the_manifest",
    "NpmRemoveCommand": "test_npm_remove_seam_glob_pin_drops_the_name",
    "NpmUpdateCommand": "test_npm_update_seam_applies_wanted_and_clears_pending",
    # internal functions
    "_environment_key": "test_environment_key_names_the_npm_scope",
    "_is_version_glob": "test_npm_version_glob_pin_helpers",
    "_npm_env": "test_npm_env_renders_the_command_environment",
    "_npm_executable": "test_npm_ci_seam_rebuilds_from_the_lockfile",
    "_npm_invocation": "test_npm_packages_latest_converges_after_simulated_update",
    "_npm_json_object": "test_npm_packages_latest_converges_after_simulated_update",
    "_npm_options": "test_npm_packages_latest_threads_options_into_fact_and_update",
    "_npm_package_spec": "test_npm_package_spec_translates_the_pin_to_npm_grammar",
    "_npm_split_spec": "test_npm_split_spec_inverts_the_translation",
    "_pin_satisfied_by": "test_npm_version_glob_pin_helpers",
    "_pin_satisfied_by_any": "test_npm_version_glob_pin_helpers",
    "_split_version": "test_split_version_splits_at_the_last_equals",
}


# Pytest mappings for openrc: facts, operations, command descriptors, and the
# internal functions listed on zcustom_docs/openrc/internals.md.
_OPENRC_PYTESTS = {
    # facts
    "OpenrcConfigFile": "test_config_install_seam_moves_the_spool_and_stats_the_dest",
    "OpenrcEnabled": "test_gather_fact_openrc_enabled_over_canned_shells",
    "OpenrcRunlevels": "test_openrc_runlevels_seam_returns_copies",
    "OpenrcServices": "test_gather_fact_openrc_services_reads_simulated_seams",
    "OpenrcStatus": "test_gather_fact_openrc_status_reads_simulated_seams",
    "OpenrcVersion": "test_gather_fact_openrc_version_reads_simulated_seams",
    # operations
    "config": "test_config_end_to_end_set_then_noop_under_doas",
    "custom_runlevel": "test_openrc_custom_runlevel_end_to_end_create_stack_then_noop",
    "runlevel": "test_openrc_runlevel_end_to_end_add_then_noop",
    "service": "test_openrc_service_end_to_end_start_then_noop_under_doas",
    # command descriptors
    "OpenrcConfigInstallCommand": "test_openrc_config_install_quotes_paths_with_spaces",
    "OpenrcConfigUploadCommand": "test_openrc_config_upload_str_and_never_elevates",
    "RcServiceCommand": "test_rc_service_command_is_elevated_by_doas",
    "RcUpdateCommand": "test_rc_update_command_renders_the_stack_flag",
    "RunlevelCommand": "test_runlevel_command_renders_mkdir_and_rm",
    # internal functions
    "_config_key_pattern": "test_set_config_value_does_not_match_other_keys",
    "_config_spool_path": "test_config_spool_path_is_dest_derived_and_deterministic",
    "_set_config_value": "test_set_config_value_replaces_active_and_commented_assignments",
    "_unset_config_value": "test_unset_config_value_keeps_a_missing_trailing_newline",
}


# Pytest mappings for pam_u2f: facts, operations, command descriptors, and the
# internal functions listed on zcustom_docs/pam_u2f/internals.md.
_PAM_U2F_PYTESTS = {
    # facts
    "PamServiceU2fRule": "test_service_rule_rejects_invalid_service_name",
    "PamU2fConfig": "test_protected_file_privilege_unavailable_and_simulated_seams",
    "PamU2fInstalled": "test_installed_simulated_host_seam",
    "PamU2fMappings": "test_facts_simulated_host_seams_and_copy_isolation",
    # operations
    "configure_pam_u2f": "test_configure_installs_deterministic_content_then_converges",
    "enable_pam_u2f_service": "test_enable_service_appends_once_and_preserves_existing_rule",
    "install_pam_u2f": "test_install_is_idempotent_and_kwargs_are_absorbed",
    "sync_u2f_mappings": "test_sync_mappings_replaces_removes_and_repairs_permissions",
    # command descriptors
    "PamU2fFileInstallCommand": "test_package_and_file_descriptors",
    "PamU2fFilePermissionsCommand": "test_package_and_file_descriptors",
    "PamU2fFileUploadCommand": "test_package_and_file_descriptors",
    "PamU2fInstallCommand": "test_package_and_file_descriptors",
    # internal functions
    "_parse_file": "test_run_prepare_apply_dry_and_second_pass_convergence",
    "_render_config": "test_render_config_and_mappings_sorted",
    "_render_mappings": "test_render_config_and_mappings_sorted",
    "_service_path": "test_enable_service_appends_once_and_preserves_existing_rule",
    "_spool_path": "test_configure_installs_deterministic_content_then_converges",
    "_validate_config": "test_operations_forward_requested_privilege_to_protected_reads",
    "_validate_mappings": "test_sync_mappings_replaces_removes_and_repairs_permissions",
    "_validate_mode": "test_run_prepare_apply_dry_and_second_pass_convergence",
    "_validate_rule": "test_enable_service_appends_once_and_preserves_existing_rule",
    "_validate_service": "test_enable_service_appends_once_and_preserves_existing_rule",
}


# Pytest mappings for pip: facts, operations, command descriptors, and the
# internal functions listed on zcustom_docs/pip/internals.md.
_PIP_PYTESTS = {
    # facts
    "PipPackages": "test_gather_fact_pip_packages_fans_out",
    # operations
    "packages": "test_pip_packages_end_to_end_install_then_noop",
    "venv": "test_pip_venv_end_to_end_create_then_noop",
    "virtualenv": "test_pip_venv_dry_run_plans_without_sending",
    # command descriptors
    "PipForceReinstallCommand": "test_pip_force_reinstall_seam_records_versions",
    "PipInstallCommand": "test_pip_packages_dry_run_plans_without_sending",
    "PipRemoveCommand": "test_pip_remove_seam_glob_pin_drops_a_matching_version",
    "PipRequirementsCommand": "test_pip_requirements_seam_applies_the_file",
    "PipUpgradeCommand": "test_pip_upgrade_seam_leaves_versions",
    "PipVenvCreateCommand": "test_pip_venv_dry_run_plans_without_sending",
    "PipVenvRemoveCommand": "test_pip_venv_remove_seam_drops_the_tree",
    # internal functions
    "_has_supported_uri_scheme": "test_pip_requirement_version_matching_helpers",
    "_has_version_constraint": "test_pip_force_reinstall_seam_records_versions",
    "_is_non_requirement_pip_input": "test_pip_requirement_version_matching_helpers",
    "_is_uri_or_path_input": "test_pip_requirement_version_matching_helpers",
    "_normalize_name": "test_pip_install_seam_normalizes_the_name",
    "_parse_requirement": "test_pip_parse_requirement_preserves_non_requirement_pip_inputs",
    "_pin_satisfied_by": "test_pip_packages_glob_pin_end_to_end_converges",
    "_pin_satisfied_by_any": "test_pip_remove_seam_glob_pin_drops_a_matching_version",
    "_requirement_name": "test_pip_requirement_version_matching_helpers",
    "_requirement_satisfied_by": "test_pip_requirement_version_matching_helpers",
    "_split_pin": "test_pip_split_pin_keeps_the_equals_remainder_whole",
    "_venv": "test_pip_venv_dry_run_plans_without_sending",
}


# Pytest mappings for pnpm: facts, operations, command descriptors, and the
# internal functions listed on zcustom_docs/pnpm/internals.md.
_PNPM_PYTESTS = {
    # facts
    "PnpmModulesUpToDate": "test_pnpm_modules_up_to_date_seam_reads_state",
    "PnpmOutdated": "test_gather_fact_pnpm_outdated_fans_out",
    "PnpmPackages": "test_pnpm_packages_end_to_end_dry_run_install_and_second_pass_noop",
    "PnpmVersion": "test_gather_fact_pnpm_version_fans_out",
    # operations
    "install": "test_elevated_project_install_converges_without_touching_login_state",
    "packages": "test_elevated_packages_install_converges_without_touching_login_tree",
    "run": "test_pnpm_run_absorbs_unknown_kwargs_and_tuple_args",
    "update": "test_pnpm_update_end_to_end_dry_run_and_second_pass_noop",
    # command descriptors
    "PnpmInstallCommand": "test_pnpm_descriptors_quote_user_data_and_support_elevation",
    "PnpmProjectInstallCommand": "test_pnpm_command_seams_mutate_only_the_addressed_state",
    "PnpmProjectUpdateCommand": "test_pnpm_project_update_seam_converges_only_the_selected_identity",
    "PnpmRemoveCommand": "test_pnpm_send_command_targets_the_requested_package_tree",
    "PnpmRunCommand": "test_pnpm_descriptors_quote_user_data_and_support_elevation",
    "PnpmUpdateCommand": "test_pnpm_send_command_targets_the_requested_package_tree",
    # internal functions
    "_pnpm_command": "test_pnpm_command_seams_mutate_only_the_addressed_state",
    "_pnpm_json_object": "test_elevated_project_commands_end_to_end_render_complete_shell",
    "_pnpm_json_projects": "test_pnpm_send_command_targets_the_requested_package_tree",
    "_pnpm_package_spec": "test_pnpm_pin_helpers_translate_reemote_spelling",
    "_pnpm_shell_command": "test_pnpm_command_seams_mutate_only_the_addressed_state",
    "_pnpm_split_spec": "test_pnpm_pin_helpers_translate_reemote_spelling",
    "_scope_key": "test_pnpm_send_command_targets_the_requested_package_tree",
    "_split_version": "test_pnpm_pin_helpers_translate_reemote_spelling",
}


# Pytest mappings for podman: facts, operations, command descriptors, and the
# internal functions listed on zcustom_docs/podman/internals.md.
_PODMAN_PYTESTS = {
    # facts
    "PodmanContainerInspect": "test_gather_fact_passes_inspect_reference_in_inventory_order",
    "PodmanImageInspect": "test_inspect_transport_preserves_unicode_json_separators",
    "PodmanImages": "test_raw_fields_order_null_and_escaped_newlines_are_preserved",
    "PodmanNetworks": "test_fact_backed_operations_read_as_the_request_identity",
    "PodmanPods": "test_seam_returns_a_deep_copy",
    "PodmanPs": "test_gather_fact_uses_real_transport_per_host",
    "PodmanQuadlets": "test_seam_returns_a_deep_copy",
    "PodmanSystemInfo": "test_raw_fields_order_null_and_escaped_newlines_are_preserved",
    "PodmanVolumes": "test_fact_backed_operations_read_as_the_request_identity",
    # operations
    "build": "test_podman_build_absorbs_unknown_kwargs",
    "compose": "test_podman_operations_are_namespace_only",
    "container": "test_podman_container_end_to_end_dry_run_plan_apply_and_noop",
    "container_exec": "test_podman_container_exec_descriptor_supports_argv",
    "image": "test_podman_simulated_image_pull_stores_a_normalized_reference",
    "network": "test_fact_backed_operations_read_as_the_request_identity",
    "prune": "test_podman_stateless_operations_execute_in_lockstep_order",
    "volume": "test_podman_repeated_operation_is_noop_during_apply_not_prepare",
    # command descriptors
    "PodmanBuildCommand": "test_podman_image_build_and_volume_seams_update_facts",
    "PodmanComposeCommand": "test_podman_operation_descriptors_are_hashable_and_exported",
    "PodmanContainerCommand": "test_podman_container_end_to_end_dry_run_plan_apply_and_noop",
    "PodmanContainerExecCommand": "test_podman_container_exec_descriptor_supports_argv",
    "PodmanImageCommand": "test_podman_simulated_digest_pull_survives_default_prune",
    "PodmanNetworkCommand": "test_podman_network_and_prune_seams_update_facts",
    "PodmanPruneCommand": "test_podman_simulated_digest_pull_survives_default_prune",
    "PodmanVolumeCommand": "test_podman_image_build_and_volume_seams_update_facts",
    # internal functions
    "_canonical_image_digest_reference": "test_podman_simulated_image_pull_stores_a_normalized_reference",
    "_canonical_image_reference": "test_podman_simulated_image_pull_stores_a_normalized_reference",
    "_canonical_image_repository": "test_fact_backed_operations_read_as_the_request_identity",
    "_container_exists": "test_podman_container_exec_descriptor_supports_argv",
    "_image_exists": "test_fact_backed_operations_read_as_the_request_identity",
    "_image_id_exists": "test_fact_backed_operations_read_as_the_request_identity",
    "_image_tag": "test_fact_backed_operations_read_as_the_request_identity",
    "_parse_podman_inspect": "test_inspect_seam_returns_a_deep_copy",
    "_parse_podman_json": "test_seam_returns_a_deep_copy",
    "_tuple_option": "test_fact_backed_operations_read_as_the_request_identity",
}


# Pytest mappings for postgresql: facts, operations, command descriptors, and the
# internal functions listed on zcustom_docs/postgresql/internals.md.
_POSTGRESQL_PYTESTS = {
    # facts
    "PostgresqlConnections": "test_connections_reads_the_simulated_seam",
    "PostgresqlDatabases": "test_databases_no_hba_entry_read_rereads_elevated",
    "PostgresqlDefaultPrivileges": "test_default_privileges_seam_is_database_keyed",
    "PostgresqlExtensions": "test_extensions_seam_is_database_keyed",
    "PostgresqlIndexes": "test_indexes_seam_is_database_keyed",
    "PostgresqlPrivileges": "test_privileges_seam_is_database_keyed",
    "PostgresqlPublications": "test_publications_seam_copies_the_tables_list",
    "PostgresqlReplication": "test_replication_reads_the_simulated_seam",
    "PostgresqlRoleMemberships": "test_role_memberships_reads_the_simulated_seam",
    "PostgresqlRoles": "test_roles_peer_auth_read_rereads_elevated",
    "PostgresqlSchemas": "test_schemas_seam_is_database_keyed",
    "PostgresqlSettings": "test_settings_reads_the_simulated_seam",
    "PostgresqlSubscriptions": "test_subscriptions_seam_copies_the_publications_list",
    "PostgresqlTables": "test_tables_statement_error_does_not_elevate",
    "PostgresqlTablespaces": "test_tablespaces_reads_the_simulated_seam",
    # operations
    "database": "test_database_seam_create_alter_drop",
    "dump": "test_postgresql_namespace_exports_operations_and_descriptors",
    "extension": "test_extension_seam_create_update_move_drop",
    "index": "test_index_seam_create_then_noop_then_drop",
    "load": "test_postgresql_namespace_exports_operations_and_descriptors",
    "membership": "test_postgresql_determinism_violation_is_a_hard_error",
    "privilege": "test_privilege_seam_grant_upgrade_and_revoke",
    "publication": "test_publication_seam_create_own_then_noop_then_drop",
    "role": "test_role_seam_create_alter_drop",
    "schema": "test_schema_seam_create_reown_drop",
    "setting": "test_setting_seam_set_then_noop_then_reset",
    "sql": "test_postgresql_namespace_exports_operations_and_descriptors",
    "subscription": "test_subscription_seam_create_disable_drop",
    "tablespace": "test_tablespace_seam_create_reown_drop",
    # command descriptors
    "PostgresqlDatabaseCommand": "test_database_seam_create_alter_drop",
    "PostgresqlDefaultPrivilegeCommand": "test_default_privs_seam_grant_upgrade_and_revoke",
    "PostgresqlDumpCommand": "test_dump_seam_writes_the_marker_file",
    "PostgresqlExtensionCommand": "test_extension_seam_create_update_move_drop",
    "PostgresqlIndexCommand": "test_index_seam_create_then_noop_then_drop",
    "PostgresqlLoadCommand": "test_load_seam_changes_no_catalog_state",
    "PostgresqlMembershipCommand": "test_membership_seam_grant_upgrade_downgrade_remove",
    "PostgresqlPrivilegeCommand": "test_privilege_seam_grant_upgrade_and_revoke",
    "PostgresqlPublicationCommand": "test_publication_seam_create_own_then_noop_then_drop",
    "PostgresqlRoleCommand": "test_role_seam_applies_bypassrls",
    "PostgresqlSchemaCommand": "test_postgresql_dry_run_sends_nothing",
    "PostgresqlSettingCommand": "test_setting_seam_set_then_noop_then_reset",
    "PostgresqlSqlCommand": "test_postgresql_namespace_exports_operations_and_descriptors",
    "PostgresqlSubscriptionCommand": "test_subscription_seam_create_disable_drop",
    "PostgresqlTablespaceCommand": "test_tablespace_seam_create_reown_drop",
    # internal functions
    "_normalize_object": "test_privileges_seam_is_database_keyed",
    "_parse_array": "test_parse_array_literals",
    "_parse_rows": "test_parse_rows_drops_the_row_count_trailer",
    "_psql_base": "test_postgresql_provisioning_pipeline_in_lockstep",
    "_psql_sql": "test_psql_sql_flag_order_and_quoting",
    "_qualified_table": "test_publication_seam_create_own_then_noop_then_drop",
    "_quote_ident": "test_quote_ident_doubles_embedded_quotes",
    "_quote_literal": "test_quote_literal_doubles_single_quotes",
    "_quote_qualified": "test_quote_qualified_splits_on_dots",
    "_try_int": "test_postgresql_provisioning_pipeline_in_lockstep",
}


# Pytest mappings for qm: facts, operations, command descriptors, and the
# internal functions listed on zcustom_docs/qm/internals.md.
_QM_PYTESTS = {
    # facts
    "QemuLocalNode": "test_all_simulated_seams_are_copied_and_elevation_selects_identity",
    "QemuNextVmId": "test_all_simulated_seams_are_copied_and_elevation_selects_identity",
    "QemuVmConfig": "test_all_simulated_seams_are_copied_and_elevation_selects_identity",
    "QemuVmLock": "test_all_simulated_seams_are_copied_and_elevation_selects_identity",
    "QemuVmSnapshots": "test_all_simulated_seams_are_copied_and_elevation_selects_identity",
    "QemuVmStatus": "test_all_simulated_seams_are_copied_and_elevation_selects_identity",
    "QemuVms": "test_all_simulated_seams_are_copied_and_elevation_selects_identity",
    # operations
    "clone": "test_clone_refuses_a_source_that_lives_on_another_node",
    "cloudinit": "test_cloudinit_regenerates_the_seed_whenever_the_guest_exists",
    "config": "test_config_sets_and_deletes_in_one_command",
    "disk": "test_disk_attaches_grows_to_an_absolute_total_and_unlinks",
    "rollback": "test_rollback_is_idempotent_on_the_parent_key",
    "snapshot": "test_snapshot_create_and_delete_converge_on_the_listing",
    "state": "test_state_restart_cycles_a_running_guest_and_starts_a_stopped_one",
    "suspend": "test_suspend_parks_a_running_guest_and_settles_on_its_status",
    "template": "test_template_converts_a_stopped_guest_once",
    "unlock": "test_unlock_clears_only_a_lock_the_guest_actually_holds",
    "vm": "test_vm_stops_a_running_guest_before_destroying_it",
    "wait": "test_wait_blocks_only_while_the_guest_still_has_a_process",
    # command descriptors
    "QemuCommand": "test_lifecycle_descriptor_rendering",
    # internal functions
    "_bool": "test_a_guest_on_another_node_is_refused_rather_than_read_as_absent",
    "_drive_size": "test_size_helpers_round_trip_proxmox_notation",
    "_drive_size_set": "test_size_helpers_round_trip_proxmox_notation",
    "_fact_seam": "test_all_simulated_seams_are_copied_and_elevation_selects_identity",
    "_fact_shell": "test_all_simulated_seams_are_copied_and_elevation_selects_identity",
    "_format_size": "test_size_helpers_round_trip_proxmox_notation",
    "_json_list": "test_all_simulated_seams_are_copied_and_elevation_selects_identity",
    "_local_vm": "test_all_simulated_seams_are_copied_and_elevation_selects_identity",
    "_option_pairs": "test_option_and_identifier_validators",
    "_parse_size": "test_size_helpers_round_trip_proxmox_notation",
    "_plan_only": "test_all_simulated_seams_are_copied_and_elevation_selects_identity",
    "_reconcile": "test_a_guest_on_another_node_is_refused_rather_than_read_as_absent",
    "_reject_remote": "test_all_simulated_seams_are_copied_and_elevation_selects_identity",
    "_template_vmid": "test_clone_refuses_a_source_that_lives_on_another_node",
    "_validate_drive": "test_all_simulated_seams_are_copied_and_elevation_selects_identity",
    "_validate_key": "test_all_simulated_seams_are_copied_and_elevation_selects_identity",
    "_validate_snapshot_name": "test_all_simulated_seams_are_copied_and_elevation_selects_identity",
    "_validate_vmid": "test_option_and_identifier_validators",
}


# Pytest mappings for quadlet: facts, operations, command descriptors, and the
# internal functions listed on zcustom_docs/quadlet/internals.md.
_QUADLET_PYTESTS = {
    # facts
    "QuadletGeneratedUnits": "test_quadlet_generated_units_seam_filters_requested",
    "QuadletGeneratorPath": "test_generator_path_fact_reads_seam_first",
    "QuadletLint": "test_quadlet_lint_absent_generator_raises_on_both_tiers",
    "QuadletUnits": "test_quadlet_units_reads_and_copies_seam",
    "UserLingerEnabled": "test_quadlet_lint_and_linger_seams",
    # operations
    "directory": "test_quadlet_operations_absorb_unknown_kwargs",
    "prune": "test_quadlet_operations_absorb_unknown_kwargs",
    "service": "test_service_mutator_updates_generated_state",
    "unit": "test_quadlet_unit_end_to_end_plan_apply_and_noop",
    "validate": "test_validate_stays_unchanged",
    # command descriptors
    "QuadletDirectoryCommand": "test_quadlet_operation_descriptors_are_hashable",
    "QuadletFileInstallCommand": "test_quadlet_operation_descriptors_are_hashable",
    "QuadletFileRemoveCommand": "test_quadlet_operation_descriptors_are_hashable",
    "QuadletFileUploadCommand": "test_quadlet_file_upload_str_and_transfer",
    "QuadletRemoveTreeCommand": "test_quadlet_operation_descriptors_are_hashable",
    "QuadletSystemctlCommand": "test_quadlet_operation_descriptors_are_hashable",
    "QuadletValidateCommand": "test_quadlet_lint_and_validate_shells_parse_as_posix_shell",
    # internal functions
    "_ensure_mode_int": "test_quadlet_operations_absorb_unknown_kwargs",
    "_generated_service_name": "test_service_mutator_updates_generated_state",
    "_modes_match": "test_quadlet_operations_absorb_unknown_kwargs",
    "_owners_match": "test_quadlet_operations_absorb_unknown_kwargs",
    "_quadlet_target": "test_quadlet_generated_units_seam_filters_requested",
    "_render_quadlet_ini": "test_unit_mutator_populates_seams",
    "_spool_path": "test_quadlet_generated_units_seam_filters_requested",
    "_systemctl_base": "test_quadlet_generated_units_seam_filters_requested",
}


# Pytest mappings for ruff: facts, operations, command descriptors, and the
# internal functions listed on zcustom_docs/ruff/internals.md.
_RUFF_PYTESTS = {
    # facts
    "RuffCheckIssues": "test_ruff_check_issues_seam_copies_nested_diagnostics",
    "RuffFormatDiff": "test_ruff_format_diff_simulated_seam",
    "RuffPath": "test_ruff_path_simulated_seam",
    "RuffVersion": "test_ruff_version_simulated_seam",
    # operations
    "check": "test_ruff_operations_absorb_unknown_kwargs",
    "config": "test_ruff_config_apply_then_converges_on_simulated_host",
    "fix": "test_ruff_fix_twice_shows_per_step_fresh_cache_noop",
    "format": "test_ruff_operations_absorb_unknown_kwargs",
    "installed": "test_ruff_installed_apply_then_converges_on_simulated_host",
    # command descriptors
    "RuffFormatCommand": "test_ruff_descriptors_mutate_only_their_own_state",
    "RuffInstallCommand": "test_ruff_descriptors_mutate_only_their_own_state",
    "RuffLintCommand": "test_ruff_descriptors_mutate_only_their_own_state",
    # internal functions
    "_check_options": "test_ruff_descriptors_mutate_only_their_own_state",
    "_has_applicable_fix": "test_ruff_fix_applicability",
    "_installer_command": "test_ruff_installed_remove_send_command_clears_seams",
    "_toml_dumps": "test_ruff_toml_serializes_quoted_keys_floats_and_empty_values",
    "_toml_key": "test_ruff_toml_serializes_quoted_keys_floats_and_empty_values",
    "_toml_value": "test_ruff_toml_serializes_quoted_keys_floats_and_empty_values",
    "_with_cwd": "test_ruff_descriptors_mutate_only_their_own_state",
}


# Pytest mappings for rustup: facts, operations, command descriptors, and the
# internal functions listed on zcustom_docs/rustup/internals.md.
_RUSTUP_PYTESTS = {
    # facts
    "RustupComponents": "test_rustup_components_reads_the_simulated_seam",
    "RustupDefaultToolchain": "test_rustup_default_toolchain_issues_one_listing",
    "RustupTargets": "test_gather_fact_rustup_targets_forwards_arguments",
    "RustupToolchains": "test_gather_fact_rustup_toolchains_fans_out",
    # operations
    "components": "test_rustup_operations_absorb_unknown_kwargs",
    "targets": "test_rustup_operations_absorb_unknown_kwargs",
    "toolchains": "test_rustup_toolchains_end_to_end_converges",
    # command descriptors
    "RustupComponentAddCommand": "test_rustup_seam_mutates_the_stores",
    "RustupComponentRemoveCommand": "test_rustup_removal_seam_reconciles_stores",
    "RustupDefaultCommand": "test_rustup_seam_mutates_the_stores",
    "RustupTargetAddCommand": "test_rustup_seam_mutates_the_stores",
    "RustupTargetRemoveCommand": "test_rustup_removal_seam_reconciles_stores",
    "RustupToolchainInstallCommand": "test_rustup_seam_mutates_the_stores",
    "RustupToolchainRemoveCommand": "test_rustup_removal_seam_reconciles_stores",
    # internal functions
    "_normalize_request": "test_rustup_removal_seam_reconciles_stores",
    "_rustup_shell": "test_rustup_shell_prefixes_a_quoted_rustup_home",
    "_toolchain_channel": "test_toolchain_channel_requires_a_whole_leading_field",
    "_toolchain_matches": "test_toolchain_matches_resolves_host_triple_boundary",
    "_toolchain_selector": "test_rustup_removal_seam_reconciles_stores",
}


# Pytest mappings for selinux: facts, operations, command descriptors, and the
# internal functions listed on zcustom_docs/selinux/internals.md.
_SELINUX_PYTESTS = {
    # facts
    "Booleans": "test_gather_fact_booleans_over_canned_shells",
    "FileContext": "test_file_context_seam_is_copied_on_read",
    "FileContextMapping": "test_file_context_mapping_denial_escalates_keeping_the_pipeline",
    "KernelEnabled": "test_kernel_enabled_end_to_end_change_then_noop_and_restore",
    "Mode": "test_gather_fact_mode_reads_simulated_seams",
    "Modules": "test_gather_fact_modules_reads_simulated_seams",
    "PermissiveDomains": "test_permissive_domains_seam_is_copied_on_read",
    "SEBoolean": "test_se_boolean_seam_projects_one_name",
    "SELogin": "test_se_login_seam_entries_are_copied_on_read",
    "SEPort": "test_se_port_seam_projects_one_pair",
    "SEPorts": "test_seports_denied_unprivileged_re_reads_elevated",
    "SEUser": "test_se_user_seam_copies_entries_and_roles",
    "SelinuxConfigFile": "test_selinux_config_file_gather_fact_forwards_the_path",
    # operations
    "autorelabel": "test_autorelabel_end_to_end_flag_then_noop",
    "boolean": "test_boolean_end_to_end_change_then_noop",
    "config": "test_config_duplicate_requests_second_is_apply_phase_noop",
    "file_context": "test_chcon_seam_seeds_and_edits_named_components",
    "file_context_mapping": "test_mapping_then_restorecon_end_to_end_composition",
    "kernel_enabled": "test_kernel_enabled_end_to_end_change_then_noop_and_restore",
    "login": "test_login_end_to_end_map_then_noop",
    "mode": "test_mode_end_to_end_switch_then_noop",
    "module": "test_module_end_to_end_install_then_disable_then_noop",
    "permissive_domain": "test_permissive_domain_end_to_end_add_then_noop",
    "port": "test_port_end_to_end_add_then_noop",
    "restorecon": "test_mapping_then_restorecon_end_to_end_composition",
    # command descriptors
    "AutorelabelCommand": "test_autorelabel_end_to_end_flag_then_noop",
    "ChconCommand": "test_chcon_seam_seeds_and_edits_named_components",
    "GrubbyCommand": "test_kernel_enabled_end_to_end_change_then_noop_and_restore",
    "RestoreconCommand": "test_restorecon_seam_without_recurse_covers_the_path_only",
    "SelinuxConfigInstallCommand": "test_selinux_config_install_quotes_paths_with_spaces",
    "SelinuxConfigUploadCommand": "test_selinux_config_upload_str_and_never_elevates",
    "SemanageFcontextCommand": "test_semanage_fcontext_seam_add_modify_delete",
    "SemanageLoginCommand": "test_login_end_to_end_map_then_noop",
    "SemanagePermissiveCommand": "test_permissive_domain_end_to_end_add_then_noop",
    "SemanagePortCommand": "test_port_end_to_end_add_then_noop",
    "SemoduleEnableCommand": "test_module_end_to_end_install_then_disable_then_noop",
    "SemoduleInstallCommand": "test_module_end_to_end_install_then_disable_then_noop",
    "SemoduleRemoveCommand": "test_semodule_seams_install_remove_and_enable",
    "SetenforceCommand": "test_mode_end_to_end_switch_then_noop",
    "SetseboolCommand": "test_boolean_dry_run_plans_without_sending",
    # internal functions
    "_config_key_pattern": "test_set_config_value_does_not_match_the_sibling_key",
    "_config_spool_path": "test_config_spool_path_is_dest_derived_and_deterministic",
    "_filter_ports": "test_gather_fact_se_ports_fans_out_the_filters",
    "_kernel_enabled": "test_kernel_enabled_end_to_end_change_then_noop_and_restore",
    "_set_config_value": "test_set_config_value_keeps_a_matching_sole_assignment_byte_for_byte",
    "_store_stdout": "test_port_end_to_end_add_then_noop",
}


# Pytest mappings for server: facts, operations, command descriptors, and the
# internal functions listed on zcustom_docs/server/internals.md.
_SERVER_PYTESTS = {
    # facts
    "Arch": "test_arch_reads_the_simulated_seam",
    "AuthorizedKeys": "test_authorized_keys_rejects_unsafe_tilde_usernames",
    "AuthorizedKeysFile": "test_authorized_keys_file_parses_the_marker_over_real_transport",
    "Date": "test_date_gather_fact_across_hosts",
    "EndpointReady": "test_endpoint_ready_jenkins_status_and_absent_marker",
    "Env": "test_env_rejects_unsafe_names_on_both_transports",
    "EtcHosts": "test_etc_hosts_gather_fact_forwards_the_path",
    "FipsEnabled": "test_fips_enabled_resolves_the_postgresql_auth_method_ternary",
    "Fqdn": "test_fqdn_gather_fact_across_hosts",
    "Fstab": "test_fstab_gather_fact_forwards_the_path",
    "GroupDetails": "test_group_details_gather_fact_across_hosts",
    "Groups": "test_groups_gather_fact_across_hosts",
    "HasGui": "test_linux_gui_agrees_with_has_gui_over_the_same_output",
    "Home": "test_home_rejects_unsafe_tilde_usernames",
    "Hostname": "test_hostname_gather_fact_across_hosts",
    "HttpEndpoint": "test_http_endpoint_rejects_a_bad_url_on_both_transports",
    "InitSystem": "test_init_system_gather_fact_across_hosts",
    "Kernel": "test_kernel_gather_fact_across_hosts",
    "KernelModules": "test_kernel_modules_gather_fact_across_hosts",
    "KernelVersion": "test_kernel_version_gather_fact_across_hosts",
    "Last": "test_last_gather_fact_across_hosts",
    "LinuxDistribution": "test_linux_distribution_gather_fact_across_hosts",
    "LinuxGui": "test_linux_gui_gather_fact_across_hosts",
    "LinuxName": "test_linux_name_gather_fact_across_hosts",
    "Locales": "test_locales_gather_fact_across_hosts",
    "LsbRelease": "test_lsb_release_gather_fact_across_hosts",
    "Mounts": "test_mounts_gather_fact_across_hosts",
    "Port": "test_port_rejects_a_bad_port_or_protocol",
    "Processes": "test_processes_rejects_a_non_int_pid",
    "PythonVersion": "test_python_version_gather_fact_across_hosts",
    "SshKeyPair": "test_ssh_keypair_rejects_unsafe_tilde_usernames",
    "TcpEndpoint": "test_tcp_endpoint_reports_a_host_with_neither_tool",
    "Timezone": "test_timezone_gather_fact_across_hosts",
    "Uptime": "test_uptime_gather_fact_across_hosts",
    "User": "test_user_gather_fact_across_hosts",
    "Users": "test_users_gather_fact_across_hosts",
    "Which": "test_which_gather_fact_forwards_the_command",
    # operations
    "etc_hosts": "test_etc_hosts_removal_can_empty_the_file",
    "fstab": "test_fstab_content_noop_when_transform_is_a_fixpoint",
    "group": "test_group_busybox_applies_then_idempotent",
    "hostname": "test_hostname_duplicate_requests_no_op_only_in_apply",
    "is_active": "test_simulated_host_evaluates_a_wait_once",
    "is_down": "test_is_down_predicate",
    "is_inactive": "test_is_inactive_predicate",
    "is_listening": "test_wait_defaults_to_tcp_and_a_one_second_interval",
    "is_reachable": "test_wait_with_host_polls_the_tcp_endpoint",
    "kill": "test_kill_is_stateless_and_sets_the_reason",
    "locale": "test_locale_repeat_request_is_noop_in_apply",
    "modprobe": "test_modprobe_duplicate_requests_no_op_only_in_apply",
    "mount": "test_mount_duplicate_requests_no_op_only_in_apply",
    "security_limit": "test_security_limit_repeat_request_is_noop_in_apply",
    "ssh_keypair": "test_ssh_keypair_converges_behind_an_untraversable_home",
    "timezone": "test_timezone_absorbs_unknown_keyword_arguments",
    "user": "test_user_busybox_applies_then_idempotent",
    "user_authorized_keys": "test_user_authorized_keys_converges_behind_an_untraversable_home",
    "wait": "test_wait_defaults_to_tcp_and_a_one_second_interval",
    "wait_service": "test_wait_service_inactive_times_out_on_a_running_unit",
    "wait_url": "test_wait_url_runs_end_to_end_across_hosts",
    # command descriptors
    "AuthorizedKeysInstallCommand": "test_authorized_keys_install_command_quotes_the_owner_spec",
    "AuthorizedKeysUploadCommand": "test_authorized_keys_upload_command_rendering",
    "ChPasswdCommand": "test_user_busybox_command_rendering",
    "EtcHostsInstallCommand": "test_etc_hosts_install_command_shell_rendering",
    "EtcHostsUploadCommand": "test_etc_hosts_upload_command_rendering",
    "FstabInstallCommand": "test_fstab_install_command_shell_rendering",
    "FstabUploadCommand": "test_fstab_upload_command_rendering",
    "GroupAddCommand": "test_group_add_command_shell_rendering",
    "GroupDelCommand": "test_group_del_command_shell_rendering",
    "GroupMemberAddCommand": "test_user_busybox_command_rendering",
    "GroupMemberDelCommand": "test_user_busybox_command_rendering",
    "GroupModCommand": "test_group_mod_command_shell_rendering",
    "KillCommand": "test_kill_command_shell_rendering",
    "LocaleGenCommand": "test_locale_gen_command_rendering",
    "LocaleInstallCommand": "test_locale_install_command_shell_rendering",
    "LocaleUploadCommand": "test_locale_upload_command_rendering",
    "ModprobeCommand": "test_modprobe_command_shell_rendering",
    "MountCommand": "test_mount_command_shell_rendering",
    "SecurityLimitInstallCommand": "test_security_limit_install_command_shell_rendering",
    "SecurityLimitUploadCommand": "test_security_limit_upload_command_rendering",
    "SetHostnameCommand": "test_set_hostname_command_shell_rendering",
    "SetTimezoneCommand": "test_set_timezone_command_shell_rendering",
    "SshKeyPairGenerateCommand": "test_ssh_keypair_generate_command_quotes_everything",
    "UserAddCommand": "test_user_busybox_applet_probe_skips_a_debian_host_with_busybox",
    "UserDelCommand": "test_user_del_command_shell_rendering",
    "UserModCommand": "test_user_mod_command_shell_rendering",
    "WaitForFactCommand": "test_simulated_host_rejects_a_wait_on_an_unmodelled_fact",
    # internal functions
    "_add_keys": "test_add_keys_transform_purity_and_fixpoint",
    "_ancestor_dirs": "test_ancestor_dirs_walks_to_the_anchor",
    "_answer_hidden": "test_answer_hidden_matches_a_whole_line",
    "_busybox_backend": "test_user_busybox_command_rendering",
    "_check_env_name": "test_env_rejects_unsafe_names_on_both_transports",
    "_check_host": "test_wait_with_host_polls_the_tcp_endpoint",
    "_check_pid": "test_processes_rejects_a_non_int_pid",
    "_check_port": "test_wait_without_host_still_polls_the_port",
    "_check_tilde_username": "test_home_rejects_unsafe_tilde_usernames",
    "_check_url": "test_wait_url_runs_end_to_end_across_hosts",
    "_fstab_content": "test_fstab_content_removal_directions",
    "_fstab_spool_path": "test_fstab_spool_path_is_dest_derived_and_deterministic",
    "_hidden_parent_clause": "test_hidden_parent_clause_chains_nearest_first",
    "_hosts_content": "test_hosts_content_removal_directions",
    "_hosts_spool_path": "test_hosts_spool_path_is_dest_derived_and_deterministic",
    "_keys_spool_path": "test_keys_spool_path_is_dest_derived_and_deterministic",
    "_locale_edit": "test_locale_edit_raises_on_zero_and_multiple_matches",
    "_locale_spool_path": "test_locale_spool_path_is_dest_derived_and_deterministic",
    "_module_label": "test_modprobe_duplicate_requests_no_op_only_in_apply",
    "_quote_ancestor": "test_security_limit_reads_the_fact_over_the_real_transport",
    "_replace_octal": "test_mounts_seam_returns_a_copy",
    "_rewrite_keys": "test_rewrite_keys_transform_is_baseline_whole_file_semantics",
    "_seam_hidden": "test_security_limit_reads_the_fact_over_the_real_transport",
    "_seam_target": "test_authorized_keys_seam_stays_single_tier_when_the_home_is_visible",
    "_security_limit_edit": "test_security_limit_edit_matches_the_baseline_memlock_fixture",
    "_security_limit_spool_path": "test_security_limit_spool_path_is_dest_derived_and_deterministic",
    "_try_int": "test_linux_name_reads_the_simulated_seam",
    "_unescape_octal": "test_mounts_seam_returns_a_copy",
}


# Pytest mappings for snap: facts, operations, command descriptors, and the
# internal functions listed on zcustom_docs/snap/internals.md.
_SNAP_PYTESTS = {
    # facts
    "SnapOptions": "tests.modules.snap.test_snap_options.test_snap_options_simulated_seam_copies_and_fans_out",
    "SnapPackage": "test_gather_fact_snap_package_over_canned_shells",
    "SnapPackages": "test_gather_fact_snap_packages_over_canned_shells",
    # operations
    "options": "tests.modules.snap.test_snap_options.test_options_end_to_end_system_set_then_noop",
    "package": "test_snap_package_end_to_end_install_then_noop",
    # command descriptors
    "SnapInstallCommand": "test_snap_package_end_to_end_install_then_noop",
    "SnapOptionsSetCommand": "tests.modules.snap.test_snap_options.test_options_end_to_end_system_set_then_noop",
    "SnapRefreshCommand": "test_snap_refresh_seam_switches_channel_without_aliasing",
    "SnapRemoveCommand": "tests.modules.snap.test_snap_options.test_options_set_seam_updates_and_removal_clears_configuration",
    # internal functions
    "_compact_json": "tests.modules.snap.test_snap_options.test_options_force_string_storage_for_json_literals",
    "_parse_option": "tests.modules.snap.test_snap_options.test_options_writes_canonical_array_value",
}


# Pytest mappings for step_ca: facts, operations, command descriptors, and the
# internal functions listed on zcustom_docs/step_ca/internals.md.
_STEP_CA_PYTESTS = {
    # facts
    "StepCaCertInfo": "test_parsers_reject_invalid_json_and_non_objects",
    "StepCaConfig": "test_config_unreadable_without_elevation_is_command_error",
    "StepCaInitialized": "test_simulated_mutators_converge",
    "StepCaVersion": "test_simulated_mutators_converge",
    "StepCliVersion": "test_version_simulated_seams",
    # operations
    "configure_service": "test_configure_service_installs_restarts_then_noops_and_can_disable",
    "ensure_directories": "test_ensure_directories_simulated_converges_and_fully_reconciled_noop",
    "ensure_provisioner": "test_ensure_provisioner_simulated_converges",
    "ensure_user": "test_ensure_user_creates_then_reconciles_shell_and_noops",
    "initialize_ca": "test_initialize_ca_never_overwrites_existing_config",
    "install_binaries": "test_install_binaries_simulated_converges",
    # command descriptors
    "StepCaInitCommand": "test_simulated_mutators_converge",
    "StepDirectoryCommand": "test_simulated_mutators_converge",
    "StepGroupAddCommand": "test_simulated_mutators_converge",
    "StepInstallBinariesCommand": "test_simulated_mutators_converge",
    "StepPasswordModeCommand": "test_ensure_directories_simulated_converges_and_fully_reconciled_noop",
    "StepProvisionerAddCommand": "test_ensure_provisioner_simulated_converges",
    "StepServiceCommand": "test_configure_service_installs_restarts_then_noops_and_can_disable",
    "StepUnitInstallCommand": "test_configure_service_installs_restarts_then_noops_and_can_disable",
    "StepUserAddCommand": "test_simulated_mutators_converge",
    "StepUserModifyCommand": "test_ensure_user_creates_then_reconciles_shell_and_noops",
    # internal functions
    "_certificate_name": "test_initialized_config_and_certificate_simulated_seams",
    "_protected_command": "test_config_unreadable_without_elevation_is_command_error",
    "_protected_exists_command": "test_end_to_end_dry_run_apply_and_repeat_noop",
    "_protected_result": "test_end_to_end_dry_run_apply_and_repeat_noop",
    "_protected_stats": "test_ensure_directories_simulated_converges_and_fully_reconciled_noop",
    "_protected_stats_command": "test_ensure_directories_simulated_converges_and_fully_reconciled_noop",
    "_protected_text": "test_parsers_reject_invalid_json_and_non_objects",
    "_systemd_argument": "test_unit_content_escapes_systemd_arguments_and_custom_paths",
    "_unit_content": "test_unit_content_escapes_systemd_arguments_and_custom_paths",
}


# Pytest mappings for sysctl: facts, operations, command descriptors, and the
# internal functions listed on zcustom_docs/sysctl/internals.md.
_SYSCTL_PYTESTS = {
    # facts
    "Sysctl": "test_sysctl_gather_fact_across_hosts",
    "SysctlFile": "test_sysctl_file_gather_fact_forwards_the_path",
    "SysctlFiles": "test_sysctl_files_gather_fact_across_hosts",
    # operations
    "conf": "test_conf_mutates_the_seams_and_the_reload_applies_at_runtime",
    "setting": "test_setting_mutates_the_seams_and_is_idempotent",
    # command descriptors
    "SysctlFileInstallCommand": "test_sysctl_file_install_claims_the_attributes_in_order",
    "SysctlFileRemoveCommand": "test_sysctl_remove_and_reload_command_rendering",
    "SysctlFileUploadCommand": "test_sysctl_file_upload_command_is_a_non_shell_transfer",
    "SysctlReloadCommand": "test_sysctl_remove_and_reload_command_rendering",
    "SysctlSetCommand": "test_sysctl_set_command_shell_rendering",
    # internal functions
    "_edit_conf": "test_edit_conf_is_a_fixpoint_and_escapes_the_key",
    "_normalize_value": "test_normalize_value_uses_fact_parsing_rules",
    "_parse_conf": "test_parse_conf_skips_comments_and_keeps_values_textual",
    "_parse_runtime_value": "test_conf_reloads_unchanged_file_when_runtime_values_differ",
    "_spool_path": "test_spool_path_is_dest_derived_and_lives_in_a_subdir",
    "_try_int": "test_normalize_value_uses_fact_parsing_rules",
}


# Pytest mappings for sysctl_d: facts, operations, command descriptors, and the
# internal functions listed on zcustom_docs/sysctl_d/internals.md.
_SYSCTL_D_PYTESTS = {
    # facts
    "SysctlDropInConfig": "test_unreadable_on_both_tiers_raises_instead_of_reading_empty",
    "SysctlDropInFiles": "test_fact_simulation_seams_are_filtered_and_copied",
    "SysctlEffective": "test_fact_simulation_seams_are_filtered_and_copied",
    # operations
    "file": "test_file_writes_deterministic_content_then_converges",
    "prune": "test_prune_simulated_removal_converges",
    "reload": "test_simulated_busybox_reload_applies_the_same_precedence",
    "setting": "test_simulated_unreadable_file_uses_elevated_read_and_preserves_content",
    # command descriptors
    "SysctlDFileInstallCommand": "test_file_writes_deterministic_content_then_converges",
    "SysctlDFileRemoveCommand": "test_prune_simulated_removal_converges",
    "SysctlDFileUploadCommand": "test_upload_is_hashable_non_shell_and_copies_bytes",
    "SysctlDReloadCommand": "test_busybox_reload_walks_the_documented_precedence_with_load_only",
    # internal functions
    "_edit_conf": "test_simulated_unreadable_file_uses_elevated_read_and_preserves_content",
    "_format_conf": "test_simulated_unreadable_file_uses_elevated_read_and_preserves_content",
    "_parse_conf": "test_simulated_unreadable_file_uses_elevated_read_and_preserves_content",
    "_path_hidden_from_login": "test_simulated_unreadable_file_uses_elevated_read_and_preserves_content",
    "_read_drop_in": "test_simulated_unreadable_file_uses_elevated_read_and_preserves_content",
    "_spool_path": "test_simulated_unreadable_file_uses_elevated_read_and_preserves_content",
    "_string_value": "test_fact_simulation_seams_are_filtered_and_copied",
    "_system_reload": "test_simulated_unreadable_file_uses_elevated_read_and_preserves_content",
    "_validate_key": "test_simulated_unreadable_file_uses_elevated_read_and_preserves_content",
    "_validate_value": "test_simulated_unreadable_file_uses_elevated_read_and_preserves_content",
    "_write": "test_simulated_unreadable_file_uses_elevated_read_and_preserves_content",
}


# Pytest mappings for systemd: facts, operations, command descriptors, and the
# internal functions listed on zcustom_docs/systemd/internals.md.
_SYSTEMD_PYTESTS = {
    # facts
    "SystemdDependencies": "test_dependencies_gather_fact_forwards_the_unit",
    "SystemdEnabled": "test_enabled_projects_membership_over_the_known_units",
    "SystemdFailedUnits": "test_manager_facts_reject_global_scope",
    "SystemdNeedDaemonReload": "test_systemd_need_daemon_reload_parses_an_unloadable_unit",
    "SystemdServiceEnabled": "test_global_unit_file_scope_rejects_manager_scope",
    "SystemdServiceState": "test_service_state_gather_fact_forwards_the_unit",
    "SystemdStatus": "test_status_gather_fact_fans_out_across_hosts",
    "SystemdSystemState": "test_system_state_seam_default_and_seeded",
    "SystemdTimers": "test_manager_facts_reject_global_scope",
    "SystemdUnitFiles": "test_global_unit_file_scope_rejects_manager_scope",
    "SystemdUnitProperties": "test_unit_properties_gather_fact_forwards_the_unit",
    "SystemdUnitStatus": "test_unit_status_seam_read_is_a_copy_and_gather_fact_forwards_scope",
    "SystemdVersion": "test_version_seam_default_and_seeded",
    # operations
    "daemon_reload": "test_daemon_reload_gated_with_a_unit_yields_for_a_shadowing_override",
    "dropin": "test_dropin_mutates_remote_files_and_is_idempotent",
    "mask": "test_mask_mutates_both_unit_file_stores",
    "preset": "test_preset_mutates_the_unit_file_stores_and_enable_set",
    "reset_failed": "test_reset_failed_mutates_the_services_seam",
    "service": "test_service_indirect_unit_converges_enabled",
    "sysusers": "test_systemd_file_remove_and_apply_commands_render_and_elevate",
    "timer": "test_timer_mutates_remote_files_and_is_idempotent",
    "tmpfiles": "test_dropin_branching_on_live_state_raises_determinism_error",
    "unit_name": "test_unit_name_keeps_a_known_suffix",
    # command descriptors
    "SystemctlCommand": "test_service_global_scope_manages_only_the_enable_state",
    "SystemdFileInstallCommand": "test_systemd_file_install_command_renders_the_elevated_sequence",
    "SystemdFileRemoveCommand": "test_systemd_file_remove_and_apply_commands_render_and_elevate",
    "SystemdFileUploadCommand": "test_timer_tuple_on_calendar_lines_and_persistent_false",
    "SystemdSysusersCommand": "test_systemd_file_remove_and_apply_commands_render_and_elevate",
    "SystemdTmpfilesCommand": "test_systemd_file_remove_and_apply_commands_render_and_elevate",
    # internal functions
    "_load_root_scan": "test_systemd_need_daemon_reload_scan_walks_the_load_roots",
    "_render_timer": "test_timer_global_scope_rejects_manager_scope",
    "_single_line": "test_timer_tuple_on_calendar_lines_and_persistent_false",
    "_spool_path": "test_spool_path_is_dest_derived_and_lives_in_a_subdir",
    "_systemctl_cmd": "test_manager_facts_reject_global_scope",
    "_timer_unit_name": "test_timer_unit_name_normalizes_and_validates",
    "_validate_global_scope": "test_manager_facts_reject_global_scope",
}


# Pytest mappings for systemd_journald: facts, operations, command descriptors, and the
# internal functions listed on zcustom_docs/systemd_journald/internals.md.
_SYSTEMD_JOURNALD_PYTESTS = {
    # facts
    "JournaldConfig": "test_config_simulated_seam_merges_dropins_and_copies",
    "JournaldDiskUsage": "test_gather_fact_forwards_all_public_facts",
    "JournaldStorageMode": "test_persistent_enabled_repairs_directory_config_restarts_and_flushes",
    "JournaldVerifyStatus": "test_verify_status_simulated_seam",
    # operations
    "config": "test_config_end_to_end_lockstep_dry_and_second_pass_noop",
    "flush": "test_operations_absorb_unknown_kwargs",
    "persistent": "test_persistent_enabled_repairs_directory_config_restarts_and_flushes",
    "rotate": "test_operations_absorb_unknown_kwargs",
    "vacuum": "test_vacuum_size_threshold_skips_or_runs",
    # command descriptors
    "JournaldConfigInstallCommand": "test_install_and_maintenance_shell_rendering",
    "JournaldConfigRemoveCommand": "test_install_and_maintenance_shell_rendering",
    "JournaldConfigUploadCommand": "test_install_and_maintenance_shell_rendering",
    "JournaldDirectoryCommand": "test_directory_repair_renders_as_one_elevated_shell",
    "JournaldMaintenanceCommand": "test_install_and_maintenance_shell_rendering",
    "JournaldRestartCommand": "test_install_and_maintenance_shell_rendering",
    # internal functions
    "_dropin_path": "test_dropin_name_rejects_traversal_and_non_conf_names",
    "_merge_config": "test_config_simulated_seam_merges_dropins_and_copies",
    "_parse_config": "test_parse_config_honors_sections_comments_and_last_value",
    "_parse_size": "test_parse_size",
    "_render_config": "test_render_config_is_sorted_hashable_and_collapses_duplicates",
    "_setting_value": "test_parse_config_honors_sections_comments_and_last_value",
    "_simulated_config": "test_config_simulated_seam_merges_dropins_and_copies",
    "_spool_path": "test_config_writes_spool_restarts_and_converges",
}


# Pytest mappings for systemd_networkd: facts, operations, command descriptors, and the
# internal functions listed on zcustom_docs/systemd_networkd/internals.md.
_SYSTEMD_NETWORKD_PYTESTS = {
    # facts
    "NetworkdConfig": "test_gather_fact_fans_out_across_hosts",
    "NetworkdLinks": "test_gather_fact_fans_out_across_hosts",
    "NetworkdUnitFile": "test_unit_file_seam_round_trips_an_install",
    "NetworkdUnits": "test_gather_fact_fans_out_across_hosts",
    # operations
    "link_state": "test_operations_absorb_unknown_kwargs",
    "network_unit": "test_operations_absorb_unknown_kwargs",
    "reconfigure_links": "test_operations_absorb_unknown_kwargs",
    "reload": "test_operations_absorb_unknown_kwargs",
    # command descriptors
    "NetworkctlCommand": "test_public_exports_match_namespace",
    "NetworkdFileInstallCommand": "test_unit_file_seam_round_trips_an_install",
    "NetworkdFileRemoveCommand": "test_public_exports_match_namespace",
    "NetworkdFileUploadCommand": "test_upload_command_transfer_creates_the_spool_parent",
    # internal functions
    "_byte_array": "test_deploy_plans_then_applies_then_noops",
    "_format_addresses": "test_deploy_plans_then_applies_then_noops",
    "_format_hardware_address": "test_deploy_plans_then_applies_then_noops",
    "_format_ip": "test_deploy_plans_then_applies_then_noops",
    "_json_object": "test_deploy_plans_then_applies_then_noops",
    "_link_is_up": "test_links_command_appends_sysfs_flags",
    "_normalize_mode": "test_gather_fact_fans_out_across_hosts",
    "_opt_int": "test_deploy_plans_then_applies_then_noops",
    "_opt_str": "test_deploy_plans_then_applies_then_noops",
    "_parse_networkd_conf": "test_unit_walks_parse_as_posix_shell",
    "_sort_units": "test_units_parse_orders_by_kind_group_then_path",
    "_spool_path": "test_spool_path_is_derived_from_the_managed_path",
    "_sysfs_flags": "test_links_command_appends_sysfs_flags",
    "_unit_kind": "test_units_parse_orders_by_kind_group_then_path",
    "_unit_path": "test_meta_parameters_are_not_forwarded_to_operation",
    "_unit_rows": "test_unit_walks_parse_as_posix_shell",
}


# Pytest mappings for tailscale: facts, operations, command descriptors, and the
# internal functions listed on zcustom_docs/tailscale/internals.md.
_TAILSCALE_PYTESTS = {
    # facts
    "TailscaleIPs": "test_seam_reads_are_copies",
    "TailscalePeerCount": "test_fact_gather_preserves_host_order",
    "TailscalePrefs": "test_elevated_read_maps_missing_command_to_not_found",
    "TailscaleStatus": "test_elevated_read_maps_wrapper_exit_one_absence_to_not_found",
    # operations
    "configure_ip_forwarding": "test_forwarding_apply_converges_and_logs_sudo",
    "configure_node": "test_explicit_default_routes_without_exit_node_converge",
    "ensure_authenticated": "test_authenticate_elevated_read_and_apply_use_root_store",
    "ensure_connection_state": "test_connection_state_apply_converges",
    # command descriptors
    "TailscaleAuthUploadCommand": "test_auth_upload_creates_private_spool",
    "TailscaleAuthenticateCommand": "test_authenticate_quotes_options_and_cleans_spool_on_every_exit",
    "TailscaleConnectionCommand": "test_descriptors_are_frozen_and_hashable",
    "TailscaleSetCommand": "test_explicit_default_routes_without_exit_node_converge",
    # internal functions
    "_auth_spool": "test_auth_spool_path_is_key_specific_and_secret_free",
    "_flag": "test_seam_reads_are_copies",
    "_json_object": "test_seam_reads_are_copies",
    "_missing_command": "test_seam_reads_are_copies",
    "_strings": "test_seam_reads_are_copies",
}


# Pytest mappings for ufw: facts, operations, command descriptors, and the
# internal functions listed on zcustom_docs/ufw/internals.md.
_UFW_PYTESTS = {
    # facts
    "UfwApplications": "test_gather_fact_applications_over_canned_shells",
    "UfwRules": "test_denied_seam_rules_read_reloads_elevated_offline",
    "UfwStatus": "test_gather_fact_status_fans_out",
    # operations
    "default_policy": "test_ufw_baseline_end_to_end",
    "logging": "test_operations_absorb_unknown_kwargs",
    "reset": "test_reset_end_to_end_stays_stateless",
    "rule": "test_rule_seam_add_then_readd_is_noop",
    "state": "test_two_host_lockstep_enable",
    # command descriptors
    "UfwDefaultPolicyCommand": "test_state_seam_enable_keeps_seeded_policy",
    "UfwLoggingCommand": "test_logging_seam_on_semantics",
    "UfwResetCommand": "test_reset_seam_clears_rules_and_status",
    "UfwRuleCommand": "test_dry_run_plans_without_sending",
    "UfwStateCommand": "test_state_command_renders_and_elevates",
    # internal functions
    "_command_rule_key": "test_rule_command_preserves_legacy_positional_signature",
    "_copy_rule": "test_rule_to_tuple_line_roundtrips",
    "_drop_probe_tool_noise": "test_rule_to_tuple_line_roundtrips",
    "_is_v6": "test_rule_to_tuple_line_roundtrips",
    "_looks_like_address": "test_rule_to_tuple_line_roundtrips",
    "_normalize_addr": "test_rule_to_tuple_line_roundtrips",
    "_normalize_port": "test_rule_to_tuple_line_roundtrips",
    "_parse_location": "test_rule_to_tuple_line_roundtrips",
    "_parse_rule_line": "test_rule_to_tuple_line_roundtrips",
    "_parse_tuple_line": "test_rule_to_tuple_line_roundtrips",
    "_root_read": "test_rule_to_tuple_line_roundtrips",
    "_root_read_shell": "test_rule_to_tuple_line_roundtrips",
    "_rule_key": "test_rule_to_tuple_line_roundtrips",
    "_rule_to_tuple_line": "test_rule_to_tuple_line_roundtrips",
    "_seam_denied": "test_rule_to_tuple_line_roundtrips",
}


# Pytest mappings for uv: facts, operations, command descriptors, and the
# internal functions listed on zcustom_docs/uv/internals.md.
_UV_PYTESTS = {
    # facts
    "AvailablePythons": "test_gather_fact_uv_available_pythons_fans_out",
    "Info": "test_gather_fact_uv_info_fans_out",
    "Packages": "test_gather_fact_uv_packages_fans_out",
    "Pythons": "test_gather_fact_uv_pythons_fans_out",
    "Tools": "test_gather_fact_uv_tools_fans_out",
    # operations
    "packages": "test_uv_packages_end_to_end_install_then_noop",
    "pythons": "test_uv_pythons_latest_end_to_end_converges",
    "tools": "test_uv_tools_end_to_end_install_then_remove_cycle",
    "tools_update_shell": "test_uv_tools_update_shell_end_to_end_converges",
    "tools_upgrade_all": "test_uv_module_exports",
    "venv": "test_uv_venv_end_to_end_create_then_noop",
    # command descriptors
    "UvPipInstallCommand": "test_uv_dry_run_plans_without_sending",
    "UvPipRemoveCommand": "test_uv_pip_remove_seam_glob_pin_drops_a_matching_version",
    "UvPipRequirementsCommand": "test_uv_pip_requirements_seam_applies_the_file",
    "UvPipUpgradeCommand": "test_uv_pip_upgrade_seam_leaves_versions",
    "UvPythonInstallCommand": "test_uv_pythons_latest_end_to_end_converges",
    "UvPythonRemoveCommand": "test_uv_python_remove_seam_drops_matching_versions",
    "UvToolInstallCommand": "test_uv_tool_seam_glob_pin_resolves_a_matching_version",
    "UvToolRemoveCommand": "test_uv_tool_install_and_remove_seam",
    "UvToolUpdateShellCommand": "test_uv_tool_update_shell_seam_extends_path",
    "UvToolUpgradeAllCommand": "test_uv_tool_upgrade_seams_leave_state",
    "UvToolUpgradeCommand": "test_uv_tool_upgrade_seams_leave_state",
    "UvVenvCreateCommand": "test_uv_venv_seam_adds_and_removes_path",
    "UvVenvRemoveCommand": "test_uv_venv_seam_adds_and_removes_path",
    # internal functions
    "_as_tuple": "test_uv_dry_run_plans_without_sending",
    "_is_version_glob": "test_uv_version_glob_pin_helpers",
    "_latest_available_python": "test_uv_pythons_latest_end_to_end_converges",
    "_pin_satisfied_by": "test_uv_version_glob_pin_helpers",
    "_shell_is_configurable": "test_uv_shell_is_configurable_matches_the_basename",
    "_split_pin": "test_uv_packages_glob_pin_end_to_end_converges",
    "_version_requested_matches": "test_uv_pythons_latest_end_to_end_converges",
}


# Pytest mappings for wireguard: facts, operations, command descriptors, and the
# internal functions listed on zcustom_docs/wireguard/internals.md.
_WIREGUARD_PYTESTS = {
    # facts
    "WireguardConfig": "test_elevated_fact_commands_execute_with_quoted_paths",
    "WireguardInterfaces": "test_elevated_fact_commands_execute_with_quoted_paths",
    "WireguardPeerConfig": "test_render_config_is_a_deterministic_secret_free_template",
    "WireguardPeers": "test_elevated_fact_commands_execute_with_quoted_paths",
    "WireguardPublicKey": "test_elevated_fact_commands_execute_with_quoted_paths",
    "WireguardServiceState": "test_manage_service_promotes_runtime_enablement_to_persistent",
    # operations
    "configure_interface": "test_configure_interface_installs_then_converges_and_removes_only_config",
    "ensure_keypair": "test_ensure_keypair_preserves_seeded_file_and_reconciles_metadata",
    "install_wireguard": "test_install_wireguard_is_idempotent_and_mutates_simulation",
    "manage_service": "test_manage_service_promotes_runtime_enablement_to_persistent",
    "sync_peers": "test_sync_peers_hostname_endpoints_converge_with_applied_checksum",
    # command descriptors
    "WireguardConfigInstallCommand": "test_install_shell_failure_preserves_config_and_cleans_temporary",
    "WireguardConfigRemoveCommand": "test_descriptors_are_hashable_and_render_privileged_commands",
    "WireguardConfigUploadCommand": "test_upload_checks_spool_ownership_and_mode_before_transferring",
    "WireguardForwardingCommand": "test_descriptors_are_hashable_and_render_privileged_commands",
    "WireguardInstallCommand": "test_descriptors_are_hashable_and_render_privileged_commands",
    "WireguardKeypairCommand": "test_keypair_shell_never_replaces_an_existing_key",
    "WireguardMetadataCommand": "test_descriptors_are_hashable_and_render_privileged_commands",
    "WireguardServiceCommand": "test_descriptors_are_hashable_and_render_privileged_commands",
    "WireguardSyncPeersCommand": "test_sync_peers_spools_the_strip_output_beside_the_config",
    # internal functions
    "_config_path": "test_sync_peers_only_runs_for_active_config_and_drift",
    "_has_numeric_endpoint": "test_sync_peers_hostname_endpoints_converge_with_applied_checksum",
    "_key_path": "test_ensure_keypair_preserves_seeded_file_and_reconciles_metadata",
    "_metadata_matches": "test_run_prepare_apply_dry_and_second_pass_convergence",
    "_parse_config_peers": "test_config_parser_ignores_interface_and_rejects_preshared_key",
    "_peer_state": "test_sync_peers_only_runs_for_active_config_and_drift",
    "_render_config": "test_render_config_is_a_deterministic_secret_free_template",
    "_spool_path": "test_transfer_spools_content_offline",
    "_unit": "test_manage_service_promotes_runtime_enablement_to_persistent",
    "_validate_interface": "test_run_prepare_apply_dry_and_second_pass_convergence",
}


# Pytest mappings for zfs: facts, operations, command descriptors, and the
# internal functions listed on zcustom_docs/zfs/internals.md.
_ZFS_PYTESTS = {
    # facts
    "ZfsDatasets": "test_denied_property_reads_retry_elevated",
    "ZfsFilesystems": "test_gather_fact_fans_out_over_inventory_order",
    "ZfsPools": "test_unobservable_denial_without_escalation_answers_login_output",
    "ZfsSnapshots": "test_gather_fact_fans_out_over_inventory_order",
    "ZfsVolumes": "test_gather_fact_fans_out_over_inventory_order",
    # operations
    "dataset": "test_two_pass_clone_example_converges",
    "filesystem": "test_two_pass_runs_converge_for_every_operation",
    "snapshot": "test_snapshot_recursive_creation_and_nonrecursive_deletion",
    "volume": "test_two_pass_runs_converge_for_every_operation",
    # command descriptors
    "ZfsDatasetCommand": "test_clone_descriptor_rejects_volume_creation_options",
    "ZfsSnapshotCommand": "test_operation_and_descriptor_export_surface",
    # internal functions
    "_dataset_commands": "test_gather_fact_fans_out_over_inventory_order",
    "_dataset_type_mapping": "test_gather_fact_fans_out_over_inventory_order",
    "_handle_create_only_mismatch": "test_gather_fact_fans_out_over_inventory_order",
    "_merge_properties": "test_properties_reject_one_shot_iterators",
    "_normalize_property_value": "test_gather_fact_fans_out_over_inventory_order",
    "_normalize_size_value": "test_gather_fact_fans_out_over_inventory_order",
    "_process_zfs_props_table": "test_gather_fact_fans_out_over_inventory_order",
    "_property_values_equal": "test_gather_fact_fans_out_over_inventory_order",
    "_read_zfs_props": "test_gather_fact_fans_out_over_inventory_order",
    "_validate_clone_options": "test_gather_fact_fans_out_over_inventory_order",
    "_validate_create_only_mismatch": "test_gather_fact_fans_out_over_inventory_order",
}


# Pytest mappings for the docker connector on zcustom_docs/connectors/docker.md
# (its tests live in tests/core/test_docker_host.py).
_DOCKER_CONNECTOR_PYTESTS = {
    "DockerHost": "test_run_put_and_get_through_the_docker_transport",
    "validate_docker_connection": "test_docker_connection_rejects_unknown_keys",
}


def _module_config(
    module_path: str, tests_module: str, pytests: dict[str, str]
) -> dict[str, Any]:
    nested_td_re = re.compile(rf"(?m)^\s*:::\s+{re.escape(module_path)}\.(\w+)\s*$")
    return {
        "tests_module": tests_module,
        "pytests": pytests,
        "nested_td_re": nested_td_re,
    }


_MODULE_CONFIGS: dict[str, dict[str, Any]] = {
    "reemote.connectors.docker": _module_config(
        "reemote.connectors.docker",
        "tests.core.test_docker_host",
        _DOCKER_CONNECTOR_PYTESTS,
    ),
    "reemote.modules.apk.apk": _module_config(
        "reemote.modules.apk.apk",
        "tests.modules.apk.test_apk",
        _APK_PYTESTS,
    ),
    "reemote.modules.apt.apt": _module_config(
        "reemote.modules.apt.apt",
        "tests.modules.apt.test_apt",
        _APT_PYTESTS,
    ),
    "reemote.modules.buildx.buildx": _module_config(
        "reemote.modules.buildx.buildx",
        "tests.modules.buildx.test_buildx",
        _BUILDX_PYTESTS,
    ),
    "reemote.modules.caddy.caddy": _module_config(
        "reemote.modules.caddy.caddy",
        "tests.modules.caddy.test_caddy",
        _CADDY_PYTESTS,
    ),
    "reemote.modules.cargo.cargo": _module_config(
        "reemote.modules.cargo.cargo",
        "tests.modules.cargo.test_cargo",
        _CARGO_PYTESTS,
    ),
    "reemote.modules.core.core": _module_config(
        "reemote.modules.core.core",
        "tests.modules.core.test_core",
        _CORE_PYTESTS,
    ),
    "reemote.modules.crontab.crontab": _module_config(
        "reemote.modules.crontab.crontab",
        "tests.modules.crontab.test_crontab",
        _CRONTAB_PYTESTS,
    ),
    "reemote.modules.crowdsec.crowdsec": _module_config(
        "reemote.modules.crowdsec.crowdsec",
        "tests.modules.crowdsec.test_crowdsec",
        _CROWDSEC_PYTESTS,
    ),
    "reemote.modules.dnf.dnf": _module_config(
        "reemote.modules.dnf.dnf",
        "tests.modules.dnf.test_dnf",
        _DNF_PYTESTS,
    ),
    "reemote.modules.docker_compose_v2.docker_compose_v2": _module_config(
        "reemote.modules.docker_compose_v2.docker_compose_v2",
        "tests.modules.docker_compose_v2.test_docker_compose_v2",
        _DOCKER_COMPOSE_V2_PYTESTS,
    ),
    "reemote.modules.fail2ban.fail2ban": _module_config(
        "reemote.modules.fail2ban.fail2ban",
        "tests.modules.fail2ban.test_fail2ban",
        _FAIL2BAN_PYTESTS,
    ),
    "reemote.modules.files.files": _module_config(
        "reemote.modules.files.files",
        "tests.modules.files.test_files",
        _FILES_PYTESTS,
    ),
    "reemote.modules.firewalld.firewalld": _module_config(
        "reemote.modules.firewalld.firewalld",
        "tests.modules.firewalld.test_firewalld",
        _FIREWALLD_PYTESTS,
    ),
    "reemote.modules.flatpak.flatpak": _module_config(
        "reemote.modules.flatpak.flatpak",
        "tests.modules.flatpak.test_flatpak",
        _FLATPAK_PYTESTS,
    ),
    "reemote.modules.fluent_bit.fluent_bit": _module_config(
        "reemote.modules.fluent_bit.fluent_bit",
        "test_fluent_bit",
        _FLUENT_BIT_PYTESTS,
    ),
    "reemote.modules.gem.gem": _module_config(
        "reemote.modules.gem.gem",
        "tests.modules.gem.test_gem",
        _GEM_PYTESTS,
    ),
    "reemote.modules.git.git": _module_config(
        "reemote.modules.git.git",
        "tests.modules.git.test_git",
        _GIT_PYTESTS,
    ),
    "reemote.modules.go.go": _module_config(
        "reemote.modules.go.go",
        "tests.modules.go.test_go",
        _GO_PYTESTS,
    ),
    "reemote.modules.gpg.gpg": _module_config(
        "reemote.modules.gpg.gpg",
        "tests.modules.gpg.test_gpg",
        _GPG_PYTESTS,
    ),
    "reemote.modules.hardware.hardware": _module_config(
        "reemote.modules.hardware.hardware",
        "tests.modules.hardware.test_hardware",
        _HARDWARE_PYTESTS,
    ),
    "reemote.modules.incus.incus": _module_config(
        "reemote.modules.incus.incus",
        "tests.modules.incus.test_incus",
        _INCUS_PYTESTS,
    ),
    "reemote.modules.iptables.iptables": _module_config(
        "reemote.modules.iptables.iptables",
        "tests.modules.iptables.test_iptables",
        _IPTABLES_PYTESTS,
    ),
    "reemote.modules.logrotate.logrotate": _module_config(
        "reemote.modules.logrotate.logrotate",
        "tests.modules.logrotate.test_logrotate",
        _LOGROTATE_PYTESTS,
    ),
    "reemote.modules.lxc.lxc": _module_config(
        "reemote.modules.lxc.lxc",
        "tests.modules.lxc.test_lxc",
        _LXC_PYTESTS,
    ),
    "reemote.modules.lxd.lxd": _module_config(
        "reemote.modules.lxd.lxd",
        "tests.modules.lxd.test_lxd",
        _LXD_PYTESTS,
    ),
    "reemote.modules.mysql.mysql": _module_config(
        "reemote.modules.mysql.mysql",
        "tests.modules.mysql.test_mysql",
        _MYSQL_PYTESTS,
    ),
    "reemote.modules.netplan.netplan": _module_config(
        "reemote.modules.netplan.netplan",
        "tests.modules.netplan.test_netplan",
        _NETPLAN_PYTESTS,
    ),
    "reemote.modules.nftables.nftables": _module_config(
        "reemote.modules.nftables.nftables",
        "test_nftables",
        _NFTABLES_PYTESTS,
    ),
    "reemote.modules.npm.npm": _module_config(
        "reemote.modules.npm.npm",
        "tests.modules.npm.test_npm",
        _NPM_PYTESTS,
    ),
    "reemote.modules.openrc.openrc": _module_config(
        "reemote.modules.openrc.openrc",
        "tests.modules.openrc.test_openrc",
        _OPENRC_PYTESTS,
    ),
    "reemote.modules.pam_u2f.pam_u2f": _module_config(
        "reemote.modules.pam_u2f.pam_u2f",
        "tests.modules.pam_u2f.test_pam_u2f",
        _PAM_U2F_PYTESTS,
    ),
    "reemote.modules.pip.pip": _module_config(
        "reemote.modules.pip.pip",
        "tests.modules.pip.test_pip",
        _PIP_PYTESTS,
    ),
    "reemote.modules.pnpm.pnpm": _module_config(
        "reemote.modules.pnpm.pnpm",
        "tests.modules.pnpm.test_pnpm",
        _PNPM_PYTESTS,
    ),
    "reemote.modules.podman.podman": _module_config(
        "reemote.modules.podman.podman",
        "tests.modules.podman.test_podman",
        _PODMAN_PYTESTS,
    ),
    "reemote.modules.postgresql.postgresql": _module_config(
        "reemote.modules.postgresql.postgresql",
        "tests.modules.postgresql.test_postgresql",
        _POSTGRESQL_PYTESTS,
    ),
    "reemote.modules.qm.qm": _module_config(
        "reemote.modules.qm.qm",
        "tests.modules.qm.test_qm",
        _QM_PYTESTS,
    ),
    "reemote.modules.quadlet.quadlet": _module_config(
        "reemote.modules.quadlet.quadlet",
        "tests.modules.quadlet.test_quadlet",
        _QUADLET_PYTESTS,
    ),
    "reemote.modules.ruff.ruff": _module_config(
        "reemote.modules.ruff.ruff",
        "tests.modules.ruff.test_ruff",
        _RUFF_PYTESTS,
    ),
    "reemote.modules.rustup.rustup": _module_config(
        "reemote.modules.rustup.rustup",
        "tests.modules.rustup.test_rustup",
        _RUSTUP_PYTESTS,
    ),
    "reemote.modules.selinux.selinux": _module_config(
        "reemote.modules.selinux.selinux",
        "tests.modules.selinux.test_selinux",
        _SELINUX_PYTESTS,
    ),
    "reemote.modules.server.server": _module_config(
        "reemote.modules.server.server",
        "tests.modules.server.test_server",
        _SERVER_PYTESTS,
    ),
    "reemote.modules.snap.snap": _module_config(
        "reemote.modules.snap.snap",
        "tests.modules.snap.test_snap",
        _SNAP_PYTESTS,
    ),
    "reemote.modules.step_ca.step_ca": _module_config(
        "reemote.modules.step_ca.step_ca",
        "tests.modules.step_ca.test_step_ca",
        _STEP_CA_PYTESTS,
    ),
    "reemote.modules.sysctl.sysctl": _module_config(
        "reemote.modules.sysctl.sysctl",
        "tests.modules.sysctl.test_sysctl",
        _SYSCTL_PYTESTS,
    ),
    "reemote.modules.sysctl_d.sysctl_d": _module_config(
        "reemote.modules.sysctl_d.sysctl_d",
        "tests.modules.sysctl_d.test_sysctl_d",
        _SYSCTL_D_PYTESTS,
    ),
    "reemote.modules.systemd.systemd": _module_config(
        "reemote.modules.systemd.systemd",
        "tests.modules.systemd.test_systemd",
        _SYSTEMD_PYTESTS,
    ),
    "reemote.modules.systemd_journald.systemd_journald": _module_config(
        "reemote.modules.systemd_journald.systemd_journald",
        "tests.modules.systemd_journald.test_systemd_journald",
        _SYSTEMD_JOURNALD_PYTESTS,
    ),
    "reemote.modules.systemd_networkd.systemd_networkd": _module_config(
        "reemote.modules.systemd_networkd.systemd_networkd",
        "tests.modules.systemd_networkd.test_systemd_networkd",
        _SYSTEMD_NETWORKD_PYTESTS,
    ),
    "reemote.modules.tailscale.tailscale": _module_config(
        "reemote.modules.tailscale.tailscale",
        "tests.modules.tailscale.test_tailscale",
        _TAILSCALE_PYTESTS,
    ),
    "reemote.modules.ufw.ufw": _module_config(
        "reemote.modules.ufw.ufw",
        "tests.modules.ufw.test_ufw",
        _UFW_PYTESTS,
    ),
    "reemote.modules.uv.uv": _module_config(
        "reemote.modules.uv.uv",
        "tests.modules.uv.test_uv",
        _UV_PYTESTS,
    ),
    "reemote.modules.wireguard.wireguard": _module_config(
        "reemote.modules.wireguard.wireguard",
        "tests.modules.wireguard.test_wireguard",
        _WIREGUARD_PYTESTS,
    ),
    "reemote.modules.zfs.zfs": _module_config(
        "reemote.modules.zfs.zfs",
        "tests.modules.zfs.test_zfs",
        _ZFS_PYTESTS,
    ),
}


def _source_autodoc(target: str) -> str:
    lines = [f"::: {target}", "    options:"]
    for key, value in _SOURCE_OPTIONS:
        lines.append(f"      {key}: {value}")
    lines.append('      filters: ["!^"]')
    return "\n".join(lines)


def _pytest_autodoc(tests_module: str, test_ref: str) -> str:
    target = test_ref if test_ref.startswith("tests.") else f"{tests_module}.{test_ref}"
    lines = [f"::: {target}", "    options:"]
    for key, value in _PYTEST_OPTIONS:
        lines.append(f"      {key}: {value}")
    lines.append('      filters: ["!^"]')
    return "\n".join(lines)


def _is_impl_note(s: Any) -> bool:
    return (
        s.kind is DocstringSectionKind.admonition
        and s.title == "Implementation details"
    )


# Merge-only cache keyed by (module_path, typed_dict_name) so notes survive across
# per-instance Griffe module loads without colliding across modules.
_TYPEDDICT_NOTES: dict[tuple[str, str], str] = {}


class DevImplementationSections(Extension):
    """Group implementation notes and symbol source under Implementation: on dev."""

    def on_module(self, *, mod: Any, **kwargs: Any) -> None:
        self._walk(mod)

    def _clean_embedded_typeddicts(
        self, mod: Any, module_path: str, cfg: dict[str, Any]
    ) -> dict[str, str]:
        """Strip notes/source from response TypedDicts embedded by mapped symbols.

        Only TypedDicts referenced by a nested autodoc block in a mapped symbol's
        docstring are touched, so a TypedDict on ``internals.md`` (such as apt's
        ``_AptProvide``) keeps its normal rendering and source block. Returns the
        merged ``{typed_dict_name: notes_markdown}`` map for this module.
        """
        nested_re = cfg["nested_td_re"]
        pytests = cfg["pytests"]
        referenced: set[str] = set()
        for member in getattr(mod, "members", {}).values():
            if (
                getattr(member, "is_alias", False)
                or member.name not in pytests
                or member.docstring is None
            ):
                continue
            for s in member.docstring.parsed:
                if s.kind is DocstringSectionKind.text:
                    referenced.update(nested_re.findall(s.value))

        notes_map: dict[str, str] = getattr(mod, "_dev_td_notes", None) or {}
        mod._dev_td_notes = notes_map
        for member in getattr(mod, "members", {}).values():
            if (
                getattr(member, "is_alias", False)
                or member.kind is not Kind.CLASS
                or member.name not in referenced
            ):
                continue
            if not any("TypedDict" in str(b) for b in getattr(member, "bases", [])):
                continue
            docstring = getattr(member, "docstring", None)
            if docstring is not None:
                notes = [s.value.contents for s in docstring.parsed if _is_impl_note(s)]
                if notes:
                    joined = "\n\n".join(notes)
                    notes_map[member.name] = joined
                    _TYPEDDICT_NOTES[(module_path, member.name)] = joined
                docstring.parsed = [s for s in docstring.parsed if not _is_impl_note(s)]
            # Suppress the TypedDict's bottom source block inside embeds.
            member.extra["dev_impl_section"] = True

        merged = {
            key: value
            for (mp, key), value in _TYPEDDICT_NOTES.items()
            if mp == module_path
        }
        merged.update(notes_map)
        return merged

    def _walk(self, obj: Any, td_notes: dict[str, str] | None = None) -> None:
        if getattr(obj, "is_alias", False):
            return
        inherited_notes = td_notes or {}
        if obj.kind is Kind.MODULE:
            module_path = getattr(obj, "path", "")
            cfg = _MODULE_CONFIGS.get(module_path)
            if cfg is not None:
                inherited_notes = self._clean_embedded_typeddicts(obj, module_path, cfg)
            self._process(obj, inherited_notes)
            for member in getattr(obj, "members", {}).values():
                self._walk_child(member, inherited_notes)
            return
        self._process(obj, inherited_notes)
        for member in getattr(obj, "members", {}).values():
            self._walk_child(member, inherited_notes)

    def _walk_child(self, member: Any, inherited_notes: dict[str, str]) -> None:
        if getattr(member, "is_alias", False):
            return
        if member.kind is Kind.MODULE:
            self._walk(member)
            return
        self._walk(member, inherited_notes)

    def _process(self, obj: Any, td_notes: dict[str, str]) -> None:
        if obj.extra.get("dev_impl_section"):
            return
        path = getattr(obj, "path", "")
        parts = path.split(".")
        if len(parts) >= 3 and parts[0] == "reemote" and parts[1] in _CORE_SHORT_NAMES:
            self._process_core(obj)
            return
        module_path = path.rpartition(".")[0]
        cfg = _MODULE_CONFIGS.get(module_path)
        if cfg is not None and obj.name in cfg["pytests"]:
            self._process_module_symbol(obj, module_path, cfg, td_notes)

    def _process_core(self, obj: Any) -> None:
        docstring = getattr(obj, "docstring", None)
        if docstring is None:
            return
        parsed = docstring.parsed
        note_idx = next(
            (i for i, s in enumerate(parsed) if _is_impl_note(s)),
            None,
        )
        if note_idx is None:
            return

        body_md = parsed[note_idx].value.contents
        if obj.kind in (Kind.FUNCTION, Kind.CLASS):
            body_md += "\n\n" + _source_autodoc(obj.path)
        impl_section = DocstringSectionExamples(
            value=[(DocstringSectionKind.text, body_md)],
            title="Implementation:",
        )

        rebuilt = []
        inserted = False
        for i, s in enumerate(parsed):
            if i == note_idx:
                # If there is no Examples: section, insert in the note's place.
                has_examples = any(
                    p.kind is DocstringSectionKind.examples
                    and p.title != "Implementation:"
                    for p in parsed
                )
                if not has_examples and not inserted:
                    rebuilt.append(impl_section)
                    inserted = True
                continue
            rebuilt.append(s)
            if (
                s.kind is DocstringSectionKind.examples
                and s.title != "Implementation:"
                and not inserted
            ):
                rebuilt.append(impl_section)
                inserted = True

        obj.docstring.parsed = rebuilt
        obj.extra["dev_impl_section"] = True

    def _process_module_symbol(
        self,
        obj: Any,
        module_path: str,
        cfg: dict[str, Any],
        td_notes: dict[str, str],
    ) -> None:
        docstring = getattr(obj, "docstring", None)
        if docstring is None:
            return
        parsed = docstring.parsed
        notes_md = next(
            (s.value.contents for s in parsed if _is_impl_note(s)),
            None,
        )
        pytest_md = _pytest_autodoc(cfg["tests_module"], cfg["pytests"][obj.name])

        impl_parts = [notes_md] if notes_md else []
        seen_tds: set[str] = set()
        for s in parsed:
            if s.kind is not DocstringSectionKind.text:
                continue
            for td_name in cfg["nested_td_re"].findall(s.value):
                if td_name in seen_tds:
                    continue
                seen_tds.add(td_name)
                td_note = td_notes.get(td_name) or _TYPEDDICT_NOTES.get(
                    (module_path, td_name)
                )
                if td_note:
                    impl_parts.append(td_note)
        if obj.kind in (Kind.FUNCTION, Kind.CLASS):
            impl_parts.append(_source_autodoc(obj.path))
        impl_section = DocstringSectionExamples(
            value=[(DocstringSectionKind.text, "\n\n".join(impl_parts))],
            title="Implementation:",
        )

        rebuilt = []
        ex_inserted = False
        for s in parsed:
            if _is_impl_note(s):
                continue
            if s.kind is DocstringSectionKind.examples and s.title != "Implementation:":
                s.value = [*s.value, (DocstringSectionKind.text, pytest_md)]
                rebuilt.append(s)
                rebuilt.append(impl_section)
                ex_inserted = True
                continue
            rebuilt.append(s)

        if not ex_inserted:
            ex_section = DocstringSectionExamples(
                value=[(DocstringSectionKind.text, pytest_md)],
            )
            rebuilt.extend([ex_section, impl_section])

        obj.docstring.parsed = rebuilt
        obj.extra["dev_impl_section"] = True
