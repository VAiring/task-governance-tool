"""Deterministic offline test lanes and CI policy for this repository."""

from __future__ import annotations

import sys

sys.dont_write_bytecode = True

import argparse
from contextlib import contextmanager
import json
import os
import unittest
from unittest import mock
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any


DEFAULT_REPO_ROOT = Path(__file__).resolve().parents[1]
BASE_LANES = ("fast", "integration", "release")
ALL_LANE = "all"
CI_EVENTS = ("pull_request", "push", "workflow_dispatch")
CI_PYTHON_VERSIONS = ("3.12", "3.14")
CI_PUSH_BRANCHES = ("main",)
RELEASE_CANDIDATE_EVENT = "workflow_dispatch"

CI_CHECK_INVOCATION = "python tools/test_lanes.py --repo . --check"
CI_MATRIX_INVOCATION = (
    'python tools/test_lanes.py --repo . --matrix-event '
    '"${{ github.event_name }}"'
)
CI_LANE_INVOCATION = (
    'python tools/test_lanes.py --repo . --lane "${{ matrix.lane }}" '
    '--ci-event "${{ github.event_name }}" '
    '--expected-python "${{ matrix.python-version }}"'
)
CI_PLATFORM_SMOKE_INVOCATION = "python tools/test_lanes.py --repo . --platform-smoke"
CI_R3_PLATFORM_INVOCATION = "python tools/test_lanes.py --repo . --r3-platform"

# Pin the accepted R3 cases individually so dropping a method from a
# still-present module cannot silently narrow the two platform runs.
R3_PLATFORM_TEST_IDS = (
    "test_os_runner_process.PosixRunnerProcessTests.test_actual_sigxcpu_is_resource_exceeded",
    "test_os_runner_process.PosixRunnerProcessTests.test_cancellation_stops_a_ready_root",
    "test_os_runner_process.PosixRunnerProcessTests.test_cancellation_stops_the_ordinary_group_and_reaps_child",
    "test_os_runner_process.PosixRunnerProcessTests.test_inheritable_parent_descriptor_is_not_passed_to_target",
    "test_os_runner_process.PosixRunnerProcessTests.test_nonzero_and_output_cap_keep_only_closed_results",
    "test_os_runner_process.PosixRunnerProcessTests.test_parent_waits_and_reaps_ordinary_child",
    "test_os_runner_process.PosixRunnerProcessTests.test_prelaunch_cancellation_acquires_no_process_result",
    "test_os_runner_process.PosixRunnerProcessTests.test_root_success_waits_for_ordinary_child_to_finish",
    "test_os_runner_process.PosixRunnerProcessTests.test_script_and_module_keep_fixed_argv_cwd_environment_and_limits",
    "test_os_runner_process.PosixRunnerProcessTests.test_steps_stop_on_first_failure_and_aggregate_only_executed_prefix",
    "test_os_runner_process.PosixRunnerProcessTests.test_wall_timeout_stops_a_waiting_root",
    "test_os_runner_process_failures.PosixAdmissionFailureTests.test_physical_admission_rejects_owned_executable_changed_env_and_missing_entry",
    "test_os_runner_process_failures.PosixAdmissionFailureTests.test_wrong_native_host_policy_or_non_native_paths_are_rejected",
    "test_os_runner_process_failures.PosixRequestFailureTests.test_cancel_observer_interruption_is_not_success",
    "test_os_runner_process_failures.PosixRequestFailureTests.test_cancellation_before_and_between_steps_never_launches_the_next_step",
    "test_os_runner_process_failures.PosixRequestFailureTests.test_each_launched_nonpass_stops_before_the_next_step",
    "test_os_runner_process_failures.PosixRequestFailureTests.test_prelaunch_failure_is_empty_but_later_failure_keeps_exact_prefix",
    "test_os_runner_process_failures.PosixStepFailureTests.test_drain_failure_is_nonpass_even_when_closure_proves_discard",
    "test_os_runner_process_failures.PosixStepFailureTests.test_loop_interruption_and_unmeasured_cpu_never_become_pass",
    "test_os_runner_process_failures.PosixStepFailureTests.test_other_group_probe_errors_remain_sanitized_failures",
    "test_os_runner_process_failures.PosixStepFailureTests.test_persistent_permission_error_exhausts_bounds_without_process_zero",
    "test_os_runner_process_failures.PosixStepFailureTests.test_process_zero_or_pipe_closure_uncertainty_cannot_pass",
    "test_os_runner_process_failures.PosixStepFailureTests.test_root_success_requires_fresh_absence_after_transient_probe_errors",
    "test_os_runner_process_failures.PosixStepFailureTests.test_setup_and_proven_creation_failure_are_no_launch",
    "test_os_runner_process_failures.PosixStepFailureTests.test_unproved_creation_interruption_is_launched_cleanup_failure",
    "test_os_runner_process_failures.PosixSyscallFailureTests.test_only_cpu_signal_is_a_cpu_limit_not_an_unknown_sigkill",
    "test_os_runner_process_failures.PosixSyscallFailureTests.test_pipe_drain_bounds_counts_discards_bytes_and_reports_read_failure",
    "test_os_runner_process_failures.PosixSyscallFailureTests.test_retirement_interruption_never_proves_process_zero",
    "test_os_runner_process_failures.PosixSyscallFailureTests.test_root_wait_accounting_uses_user_cpu_not_system_cpu",
    "test_os_runner_process_failures.PosixSyscallFailureTests.test_wait_failure_and_invalid_cpu_are_sanitized_and_unmeasured",
    "test_release_contract.ReleaseContractCheckerTests.test_ci_initial_platform_and_full_candidate_boundaries_fail_closed",
    "test_release_contract.ReleaseContractCheckerTests.test_ci_policy_wiring_event_and_candidate_drift_fail",
    "test_release_contract.ReleaseContractCheckerTests.test_manual_shard_comparison_keeps_matrix_history_reports_and_candidate_isolation",
    "test_release_contract.ReleaseContractCheckerTests.test_r3_dispatch_isolated",
    "test_runner_native_candidate.NativeArgumentTests.test_native_child_receives_ordered_literals_and_fixed_limits",
    "test_runner_native_candidate.NativeArgumentTests.test_only_candidate_policy_takes_literal_steps_without_time_overrides",
    "test_runner_native_candidate.NativeArgumentTests.test_posix_final_bytes_and_pointer_slots_include_empty_args_and_environment",
    "test_runner_native_candidate.NativeArgumentTests.test_posix_overflow_in_later_step_blocks_request_before_first_creation",
    "test_runner_native_candidate.NativeArgumentTests.test_windows_final_utf16_bound_including_paths_and_empty_quoted_args",
    "test_runner_native_candidate.NativeBudgetTests.test_cpu_exhaustion_differs_from_wall_and_unattributed_kill",
    "test_runner_native_candidate.NativeBudgetTests.test_cumulative_budget_charges_descendants_without_per_step_rounding",
    "test_runner_native_candidate.NativeBudgetTests.test_failed_exit_observation_at_cumulative_deadline_preserves_timeout",
    "test_runner_native_candidate.NativeBudgetTests.test_next_launch_denial_cannot_relabel_an_earlier_launch",
    "test_runner_native_candidate.NativeBudgetTests.test_timeout_cannot_clear_an_unproved_retirement",
    "test_runner_native_candidate.NativeBudgetTests.test_unbound_guard_and_withdrawal_immediately_after_creation",
    "test_runner_native_candidate.NativeBudgetTests.test_windows_completed_job_limit_survives_drain_failure",
    "test_runner_native_candidate.NativeBudgetTests.test_windows_native_cleanup_failure_preserves_creation_and_job_observation",
    "test_runner_native_candidate.NativeCreationTests.test_cancellation_during_final_confirmation_prevents_creation",
    "test_runner_native_candidate.NativeCreationTests.test_creation_reports_the_service_refusal_independently_of_native_accounting",
    "test_runner_native_candidate.NativeCreationTests.test_deployment_change_during_authorization_prevents_creation",
    "test_runner_native_candidate.NativeCreationTests.test_interruption_during_final_confirmation_preserves_only_prior_launches",
    "test_runner_native_candidate.NativeCreationTests.test_posix_interruption_before_and_after_receiving_child",
    "test_runner_native_candidate.NativeCreationTests.test_refusal_precedes_native_setup_and_preserves_earlier_launch",
    "test_runner_native_candidate.NativeCreationTests.test_windows_interruption_and_post_creation_failure_are_distinct",
    "test_skill_self_containment.SkillSelfContainmentTests.test_ci_uses_the_shared_release_checker_and_keeps_runtime_smokes",
    "test_test_lanes.TestLanePolicyTests.test_r3_platform_cli",
    "test_test_lanes.TestLanePolicyTests.test_r3_platform_outcomes",
    "test_test_lanes.TestLanePolicyTests.test_r3_platform_selection",
)

PLATFORM_SMOKE_MODULES = (
    "test_async_backup_mcp_process",
    "test_async_backup_opportunity",
    "test_async_backup_process",
    "test_async_backup_runtime",
    "test_async_backup_service",
    "test_cli_help",
    "test_os_artifact_operations",
    "test_os_runner_preparation",
    "test_os_runner_process",
    "test_os_runner_process_failures",
    "test_runner_native_candidate",
    "test_setup_state_separation",
    "test_state_resolver",
    "test_state_separation",
    "test_state_transition_primitives",
    "test_review_handoff",
    "test_review_handoff_preparation",
    "test_review_workspace",
    "test_task_preapproval",
    "test_task_validation",
)
PLATFORM_ORDINARY_HOSTS = ("linux", "darwin")
PLATFORM_RUNNER_GATE_HOSTS = ("linux", "darwin")
PLATFORM_RUNNER_GATE_MODULE = "test_os_runner_gate"
PLATFORM_RUNNER_GATE_TEST_IDS = (
    "test_m242_runner_service.VerificationRunnerServiceTests."
    "test_false_process_proof_is_pending_then_restart_cleanup_allows_next_generation",
    "test_m243c_runner_gate.M243CRunnerGateTests."
    "test_posix_pending_cleanup_only_and_stale_target_refuse_completion",
)
PLATFORM_ORDINARY_TEST_IDS = (
    "test_state_resolver_validation_reuse.DatabaseValidationReuseTests."
    "test_retained_snapshot_blocks_process_writer_after_admission_returns",
    "test_state_resolver_validation_reuse.DatabaseValidationReuseTests."
    "test_unsupported_hash_reuse_validates_fresh_state_and_ignores_prior_proof",
    "test_m224_package_forward.M224PackageForwardTests."
    "test_qualified_old_executables_refuse_real_setup_retirement_barrier",
    "test_m14_integrated_acceptance.M14IntegratedAcceptanceTests."
    "test_setup_doctor_and_default_flow_are_integrated_and_target_safe",
    "test_m224_evidence_acceptance.M224EvidenceAcceptanceTests."
    "test_current_v1_null_bundles_and_report_consumer_are_consistent",
    "test_setup.SetupCommandTests."
    "test_git_project_requires_effective_canonical_state_ignore",
    "test_task_work_folders.WorkFolderBoundaryTests."
    "test_parent_substitution_at_mkdir_cannot_redirect_creation",
    "test_task_work_folders.WorkFolderBoundaryTests."
    "test_posix_work_root_stays_bound_to_the_pinned_project",
    "test_setup_recovery.SetupManagedBackupRecoveryTests."
    "test_setup_preview_and_write_restore_current_managed_generation",
    "test_setup_recovery.SetupManagedBackupRecoveryTests."
    "test_existing_unreadable_primary_is_never_replaced_from_backup",
    "test_post_commit_maintenance.PostCommitMaintenanceTests."
    "test_physical_install_invalid_viewer_config_preserves_primary_success",
    "test_routine_backup.RoutineBackupTests."
    "test_lock_deferred_and_copy_failure_both_remain_due",
    "test_m223_evidence_projection_integration.EvidenceResolverBoundaryTests."
    "test_public_setup_repairs_safe_oversized_index_only_in_setup_mode",
)
PERFORMANCE_TEST_MODULE = "test_backup_performance"
DETERMINISTIC_PERFORMANCE_TEST_IDS = (
    "test_backup_performance.BackupPerformanceTests."
    "test_copied_fixture_has_own_evidence_identity_and_preserves_source",
    "test_backup_performance.BackupPerformanceTests."
    "test_small_and_large_backup_only_functional_contract",
    "test_backup_performance.BackupPerformanceTests."
    "test_small_and_large_viewer_and_combined_functional_contract",
)
MANUAL_TIMING_QUALIFICATION_TEST_IDS = (
    "test_backup_performance.BackupPerformanceTests."
    "test_small_and_large_backup_only_performance_contract",
    "test_backup_performance.BackupPerformanceTests."
    "test_small_and_large_viewer_and_combined_performance_contract",
)


# Module ownership is explicit. A new or removed discovered test module fails
# validation until this repository policy is reviewed and updated.
LANE_MODULES: dict[str, tuple[str, ...]] = {
    "fast": (
        "test_automatic_completion_destination",
        "test_automatic_completion_repository",
        "test_checkpoint_cli",
        "test_checkpoints",
        "test_cli_envelope",
        "test_cli_help",
        "test_completion_commit_cli",
        "test_completion_commit_schema",
        "test_completion_cycle_lifecycle",
        "test_completion_cycle_repository",
        "test_completion_evidence",
        "test_completion_history_projection",
        "test_completion_pure_helpers",
        "test_effort_advisory",
        "test_evidence_format_selection",
        "test_evidence_reader_codec",
        "test_evidence_reader_oracle",
        "test_evidence_reader_regressions",
        "test_evidence_test_support",
        "test_finding_resolutions",
        "test_git_snapshot",
        "test_git_workflow_examples",
        "test_handoffs",
        "test_lane_query_scaling",
        "test_legacy_reopen_scope",
        "test_m214c_stored_task_validation",
        "test_m214d_contract_pointer_validation",
        "test_m223_bundle_assembly_pure",
        "test_m223_canonical_json_pure",
        "test_m22_artifact_manifests",
        "test_m22_evidence_ledger_pure",
        "test_m22_review_provenance_pure",
        "test_m242_evidence_compatibility",
        "test_m242_runner_git",
        "test_m242_runner_model",
        "test_m242_runner_plan",
        "test_m242_runner_plan_cli",
        "test_m242_runner_plan_edit",
        "test_own_review_query_scaling",
        "test_package_fixture",
        "test_project_scope",
        "test_python314_exception_reporting",
        "test_relocation",
        "test_review_answer_pure_decoder",
        "test_review_answer_pure_provenance",
        "test_review_answer_pure_values",
        "test_review_answer_reader_oracle",
        "test_review_answer_reuse",
        "test_review_answer_round_binding",
        "test_review_answer_transport",
        "test_review_continuation",
        "test_review_continuation_schema",
        "test_review_delivery",
        "test_review_evidence",
        "test_review_finalization_continuation_repository",
        "test_review_finalization_git",
        "test_review_finalization_origin",
        "test_review_finalization_repository",
        "test_review_handoff",
        "test_review_handoff_preparation",
        "test_review_handoff_windows",
        "test_review_material_reuse",
        "test_review_packet",
        "test_review_preparation_repository",
        "test_review_results",
        "test_review_session_repository",
        "test_review_session_transport",
        "test_review_wait_continuation_transition",
        "test_review_wait_request_continuation",
        "test_review_workspace",
        "test_runner_procedure_input",
        "test_runner_query_scaling",
        "test_runner_terminal_contention",
        "test_selection",
        "test_sequential_transitions",
        "test_session_identity",
        "test_session_slot",
        "test_session_slot_cli",
        "test_session_slot_index",
        "test_storage_paths",
        "test_strict_path",
        "test_target_review_preparation",
        "test_task_add",
        "test_task_batch",
        "test_task_compact",
        "test_task_complete",
        "test_task_context",
        "test_task_contracts",
        "test_task_current",
        "test_task_edit",
        "test_task_fixture",
        "test_task_list",
        "test_task_next",
        "test_task_ownership",
        "test_task_ownership_cli",
        "test_task_preapproval",
        "test_task_registration_context",
        "test_task_show",
        "test_task_show_projection",
        "test_task_validation",
        "test_task_write_atomicity",
        "test_usage_admission_sharing",
        "test_usage_attribution",
        "test_usage_attribution_repository",
        "test_usage_batch_adapter",
        "test_usage_batch_repository",
        "test_usage_collected_review",
        "test_usage_collection",
        "test_usage_continuation",
        "test_usage_evidence",
        "test_usage_evidence_repository",
        "test_usage_incremental",
        "test_usage_incremental_lifecycle",
        "test_usage_integer_keys",
        "test_usage_integer_ranges",
        "test_usage_integer_unknown",
        "test_usage_legacy_review_attribution",
        "test_usage_lifecycle",
        "test_usage_locator_admission",
        "test_usage_locator_lifecycle",
        "test_usage_locator_repository",
        "test_usage_locators",
        "test_usage_missing_inputs",
        "test_usage_origin_admission",
        "test_usage_publication",
        "test_usage_reconciliation",
        "test_usage_reconciliation_changes_runtime",
        "test_usage_reconciliation_inputs",
        "test_usage_reconciliation_intervals",
        "test_usage_reconciliation_membership",
        "test_usage_reconciliation_oracle",
        "test_usage_reconciliation_pages",
        "test_usage_reconciliation_phase_pages",
        "test_usage_reconciliation_publication",
        "test_usage_reconciliation_ranges",
        "test_usage_reconciliation_reviews",
        "test_usage_reconciliation_runtime",
        "test_usage_reconciliation_scale",
        "test_usage_recovery",
        "test_usage_relation_inputs",
        "test_usage_response_adapter",
        "test_usage_response_attribution",
        "test_usage_response_page_experiment",
        "test_usage_response_repository",
        "test_usage_review_attribution",
        "test_usage_session_slot",
        "test_usage_snapshot_read",
        "test_usage_snapshot_reappearance",
        "test_usage_source_boundary",
        "test_usage_source_diagnostics",
        "test_usage_terminal_repository",
        "test_usage_terminal_transport",
        "test_usage_turn_adapter",
        "test_usage_wait_attribution",
        "test_usage_wait_repository",
        "test_usage_work_order",
    ),
    "integration": (
        "test_async_backup_capture",
        "test_async_backup_integration",
        "test_async_backup_logging",
        "test_async_backup_mcp_process",
        "test_async_backup_opportunity",
        "test_async_backup_process",
        "test_async_backup_repository",
        "test_async_backup_runtime",
        "test_async_backup_service",
        "test_backup_copy_lifetime",
        "test_backup_outcome",
        "test_backup_validation",
        "test_backup_validation_reuse",
        "test_collected_finding_mutations",
        "test_collection_task_index_migration",
        "test_completion_cycle_activation",
        "test_completion_cycle_history",
        "test_completion_review_scope",
        "test_criterion_link_collector_migration",
        "test_db_init",
        "test_debug_log",
        "test_debug_log_adoption",
        "test_debug_log_entry",
        "test_debug_log_metrics",
        "test_debug_log_processing",
        "test_delegated_finalization",
        "test_delegated_registration_history",
        "test_delegated_verification",
        "test_delegated_verification_host",
        "test_delegated_verification_integration",
        "test_delegated_verification_runner",
        "test_doctor",
        "test_evidence_incremental_publication",
        "test_evidence_projection_capture",
        "test_evidence_source_index_migration",
        "test_evidence_source_lookup_scaling",
        "test_integrated_subject_migration",
        "test_integrity_consumer_closure",
        "test_legacy_cleanup_pending",
        "test_live_read_consistency",
        "test_m17_cli_consumer_hardening",
        "test_m17_consumer_hardening",
        "test_m17_recovery_hardening",
        "test_m17_relocation_setup",
        "test_m17_setup_regressions",
        "test_m214b_recovery_boundaries",
        "test_m214c_consumer_boundaries",
        "test_m214d_consumer_boundaries",
        "test_m214d_snapshot_boundaries",
        "test_m223_bundle_storage",
        "test_m223_evidence_projection_integration",
        "test_m223_evidence_projection_publication",
        "test_m223_post_commit_evidence",
        "test_m224_evidence_acceptance",
        "test_m22_evidence_ledger_storage",
        "test_m22_verification_subjects",
        "test_m23s_schema22_consumers",
        "test_m23s_schema22_definitions",
        "test_m23s_schema22_lifecycle",
        "test_m23s_schema22_migration",
        "test_m23s_schema22_projection",
        "test_m23s_schema22_validation",
        "test_m242_r3a_schema20_storage",
        "test_m242_r3b_schema20_activation",
        "test_m242_runner_lifecycle",
        "test_m242_runner_process",
        "test_m242_runner_runtime",
        "test_m242_runner_service",
        "test_m242_runner_storage",
        "test_m242_runner_win32",
        "test_m243b_schema21_compatibility",
        "test_m243b_schema21_recovery",
        "test_m243b_schema21_storage",
        "test_m243c_runner_gate",
        "test_m244a_runner_acceptance",
        "test_m244b_legacy_fresh_acceptance",
        "test_manual_capture_transition",
        "test_manual_review_settlement",
        "test_operation_admission",
        "test_original_runner_origin",
        "test_os_artifact_operations",
        "test_os_runner_gate",
        "test_os_runner_preparation",
        "test_os_runner_process",
        "test_os_runner_process_failures",
        "test_own_review_index_migration",
        "test_post_commit_maintenance",
        "test_project_identity_bindings",
        "test_protection",
        "test_protection_logging",
        "test_protection_usage_recovery",
        "test_review_answer_collection",
        "test_review_answer_continuation_preparation",
        "test_review_answer_contract_completion",
        "test_review_answer_core",
        "test_review_answer_dedication",
        "test_review_answer_diagnostics",
        "test_review_answer_failures",
        "test_review_answer_fixture",
        "test_review_answer_hook_caller",
        "test_review_answer_hook_pending",
        "test_review_answer_host",
        "test_review_answer_installed",
        "test_review_answer_installed_finalization",
        "test_review_answer_item_pages",
        "test_review_answer_late_arrival",
        "test_review_answer_late_arrival_core",
        "test_review_answer_legacy_migration",
        "test_review_answer_registration",
        "test_review_answer_rejection",
        "test_review_answer_retained_origin",
        "test_review_answer_runtime_selection",
        "test_review_answer_runtime_setup",
        "test_review_answer_tracking_admission",
        "test_review_answer_tracking_collection",
        "test_review_answer_tracking_installed",
        "test_review_answer_wait_integration",
        "test_review_continuation_migration",
        "test_review_continuation_packet",
        "test_review_continuation_registration",
        "test_review_continuation_retirement",
        "test_review_continuation_snapshot",
        "test_review_effect_scope",
        "test_review_finalization",
        "test_review_finalization_continuation",
        "test_review_finalization_restore",
        "test_review_handoff_continuation",
        "test_review_handoff_continuation_recovery",
        "test_review_migration_preservation",
        "test_review_preparation",
        "test_review_session_install",
        "test_review_session_migration",
        "test_review_wait_basis",
        "test_review_wait_basis_handoff",
        "test_review_wait_collection_policy",
        "test_review_wait_continuation_cleanup",
        "test_review_wait_control_observation",
        "test_review_wait_controller",
        "test_review_wait_direct",
        "test_review_wait_failure_boundaries",
        "test_review_wait_failure_diagnostics",
        "test_review_wait_failure_notification",
        "test_review_wait_generation_switch",
        "test_review_wait_guard_reuse",
        "test_review_wait_handoff",
        "test_review_wait_host",
        "test_review_wait_host_selection",
        "test_review_wait_logging",
        "test_review_wait_managed",
        "test_review_wait_managed_continuation",
        "test_review_wait_mcp_relay",
        "test_review_wait_observation_repository",
        "test_review_wait_observer",
        "test_review_wait_occurrence_observation",
        "test_review_wait_polling",
        "test_review_wait_project",
        "test_review_wait_read_capacity",
        "test_review_wait_repository",
        "test_review_wait_runtime",
        "test_review_wait_runtime_identity",
        "test_review_wait_server",
        "test_review_wait_service",
        "test_review_wait_tracking_observation",
        "test_routine_backup",
        "test_runner_application",
        "test_runner_choice",
        "test_runner_execution_choice",
        "test_runner_execution_service",
        "test_runner_inventory_scope",
        "test_runner_lookup_migration",
        "test_runner_native_candidate",
        "test_runner_procedure_edit",
        "test_runner_procedure_store",
        "test_runner_provenance_candidate",
        "test_schema_admission_reuse",
        "test_session_slot_index_migration",
        "test_session_slot_migration",
        "test_session_slot_reacquisition",
        "test_setup",
        "test_setup_backup",
        "test_setup_features",
        "test_setup_recovery",
        "test_setup_snapshot_validation",
        "test_setup_state_separation",
        "test_sql_api_inventory",
        "test_sql_observation_boundaries",
        "test_sqlite_diagnostics",
        "test_sqlite_diagnostics_entry",
        "test_sqlite_file_access",
        "test_sqlite_observation_coverage",
        "test_sqlite_sql_trace",
        "test_state_file_creation",
        "test_state_resolver",
        "test_state_resolver_validation_reuse",
        "test_state_separation",
        "test_state_transition_primitives",
        "test_structural_read_admission",
        "test_task_note_bodies",
        "test_task_ownership_install",
        "test_task_ownership_migration",
        "test_task_ownership_runner",
        "test_task_work_folder_registration",
        "test_task_work_folders",
        "test_usage_attribution_install",
        "test_usage_continuation_install",
        "test_usage_evidence_install",
        "test_usage_hook_setup",
        "test_usage_integer_comparison",
        "test_usage_integer_migration",
        "test_usage_legacy_review_repository",
        "test_usage_lifecycle_install",
        "test_usage_normal_output",
        "test_usage_read_performance",
        "test_usage_review_input_validation",
        "test_usage_setup",
        "test_usage_snapshot_limits",
        "test_usage_wait_install",
        "test_verification_declaration",
        "test_verification_declaration_migration",
        "test_verification_procedure",
        "test_verification_receipts",
        "test_verification_results",
        "test_viewer_capture_admission",
        "test_viewer_config",
        "test_viewer_finding_index_migration",
        "test_viewer_incremental",
        "test_viewer_incremental_scale",
        "test_viewer_maintenance",
        "test_viewer_projection_storage",
        "test_viewer_renderer",
        "test_viewer_review_inventory",
        "test_viewer_snapshot",
        "test_viewer_targeted_admission",
        "test_worker_review_app_server",
        "test_worker_review_flow",
        "test_worker_review_repository",
        "test_worker_reviewer_host",
        "test_write_contention",
    ),
    "release": (
        "test_backup_performance",
        "test_document_contract",
        "test_document_history",
        "test_m14_integrated_acceptance",
        "test_m17_legacy_recovery_matrix",
        "test_m17_release_acceptance",
        "test_m19_legacy_upgrade_rehearsal",
        "test_m214b_legacy_recovery_boundaries",
        "test_m215_verification_input_capacity",
        "test_m224_package_forward",
        "test_migration_acceptance",
        "test_migration_history_validation",
        "test_release_contract",
        "test_runner_redesign_contract",
        "test_self_status",
        "test_skill_self_containment",
        "test_test_lanes",
    ),
}


# Rows are intentionally ordered for stable GitHub matrix JSON.
CI_POLICY: dict[str, tuple[tuple[str, str], ...]] = {
    "pull_request": (
        ("3.12", "fast"),
        ("3.12", "integration"),
        ("3.12", "release"),
        ("3.14", "fast"),
    ),
    "push": (
        ("3.12", "fast"),
        ("3.12", "integration"),
        ("3.12", "release"),
        ("3.14", "fast"),
        ("3.14", "integration"),
        ("3.14", "release"),
    ),
    "workflow_dispatch": (
        ("3.12", "all"),
        ("3.14", "all"),
    ),
}


class TestLaneError(RuntimeError):
    """A bounded deterministic lane-policy failure."""

    def __init__(self, code: str):
        super().__init__(code)
        self.code = code


@dataclass(frozen=True)
class LanePlan:
    """Validated ordered test identities and their owning modules."""

    test_ids: tuple[str, ...]
    test_modules: tuple[str, ...]
    module_owners: tuple[tuple[str, str], ...]

    def ids_for(self, lane: str) -> tuple[str, ...]:
        if lane == ALL_LANE:
            return self.test_ids
        if lane not in BASE_LANES:
            raise TestLaneError("test_lane_invalid")
        owners = dict(self.module_owners)
        return tuple(
            test_id
            for test_id, module in zip(
                self.test_ids,
                self.test_modules,
                strict=True,
            )
            if owners[module] == lane
        )

    def counts(self) -> dict[str, int]:
        return {
            lane: len(self.ids_for(lane))
            for lane in (*BASE_LANES, ALL_LANE)
        }


@dataclass(frozen=True)
class DiscoveredTests:
    """One standard discovery plus its validated lane plan."""

    suite: unittest.TestSuite
    cases: tuple[unittest.TestCase, ...]
    plan: LanePlan

    def ids_for(
        self,
        lane: str,
        *,
        ci_event: str | None = None,
    ) -> tuple[str, ...]:
        if ci_event is None:
            return self.plan.ids_for(lane)
        return ci_test_ids(self.plan, event=ci_event, lane=lane)

    def suite_for(
        self,
        lane: str,
        *,
        ci_event: str | None = None,
    ) -> unittest.TestSuite:
        selected = self.ids_for(lane, ci_event=ci_event)
        if selected == self.plan.test_ids:
            return self.suite
        selected_ids = frozenset(selected)
        return unittest.TestSuite(
            case for case in self.cases if case.id() in selected_ids
        )


def _flatten_suite(
    suite: unittest.TestSuite,
) -> tuple[unittest.TestCase, ...]:
    cases: list[unittest.TestCase] = []
    stack: list[Any] = [suite]
    while stack:
        item = stack.pop()
        if isinstance(item, unittest.TestSuite):
            stack.extend(reversed(tuple(item)))
        elif isinstance(item, unittest.TestCase):
            cases.append(item)
        else:
            raise TestLaneError("test_discovery_invalid")
    return tuple(cases)


def build_lane_plan(
    test_ids: Sequence[str],
    test_modules: Sequence[str],
    *,
    lane_modules: Mapping[str, Sequence[str]] = LANE_MODULES,
) -> LanePlan:
    """Validate exact module ownership without changing discovery order."""

    if tuple(lane_modules) != BASE_LANES:
        raise TestLaneError("test_lane_manifest_invalid")
    if len(test_ids) != len(test_modules) or not test_ids:
        raise TestLaneError("test_discovery_invalid")
    if len(set(test_ids)) != len(test_ids):
        raise TestLaneError("test_id_duplicate")

    owners: dict[str, str] = {}
    for lane in BASE_LANES:
        modules = tuple(lane_modules[lane])
        if not modules or any(
            not isinstance(module, str)
            or not module.startswith("test_")
            or "." in module
            for module in modules
        ):
            raise TestLaneError("test_lane_manifest_invalid")
        if modules != tuple(sorted(modules)):
            raise TestLaneError("test_lane_manifest_invalid")
        if len(set(modules)) != len(modules):
            raise TestLaneError("test_module_duplicate")
        for module in modules:
            if module in owners:
                raise TestLaneError("test_module_duplicate")
            owners[module] = lane

    discovered_modules: set[str] = set()
    normalized_ids: list[str] = []
    normalized_modules: list[str] = []
    for test_id, module in zip(test_ids, test_modules, strict=True):
        if (
            not isinstance(test_id, str)
            or not isinstance(module, str)
            or not test_id.startswith(f"{module}.")
        ):
            raise TestLaneError("test_discovery_invalid")
        normalized_ids.append(test_id)
        normalized_modules.append(module)
        discovered_modules.add(module)

    configured_modules = set(owners)
    if discovered_modules - configured_modules:
        raise TestLaneError("test_module_unassigned")
    if configured_modules - discovered_modules:
        raise TestLaneError("test_module_missing")

    plan = LanePlan(
        test_ids=tuple(normalized_ids),
        test_modules=tuple(normalized_modules),
        module_owners=tuple(sorted(owners.items())),
    )
    assigned = tuple(
        test_id
        for lane in BASE_LANES
        for test_id in plan.ids_for(lane)
    )
    if len(assigned) != len(plan.test_ids) or set(assigned) != set(plan.test_ids):
        raise TestLaneError("test_partition_invalid")
    return plan


def validate_ci_test_allocation(
    plan: LanePlan,
    *,
    deterministic_ids: Sequence[str] = DETERMINISTIC_PERFORMANCE_TEST_IDS,
    qualification_ids: Sequence[str] = MANUAL_TIMING_QUALIFICATION_TEST_IDS,
) -> None:
    """Fail closed around the one mixed functional/timing release module."""

    deterministic = tuple(deterministic_ids)
    qualification = tuple(qualification_ids)
    groups = (deterministic, qualification)
    if any(
        not group
        or group != tuple(sorted(group))
        or len(group) != len(set(group))
        for group in groups
    ) or set(deterministic) & set(qualification):
        raise TestLaneError("ci_test_allocation_invalid")

    owners = dict(plan.module_owners)
    expected = tuple(sorted((*deterministic, *qualification)))
    observed = tuple(
        test_id
        for test_id, module in zip(
            plan.test_ids,
            plan.test_modules,
            strict=True,
        )
        if module == PERFORMANCE_TEST_MODULE
    )
    if (
        owners.get(PERFORMANCE_TEST_MODULE) != "release"
        or observed != expected
        or not set(expected).issubset(plan.ids_for("release"))
    ):
        raise TestLaneError("ci_test_allocation_invalid")


def ci_test_ids(
    plan: LanePlan,
    *,
    event: str,
    lane: str,
) -> tuple[str, ...]:
    """Apply the event policy after complete discovery and lane validation."""

    validate_ci_test_allocation(plan)
    if event not in CI_POLICY:
        raise TestLaneError("ci_event_invalid")
    if lane not in {configured_lane for _version, configured_lane in CI_POLICY[event]}:
        raise TestLaneError("ci_selection_invalid")
    selected = plan.ids_for(lane)
    if event == RELEASE_CANDIDATE_EVENT:
        return selected
    deferred = frozenset(MANUAL_TIMING_QUALIFICATION_TEST_IDS)
    return tuple(test_id for test_id in selected if test_id not in deferred)


def discover_tests(
    repo_root: Path,
    *,
    _allow_test_root: bool = False,
) -> DiscoveredTests:
    """Run standard unittest discovery once and validate its complete inventory."""

    root = repo_root.resolve()
    if not _allow_test_root and root != DEFAULT_REPO_ROOT.resolve():
        raise TestLaneError("test_repository_mismatch")
    tests_root = root / "tests"
    if not root.is_dir() or not tests_root.is_dir():
        raise TestLaneError("test_repository_invalid")

    os.environ["PYTHONDONTWRITEBYTECODE"] = "1"
    root_text = str(root)
    if root_text not in sys.path:
        sys.path.insert(0, root_text)
    loader = unittest.TestLoader()
    suite = loader.discover(
        start_dir=str(tests_root),
        pattern="test*.py",
        top_level_dir=str(tests_root),
    )
    if loader.errors:
        raise TestLaneError("test_discovery_failed")
    cases = _flatten_suite(suite)
    test_ids = tuple(case.id() for case in cases)
    test_modules = tuple(case.__class__.__module__ for case in cases)
    plan = build_lane_plan(test_ids, test_modules)
    validate_ci_test_allocation(plan)
    return DiscoveredTests(suite=suite, cases=cases, plan=plan)


def platform_smoke_suite(
    inventory: DiscoveredTests, *, runtime_platform: str | None = None,
) -> unittest.TestSuite:
    """Select platform coverage from complete discovery without changing base lanes."""

    modules = frozenset(PLATFORM_SMOKE_MODULES)
    ordinary_ids = frozenset(PLATFORM_ORDINARY_TEST_IDS)
    runner_ids = frozenset(PLATFORM_RUNNER_GATE_TEST_IDS)
    if (
        not modules or not modules.issubset(inventory.plan.test_modules)
        or not ordinary_ids.issubset(inventory.plan.test_ids)
        or not runner_ids.issubset(inventory.plan.test_ids)
        or PLATFORM_RUNNER_GATE_MODULE not in inventory.plan.test_modules
    ):
        raise TestLaneError("platform_smoke_invalid")
    platform = sys.platform if runtime_platform is None else runtime_platform
    if platform not in PLATFORM_ORDINARY_HOSTS:
        ordinary_ids = frozenset()
    if platform in PLATFORM_RUNNER_GATE_HOSTS:
        modules = modules | {PLATFORM_RUNNER_GATE_MODULE}
    else:
        runner_ids = frozenset()
    selected_ids = ordinary_ids | runner_ids
    return unittest.TestSuite(
        case
        for case, module in zip(inventory.cases, inventory.plan.test_modules, strict=True)
        if module in modules or case.id() in selected_ids
    )


def r3_platform_suite(inventory: DiscoveredTests) -> unittest.TestSuite:
    """Select the fixed R3 cases from validated standard discovery, in order."""
    required = frozenset(R3_PLATFORM_TEST_IDS)
    cases = [case for case in inventory.cases if case.id() in required]
    if (not required or len(required) != len(R3_PLATFORM_TEST_IDS)
            or tuple(test.id() for test in cases) != R3_PLATFORM_TEST_IDS):
        raise TestLaneError("r3_platform_invalid")
    return unittest.TestSuite(cases)


class _R3Result(unittest.TextTestResult):
    """Keep successful IDs separate from skips and expected failures."""

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.started = []
        self.passed = []

    def startTest(self, test):
        self.started.append(test.id())
        super().startTest(test)

    def addSuccess(self, test):
        self.passed.append(test.id())
        super().addSuccess(test)


def _run_r3_platform(suite: unittest.TestSuite) -> int:
    expected = [test.id() for test in _flatten_suite(suite)]
    if not expected or len(expected) != len(set(expected)):
        raise TestLaneError("r3_platform_invalid")
    with isolated_cli_caller():
        result = unittest.TextTestRunner(verbosity=2, resultclass=_R3Result).run(suite)
    if not result.wasSuccessful():
        return 1
    if (result.shouldStop or result.skipped or result.expectedFailures
            or result.started != expected or result.passed != expected):
        raise TestLaneError("r3_platform_incomplete")
    print(json.dumps({"r3_platform_passed": result.passed}, separators=(",", ":")))
    return 0


def validate_ci_policy() -> None:
    """Fail closed when the repository CI policy loses its exact coverage."""

    if tuple(CI_POLICY) != CI_EVENTS:
        raise TestLaneError("ci_policy_invalid")
    allowed_lanes = {*BASE_LANES, ALL_LANE}
    for event in CI_EVENTS:
        rows = CI_POLICY[event]
        if not rows or len(rows) != len(set(rows)):
            raise TestLaneError("ci_policy_invalid")
        if any(
            version not in CI_PYTHON_VERSIONS or lane not in allowed_lanes
            for version, lane in rows
        ):
            raise TestLaneError("ci_policy_invalid")
        if {version for version, _lane in rows} != set(CI_PYTHON_VERSIONS):
            raise TestLaneError("ci_policy_invalid")

    expected_pull_request = (
        ("3.12", "fast"),
        ("3.12", "integration"),
        ("3.12", "release"),
        ("3.14", "fast"),
    )
    expected_push = tuple(
        (version, lane)
        for version in CI_PYTHON_VERSIONS
        for lane in BASE_LANES
    )
    expected_candidate = tuple(
        (version, ALL_LANE) for version in CI_PYTHON_VERSIONS
    )
    if (
        CI_POLICY["pull_request"] != expected_pull_request
        or CI_POLICY["push"] != expected_push
        or CI_POLICY[RELEASE_CANDIDATE_EVENT] != expected_candidate
        or RELEASE_CANDIDATE_EVENT != "workflow_dispatch"
        or CI_PUSH_BRANCHES != ("main",)
    ):
        raise TestLaneError("ci_policy_invalid")


def ci_matrix(event: str) -> dict[str, list[dict[str, str]]]:
    """Return one deterministic GitHub Actions include matrix."""

    validate_ci_policy()
    if event not in CI_POLICY:
        raise TestLaneError("ci_event_invalid")
    return {
        "include": [
            {"lane": lane, "python-version": version}
            for version, lane in CI_POLICY[event]
        ]
    }


def validate_ci_selection(
    *,
    event: str,
    expected_python: str,
    lane: str,
    runtime_version: tuple[int, int] | None = None,
) -> None:
    """Bind one CI test job to the generated policy row and interpreter."""

    matrix = ci_matrix(event)
    row = {"lane": lane, "python-version": expected_python}
    if row not in matrix["include"]:
        raise TestLaneError("ci_selection_invalid")
    observed = runtime_version or (sys.version_info.major, sys.version_info.minor)
    if f"{observed[0]}.{observed[1]}" != expected_python:
        raise TestLaneError("ci_runtime_mismatch")


@contextmanager
def isolated_cli_caller():
    """Model one caller for disposable CLI fixtures; restore the caller's environment."""
    # Missing/malformed/cross-session tests override or remove this value
    # explicitly. This is test setup, never production Runner authentication.
    key = "CODEX_THREAD_ID"
    previous = os.environ.get(key)
    os.environ[key] = "00000000-0000-4000-8000-000000000001"
    try:
        yield
    finally:
        if previous is None:
            os.environ.pop(key, None)
        else:
            os.environ[key] = previous


def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="Validate or run deterministic repository test lanes."
    )
    parser.add_argument("--repo", default=str(DEFAULT_REPO_ROOT))
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument("--check", action="store_true")
    mode.add_argument("--lane", choices=(*BASE_LANES, ALL_LANE))
    mode.add_argument("--matrix-event", choices=CI_EVENTS)
    mode.add_argument("--platform-smoke", action="store_true")
    mode.add_argument("--r3-platform", action="store_true")
    parser.add_argument("--ci-event", choices=CI_EVENTS)
    parser.add_argument("--expected-python", choices=CI_PYTHON_VERSIONS)
    return parser


def _print_check(plan: LanePlan) -> None:
    counts = plan.counts()
    print(
        "test lanes: PASS "
        f"(all={counts['all']}; "
        f"fast={counts['fast']}; "
        f"integration={counts['integration']}; "
        f"release={counts['release']})"
    )


def main(argv: Sequence[str] | None = None) -> int:
    parser = _build_parser()
    args = parser.parse_args(argv)
    try:
        validate_ci_policy()
        if args.matrix_event is not None:
            if args.ci_event is not None or args.expected_python is not None:
                raise TestLaneError("test_lane_arguments_invalid")
            print(
                json.dumps(
                    ci_matrix(args.matrix_event),
                    ensure_ascii=True,
                    separators=(",", ":"),
                    sort_keys=True,
                )
            )
            return 0

        if (args.ci_event is None) != (args.expected_python is None):
            raise TestLaneError("test_lane_arguments_invalid")
        if (args.check or args.platform_smoke or args.r3_platform) and args.ci_event is not None:
            raise TestLaneError("test_lane_arguments_invalid")
        if args.r3_platform and (sys.platform not in PLATFORM_RUNNER_GATE_HOSTS or sys.version_info[:2] != (3, 12)):
            raise TestLaneError("r3_platform_host_invalid")
        if args.lane is not None and args.ci_event is not None:
            validate_ci_selection(
                event=args.ci_event,
                expected_python=args.expected_python,
                lane=args.lane,
            )

        inventory = discover_tests(Path(args.repo))
        if args.check:
            _print_check(inventory.plan)
            return 0

        if args.r3_platform:
            return _run_r3_platform(r3_platform_suite(inventory))
        if args.platform_smoke:
            suite = platform_smoke_suite(inventory)
            expected_count = suite.countTestCases()
            label = (
                f"platform checks ({expected_count} tests; "
                "not release qualification)"
            )
        else:
            lane = args.lane
            if lane is None:
                raise TestLaneError("test_lane_arguments_invalid")
            selected_ids = inventory.ids_for(lane, ci_event=args.ci_event)
            suite = inventory.suite_for(lane, ci_event=args.ci_event)
            expected_count = len(selected_ids)
            label = f"test lane: {lane} ({expected_count} tests)"
        print(label, file=sys.stderr)
        with isolated_cli_caller():
            result = unittest.TextTestRunner(verbosity=1).run(suite)
        if not result.wasSuccessful():
            return 1
        if result.testsRun != expected_count:
            raise TestLaneError("test_execution_count_mismatch")
        if (
            args.platform_smoke
            and sys.platform in PLATFORM_RUNNER_GATE_HOSTS
            and result.skipped
        ):
            raise TestLaneError("platform_smoke_skipped")
        return 0
    except TestLaneError as exc:
        print(f"test lanes: ERROR ({exc.code})", file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
