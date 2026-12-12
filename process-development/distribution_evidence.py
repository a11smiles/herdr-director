"""Bind development utilities, adapters and verification programs to their observed tests."""
import hashlib
import json
import os
from pathlib import Path
import runpy


RETAINED = ("pr-metadata","agent-note","agent-ledger","train-record","train-assemble","train-publish",
            "train-promote","commit-check","review-queue","row-timing","ready-check","hot-files","done-guard","delegate")
PROJECT_CASES = {
    "qa_slots":"project_qa_slot_admission","sql_allocator_clock":"project_sql_allocator_clock",
    "sql_pool_leases":"project_sql_pool_leases",
    "plan_tab":"native_herdr_plan_tab","run_cleanup":"native_project_resource_cleanup_with_the_packaged_runner",
    "test_slot":"native_test_slot_admission_with_the_packaged_wrapper",
    "row_runner":"pinned_project_row_runner_with_shared_timing","sql_lease":"pinned_project_sql_lease",
    "heavy_lock":"pinned_heavy_admission","heavy_lock_cleanup":"pinned_heavy_cleanup","qa_matrix":"pinned_project_matrix",
    "qa_matrix_timing":"pinned_project_matrix_timing","suite_split":"pinned_project_suite_split","qa_gate_check":"pinned_qa_gate",
    "queue_sim":"pinned_queue_simulation","baseline_compare":"baseline_comparison","baseline_bugs":"baseline_filing",
    "set_status":"status_writer","launch_rules":"launch_admission","merge_replay":"landed_merge_replay",
    "review_scope":"focused_review_scope","criteria":"criteria_ledger","trunk_check":"trunk_checks",
    "provenance_check":"provenance_check", "provenance_claims":"provenance_claims",
    "provenance_locate":"provenance_locate"}
MOD = "test_assembled_mod.ModCheckTests.test_initial_render_of_assembled_director"


def distribution_cases():
    hooks = "integration/herdr-director/"
    tests = "tests/carried/scripts/tests/"
    hosted = "integration/multipli/.process/scripts/"
    mapping = {
        hosted+"heavy-lock":"test_matrix_tools.MatrixAdoptionTests.test_pinned_heavy_admission",
        hosted+"heavy-lock.py":"test_matrix_tools.MatrixAdoptionTests.test_pinned_heavy_admission",
        hosted+"baseline-compare":"test_matrix_tools.MatrixAdoptionTests.test_baseline_comparison",
        hosted+"baseline-compare.py":"test_matrix_tools.MatrixAdoptionTests.test_baseline_comparison",
        hosted+"baseline-bugs":"test_matrix_tools.MatrixAdoptionTests.test_baseline_filing",
        hosted+"baseline-bugs.py":"test_matrix_tools.MatrixAdoptionTests.test_baseline_filing",
        "integration/multipli/.claude/scripts/tests/run_stage_hook_build.py":"test_claude_hooks.ClaudeAdoptionTests.test_project_hook_staging_and_install_request_stay_in_disposable_worktrees",
        "integration/multipli/.claude/scripts/tests/run_train_exemption_boundary.py":"test_orchestration_rules.OrchestrationRuleTests.test_registered_train_exemption_boundary_on_the_assembled_project",
        "integration/multipli/.claude/scripts/tests/run_select_next.py":"test_orchestration_rules.OrchestrationRuleTests.test_project_task_selection_gate_follows_managed_and_standalone_entry_points",
        "integration/multipli/.claude/scripts/tests/run_record_exemption.py":"test_orchestration_rules.OrchestrationRuleTests.test_registered_exemption_recorder_suite_uses_only_the_authorized_routes",
        "audit/inventory.py":"test_audit_inventory.InventoryTests.test_inventory_compares_checkout_to_origin_without_refreshing_the_git_index",
        "audit/surfaces.py":"test_audit_surfaces.SurfaceTests.test_partial_installation_and_read_only_legacy_database",
        "audit/reconcile.py":"test_audit_reconcile.ReconcileTests.test_reconcile_observed_files_and_exact_written_criteria",
        tests+"run_manual_ops_audit.py":"test_matrix_tools.MatrixAdoptionTests.test_native_manual_operations_inventory",
        tests+"fake-gh-manual-ops/gh":"test_project_entrypoints.ProjectHookTests.test_manual_operations_tracker_fixture_only_reads_the_requested_issue",
        hosted+"manual-ops-audit":"test_project_entrypoints.ProjectHookTests.test_hosted_manual_operations_commands",
        hosted+"manual_ops_audit.py":"test_project_entrypoints.ProjectHookTests.test_hosted_manual_operations_commands",
        "tests/carried/adapters/codex/scripts/tests/run_loop_usage.py":"retained.loop-usage",
        "integration/multipli/.claude/scripts/preflight.py":"test_matrix_tools.MatrixAdoptionTests.test_native_project_suite_selection_with_the_packaged_runner",
        "integration/multipli/.claude/scripts/cleanup-processes.sh":"test_native_cleanup.NativeCleanupTests.test_preflight_runs_cleanup_suite_and_public_commands_observe_project_scope",
        "integration/multipli/.claude/scripts/cleanup_processes.py":"test_native_cleanup.NativeCleanupTests.test_preflight_runs_cleanup_suite_and_public_commands_observe_project_scope",
        "integration/multipli/.claude/scripts/tests/run_cleanup_processes.py":"test_native_cleanup.NativeCleanupTests.test_preflight_runs_cleanup_suite_and_public_commands_observe_project_scope",
        tests+"run_complete_check.py":"test_matrix_tools.MatrixAdoptionTests.test_native_task_completion_with_the_packaged_checker",
        "tests/carried/project/tests/run_heavy_lane.py":"test_matrix_tools.MatrixAdoptionTests.test_native_project_heavy_lane_with_the_packaged_runner",
        "integration/multipli/.process/project/tests/run_heavy_lane.py":"test_matrix_tools.MatrixAdoptionTests.test_native_project_heavy_lane_with_the_packaged_runner",
        "audit-executables.py":"test_audit_executables.AuditTests.test_matching_cases_and_source_digest_are_required",
        "build-release.py":"test_build_release.ReleaseTests.test_reproducible_digest_and_mode",
        "model-check.py":"test_model_check.ModelTests.test_actual_gate_and_negative_control",
        "report-release.py":"test_report_release.ReleaseDecisionTests.test_all_required_observations_are_for_exact_release_and_environment",
        "rehearse.py":"test_rehearse.RehearsalTests.test_cli_refuses_to_write_evidence_outside_vetting_root",
        "qualify.py":"test_distribution_evidence.DistributionEvidenceTests.test_cli_refuses_an_unverified_source",
        "packaging/process-bootstrap":"test_bootstrap.BootstrapTests.test_argv_status_and_unsafe_pointer",
        "integration/multipli/.claude/scripts/edit_issue.py":"test_requirement_links.ProjectLinkTests.test_normal_edit_routes_only_requirement_task_links_through_the_broker",
        "integration/multipli/.claude/scripts/new_issue.py":"test_requirement_links.ProjectLinkTests.test_new_requirement_with_eleven_planned_tasks_is_refused_before_tracker_access",
        hosted+"set_status.py":"test_task_start.ProjectStartTests.test_approved_plan_starts_the_task_and_ancestors_through_the_native_gate",
        hosted+"plan_review.py":"test_native_review_record.NativeWriterTests.test_mutating_commands_share_the_plan_review_issue_lock",
        "integration/multipli/.process/adapters/claude/hooks/review-limit.py":"test_review_permit_policy.ReviewPermitPolicyTests.test_hook_leaves_unrelated_commands_alone_and_refuses_invalid_review_input",
        hosted+"governor":"test_native_governor.PublicGovernorTests.test_signed_case_resumes_and_consistently_rewritten_cache_returns_no_action",
        hosted+"tests/run_governor.py":"test_native_governor.PublicGovernorTests.test_timeout_keeps_session_attribution_without_a_case_ruling",
        hooks+"director/bin/director-ask":"test_director_ask.DirectorAskTests.test_direct_and_indirect_calls_apply_the_project_ruling_before_any_alert",
        hooks+"director/bin/director-process-update":"test_director_process_update.InstallerTests.test_fresh_install_and_repeat_from_installed_theme",
        hooks+"director/bin/director-session":"test_director_session.DirectorSessionTests.test_background_receipt_keeps_top_level_labels_and_literal_program_arguments",
        "tests/unit/test_mod_update.mjs":"node.mod-update",
        "tests/unit/test_mod_dialog.mjs":"node.mod-dialog",
        "tests/fixtures/admission/reserve.py.txt":"test_machine_capacity.MachineCapacityTests.test_historical_reservation_expires_when_the_status_file_changes",
        "tests/fixtures/multipli-train/ready-check.txt":"retained.train-assemble",
        "tests/fixtures/multipli-train/wiki/tools/build_decisions_index.py":"retained.train-assemble",
        "tests/fixtures/reviewer/ready-check.txt":"retained.set-verdict",
        "tests/carried/adapters/codex/scripts/tests/run_set_verdict.py":"retained.set-verdict",
        "tests/carried/adapters/codex/scripts/tests/fake-gh/gh":"retained.set-verdict"}
    hook_tests="tests/carried/adapters/claude/hooks/tests/"
    for project_fixture in ("tests/run_train_promote.py", "tests/fake-gh-train-promote/fake_gh.py"):
        mapping[hosted + project_fixture] = "test_move_inventory.MoveInventoryTests.test_retained_delivery_and_train_suites_run_against_the_staged_project"
    mapping["integration/multipli/.claude/scripts/tests/run_scheduled_jobs.py"] = "test_orchestration_rules.OrchestrationRuleTests.test_native_schedule_suite_rejects_a_missing_watchdog_slot"
    mapping["integration/multipli/.claude/scripts/tests/run_start_task.py"] = "test_task_start.ProjectStartTests.test_checked_in_start_suite_uses_typed_issues_and_the_private_readiness_client"
    mapping["integration/multipli/.claude/scripts/tests/run_heavy_lane_kit.py"] = "test_move_inventory.MoveInventoryTests.test_project_heavy_lane_uses_its_own_fixture_kit"
    for verb in ("assemble","promote","publish","record"):
        for suffix in ("",".py"):
            mapping[hosted+"train-"+verb+suffix] = "test_train_provenance.TrainProvenanceTests.test_train_exports_execute_the_registered_native_contracts_in_a_private_clone"
    mapping[tests+"queue_sim_signal_launcher.py"] = "test_matrix_tools.MatrixAdoptionTests.test_pinned_queue_simulation"
    mapping[tests+"run_plan_review.py"] = "test_plan_limits.HistoricalPlanLimitsTests.test_carried_plan_suite_invokes_the_project_wrapper_and_refuses_a_missing_criterion"
    for folder in (tests,hosted+"tests/"):
        mapping[folder+"run_director_state.py"] = "test_project_entrypoints.ProjectHookTests.test_project_director_commands_use_the_selected_private_release_and_owning_mailbox"
        mapping[folder+"run_codex_agents.py"] = "test_project_role_mirrors.ProjectMirrorTests.test_scheduled_entry_files_preserve_read_order_and_select_packaged_stage"
    mapping[hosted+"tests/run_set_status.py"] = "test_matrix_tools.MatrixAdoptionTests.test_status_writer"
    mapping[hosted+"tests/run_launch_rules.py"] = "test_matrix_tools.MatrixAdoptionTests.test_launch_admission"
    mapping[hosted+"tests/run_criteria.py"] = "test_matrix_tools.MatrixAdoptionTests.test_criteria_ledger"
    mapping[hosted+"tests/run_train_publish.py"] = "test_train_provenance.TrainProvenanceTests.test_project_fixture_runners_load_their_dependencies_from_the_adopted_checkout"
    mapping[hosted+"tests/run_plan_tab.py"] = "test_matrix_tools.MatrixAdoptionTests.test_native_herdr_plan_tab"
    mapping[hosted+"tests/run_check_instructions.py"] = "test_matrix_tools.MatrixAdoptionTests.test_native_project_instructions_with_the_packaged_checker"
    for folder in (tests,hosted+"tests/"):
        mapping[folder+"run_codex_scheduled_prompts.py"] = "test_project_role_mirrors.ProjectMirrorTests.test_scheduled_entry_files_preserve_read_order_and_select_packaged_stage"
        mapping[folder+"run_provenance_review_step.py"] = "test_train_provenance.TrainProvenanceTests.test_project_provenance_suite_requires_a_bounded_train_correction"
    mapping[tests+"fake-codex/codex"] = "test_retained_helpers.RetainedHelperTests.test_reviewer_records_exact_prompts_and_supplies_scripted_receipts"
    mapping[tests+"fake-director-plan/director-plan"] = "test_retained_helpers.RetainedHelperTests.test_director_double_records_order_and_refuses_only_the_selected_step"
    for name in ("rate-limit-wakeup.sh","rate_limit_wakeup.py","tests/run_rate_limit_wakeup.py"):
        mapping["integration/multipli/.claude/scripts/"+name] = "test_orchestration_rules.OrchestrationRuleTests.test_rate_limit_wakeup_preserves_the_capture_and_waits_on_its_assigned_worker"
    for names,case in ((("stage-hook-build.sh","stage_hook_build.py"),"project_hook_staging_and_install_request_stay_in_disposable_worktrees"),
                       (("timer-plan.sh","timer_plan.py","tests/run_timer_plan.py"),"timer_comparison_recognizes_archived_listings_without_recreating_session_jobs"),
                       (("gh_gate.py",),"project_gh_budget_gate_uses_only_its_private_path_and_fake_tracker"),
                       (("mutant-workspace.sh","mutant_workspace.py"),"project_mutation_workspaces_run_their_disposable_build_and_restore_checks"),
                       (("capture-screens.sh","capture_screens.py","capture_screens.mjs","tests/run_capture_screens.py"),"project_capture_command_runs_its_viewport_suite")):
        for name in names:
            mapping["integration/multipli/.claude/scripts/"+name] = "test_claude_hooks.ClaudeAdoptionTests.test_"+case
    for name in ("run_herdr_adapter.py", "run_director_guards.py"):
        mapping["tests/carried/adapters/herdr/tests/"+name] = "test_retained_executables.RetainedContractTests.test_carried_herdr_runners_exercise_the_installed_adapter_and_guards"
        mapping["integration/multipli/.process/adapters/herdr/tests/"+name] = "test_project_entrypoints.ProjectHookTests.test_project_director_commands_use_the_selected_private_release_and_owning_mailbox"
    for name in ("run_project_keys", "run_session_state", "run_hookio", "run_kit_hooks", "run_review_limit"):
        mapping["integration/multipli/.process/adapters/claude/hooks/tests/"+name+".py"] = "test_claude_hooks.ClaudeAdoptionTests.test_project_hook_runners_use_the_shipped_checkout"
    git_hook_case = "test_native_git_hooks.NativeGitHookTests.test_project_commit_guards_and_attribution_notes"
    mapping[tests+"run_githooks_notes.py"] = git_hook_case
    for name in ("open-pr.sh","open_pr.py"):
        mapping["integration/multipli/.claude/scripts/"+name] = "test_open_project_pr.ProjectPullRequestTests.test_task_and_coaching_pr_contracts_on_the_staged_project"
    for name in ("agent-ledger", "agent-note", "agent_note.py"):
        mapping[hosted+name] = git_hook_case
    for name in ("pre-commit", "commit-msg", "post-commit", "pre-push"):
        mapping["integration/multipli/.githooks/"+name] = git_hook_case
    for folder in (".claude/scripts/",".process/scripts/"):
        for name in ("check-mirrors.sh","check_mirrors.py"):
            mapping["integration/multipli/"+folder+name]="test_project_role_mirrors.ProjectMirrorTests.test_hosted_mirror_commands_detect_independent_drift_in_every_configured_pair"
    for entry in (".claude/scripts/start-task.sh",".claude/scripts/start_task.py",".claude/scripts/set-status.sh",
                  ".claude/scripts/set_status.py",".process/scripts/set-status.sh"):
        mapping["integration/multipli/"+entry]="test_task_start.ProjectStartTests.test_approved_plan_starts_the_task_and_ancestors_through_the_native_gate"
    mapping[hosted+"plan-review"]="test_native_review_permits.ProtectedReviewTests.test_ordinary_native_call_and_broker_reviews_share_the_stage_limit"
    hosted_hooks = "integration/multipli/.process/adapters/claude/hooks/"
    mapping[hosted_hooks+"tests/run_board.py"]="test_claude_hooks.ClaudeAdoptionTests.test_project_hook_library_aliases"
    for name in ("brief-checked.py","brief-checked.sh","command-guard.py","commit-check.py","dispatch-status.py",
                 "done-guard.py","guardrail-integrity.py","guardrail-integrity.sh","hot-files.py","launch.sh",
                 "lib/kit.py","message-times.py","message-times.sh","no-scripted-replace.sh","registry-reminder.py",
                 "registry-reminder.sh","reply-times.py","review-limit.py","session-state.py","session-state.sh"):
        mapping[hosted_hooks+name]="test_claude_hooks.ClaudeAdoptionTests.test_hosted_hook_entries_execute_their_own_event_contracts"
    for name in ("sql-lease", "sql-lease.py"):
        mapping[hosted + name] = "test_orchestration_rules.OrchestrationRuleTests.test_mirrored_skill_routes_and_documented_sql_lease"
    for stem in ("criteria", "provenance-claims", "provenance-check", "provenance-locate"):
        for suffix in ("", ".py"):
            mapping[hosted + stem + suffix] = (
                "test_project_provenance.ProjectProvenanceTests.test_local_claims_through_installed_kit_and_project_delivery")
    mapping["integration/multipli/.process/adapters/director-adapter"] = (
        "test_project_entrypoints.ProjectHookTests.test_project_director_commands_use_the_selected_private_release_and_owning_mailbox")
    matrix = "test_matrix_tools.MatrixAdoptionTests."
    for name, test in (("check_instructions", "test_native_project_instructions_with_the_packaged_checker"),
                       ("check_test_switches", "test_native_project_test_switches_with_the_packaged_checker"),
                       ("check_mirrors", "test_native_project_mirror_pairs_with_the_packaged_checker")):
        mapping[tests+"run_"+name+".py"] = matrix+test
        if name != "check_mirrors":
            mapping[hosted+name+".py"] = matrix+test
            mapping[hosted+name.replace("_","-")+".sh"] = matrix+test
    for path in ("scripts/director-state","scripts/director-state.py","adapters/herdr/director-guards",
                 "adapters/herdr/director_guards.py","adapters/herdr/herdr-adapter","adapters/herdr/herdr-adapter.py"):
        mapping["integration/multipli/.process/"+path]=(
            "test_project_entrypoints.ProjectHookTests.test_project_director_commands_use_the_selected_private_release_and_owning_mailbox")
    for name in ("brief-checked","guardrail-integrity","launch","message-times","no-scripted-replace",
                 "registry-reminder","session-state"):
        mapping["integration/multipli/.claude/hooks/"+name+".sh"]=(
            "test_project_entrypoints.ProjectHookTests.test_installed_hooks_preserve_project_events_and_missing_install_behavior")
    for name in ("run_board","run_hookio","run_rows","run_shell","run_times","run_brief_checked","run_message_times",
                 "run_reply_times","run_project_keys","run_session_state"):
        mapping[hook_tests+name+".py"]="test_claude_hooks.ClaudeAdoptionTests.test_native_hook_libraries_and_event_contracts"
    mapping[hook_tests+"run.py"]="test_claude_hooks.ClaudeAdoptionTests.test_native_scripted_edit_matrix"
    mapping[hook_tests+"run_review_limit.py"]="test_claude_hooks.ClaudeAdoptionTests.test_native_review_limit_with_registered_hook"
    mapping[hook_tests+"kit_hook_stub.py"]="test_claude_hooks.ClaudeAdoptionTests.test_original_red_stub_fails_the_hook_event_contract"
    for name in ("heavy_lane","matrix_fixture_adapter","qa_matrix_fixture","run_checks","sql_cleanup","sql_pair",
                 "sql_pair_admission","sql_pair_capacity","sql_pair_composition","sql_pair_lifecycle","sql_pair_state",
                 "sql_pair_wrapper","stream_commands","suite_guard","test_environment"):
        mapping[tests+"run_"+name+".py"]="test_retained_executables.RetainedContractTests.test_project_runner_forwarders"
    mapping[hook_tests+"run_kit_hooks.py"]="test_claude_hooks.ClaudeAdoptionTests.test_native_hook_adapters_run_through_installed_launcher"
    for name in ("run_command_guard","run_dispatch_status","run_guardrail_integrity","run_registry_reminder"):
        mapping[hook_tests+name+".py"]="test_claude_hooks.ClaudeAdoptionTests.test_native_hook_command_and_dispatch_controls"
    for name in ("run_launch","run_project_schema","run_readme_cases","run_stubs"):
        mapping[hook_tests+name+".py"]="test_claude_hooks.ClaudeAdoptionTests.test_native_hook_launch_and_project_configuration"
    for file in ("mods/director/lib/instructions.js","mods/director/lib/store.js","mods/director/lib/process-update.js","mods/director/views/dialogs.js",
                 "tests/render/process-update.mjs","tests/unit/instructions.test.mjs"):
        mapping[hooks+file] = MOD
    for file in ("agent_logs.py","pr-metadata","pr-metadata.py","train_project.py"):
        mapping[hosted+file] = "test_hosted_exports.HostedExportTests.test_workflow_warns_on_draft_fails_ready_and_updates_one_sticky_comment"
    for stem in ("delivery-check","record-exemption","exemption-wiki-check"):
        for name in (stem+".sh",stem.replace("-","_")+".py"):
            mapping["integration/multipli/.claude/scripts/"+name] = "test_orchestration_rules.OrchestrationRuleTests.test_exported_exemption_commands_preserve_original_inputs_and_refusal_channels"
    for name in ("scripts/commit-check","scripts/done-guard","adapters/codex/scripts/loop-usage"):
        for suffix in ("",".py"):
            mapping["integration/multipli/.process/"+name+suffix] = "test_retained_executables.RetainedContractTests.test_read_only_project_exports_use_the_installed_command_contract"
    for name in ("complete-check","complete-check.py"):
        mapping[hosted+name] = "test_retained_executables.RetainedContractTests.test_completion_gate_reads_the_selected_project_at_installed_and_hosted_paths"
    for stem,body,suite in (("check-instructions","check_instructions","instructions"),
                           ("check-test-switches","check_test_switches","test_switches")):
        for name in (stem+".sh",body+".py"):
            mapping[hosted+name] = "test_matrix_tools.MatrixAdoptionTests.test_native_project_"+suite+"_with_the_packaged_checker"
    verdict_case = "test_matrix_tools.MatrixAdoptionTests.test_native_verdict_writer_publishes_through_the_project_tracker_and_reads_back_its_status"
    for name in ("set-verdict","set-verdict.py","tests/run_set_verdict.py"):
        mapping["integration/multipli/.process/adapters/codex/scripts/"+name] = verdict_case
    mapping[hosted+"tracker_project.py"] = verdict_case
    mapping["integration/multipli/.process/project/tests/run_controlled_bff_pair.py"] = "test_matrix_tools.MatrixAdoptionTests.test_registered_controlled_worker_pair_refuses_direct_execution_and_checks_its_matrix_chain"
    mapping["integration/multipli/.process/project/tests/run_sql_pair_lifecycle.py"] = "test_matrix_tools.MatrixAdoptionTests.test_registered_forwarders_reach_project_owned_test_cases"
    mapping["integration/multipli/.process/project/tests/test_runner_delegate.py"] = "test_matrix_tools.MatrixAdoptionTests.test_project_delegates_preserve_selected_runners_and_suite_admission"
    for path in ("worker-pnpm.sh", "tests/run_worker_pnpm.py"):
        mapping["integration/multipli/.process/project/"+path] = "test_matrix_tools.MatrixAdoptionTests.test_worker_installs_offline_and_limits_browser_concurrency"
    for folder in (".claude", ".process"):
        for name in ("heavy-lane.sh", "heavy_lane.py", "run-checks.sh", "run_checks.py"):
            mapping["integration/multipli/"+folder+"/scripts/"+name] = "test_matrix_tools.MatrixAdoptionTests.test_published_run_checks_and_heavy_lane_validate_pool_arguments_before_work"
    mapping["integration/multipli/.claude/scripts/preflight.sh"] = "test_orchestration_rules.OrchestrationRuleTests.test_native_preflight_uses_the_project_wrapper_and_disposable_toolchain"
    mapping["integration/multipli/.claude/scripts/tests/run_preflight.py"] = "test_orchestration_rules.OrchestrationRuleTests.test_native_preflight_uses_the_project_wrapper_and_disposable_toolchain"
    for name in ("director-activity.sh","director_activity.py","director-log.sh"):
        mapping["integration/multipli/.claude/scripts/"+name] = "test_orchestration_rules.OrchestrationRuleTests.test_director_activity_and_log_use_the_checkout_tracker_and_project_event_log"
    for stem in ("launch-rules","merge-replay","queue-sim","review-scope","trunk-check"):
        case = "test_matrix_tools.MatrixAdoptionTests.test_"+PROJECT_CASES[stem.replace("-","_")]
        for name in (stem,stem+".py"):
            mapping[hosted+name] = case
    for stem, suite in (("hot-files","hot_file_claims"), ("ready-check","ready_check"),
                        ("review-queue","review_queue"), ("row-timing","row_timing")):
        for name in (stem, stem+".py"):
            mapping[hosted+name] = "test_matrix_tools.MatrixAdoptionTests.test_project_"+suite
    for key in ("plan_tab","qa_matrix","qa_gate_check","row_runner","run_cleanup","suite_split","test_slot"):
        stem = key.replace("_","-")
        wrapper = "qa-matrix.sh" if key=="qa_matrix" else stem
        body = (key if key in {"plan_tab","test_slot"} else stem)+".py"
        case = "test_matrix_tools.MatrixAdoptionTests.test_"+PROJECT_CASES[key]
        for name in (wrapper,body):
            mapping[hosted+name] = case
    for name in ("status-report.sh","status_report.py"):
        mapping["integration/multipli/.claude/scripts/"+name] = "test_orchestration_rules.OrchestrationRuleTests.test_status_report_preserves_queue_sections_and_unchanged_report_state"
    for name in ("resume-check.sh","resume_check.py"):
        mapping["integration/multipli/.claude/scripts/"+name] = "test_orchestration_rules.OrchestrationRuleTests.test_native_resume_check_reads_the_registered_tasks_and_dependency_evidence"
    for verb, case in (("edit","test_edit_issue_export_uses_valid_dependency_types_and_verifies_writes"),
                       ("new","test_new_issue_export_validates_the_request_and_reads_back_created_items")):
        mapping["integration/multipli/.claude/scripts/"+verb+"-issue.sh"] = "test_blocker_writers.NativeBlockerTests."+case
    for name in ("run_edit_issue.py", "fake-gh/fake_gh.py"):
        mapping["integration/multipli/.claude/scripts/tests/"+name] = "test_blocker_writers.NativeBlockerTests.test_edit_issue_export_uses_valid_dependency_types_and_verifies_writes"
    for name in ("run_new_issue.py", "fake-gh/process-fixture.txt"):
        mapping["integration/multipli/.claude/scripts/tests/"+name] = "test_blocker_writers.NativeBlockerTests.test_new_issue_export_validates_the_request_and_reads_back_created_items"
    for stem in ("select-next", "issue-iteration", "select-requirement"):
        selector_case = ("test_project_task_selection_gate_follows_managed_and_standalone_entry_points" if stem == "select-next"
                         else "test_native_iteration_lookup_and_requirement_selection_against_the_disposable_tracker")
        for name in (stem+".sh", stem.replace("-", "_")+".py"):
            mapping["integration/multipli/.claude/scripts/"+name] = "test_orchestration_rules.OrchestrationRuleTests."+selector_case
    for stem, case in (("export-tree","test_native_tree_export_preserves_the_requested_git_contents"),
                       ("iteration-cascade","test_native_iteration_preview_and_plan_status_verify_the_tracker_response"),
                       ("plan-status","test_native_iteration_preview_and_plan_status_verify_the_tracker_response")):
        for name in (stem+".sh", stem.replace("-", "_")+".py"):
            mapping["integration/multipli/.claude/scripts/"+name] = "test_orchestration_rules.OrchestrationRuleTests."+case
    mapping["integration/multipli/.claude/scripts/tests/run_plan_status.py"] = "test_orchestration_rules.OrchestrationRuleTests.test_native_iteration_preview_and_plan_status_verify_the_tracker_response"
    for name in ("delegate","delegate.py"):
        mapping[hosted+name] = "test_matrix_tools.MatrixAdoptionTests.test_native_delegation_uses_machine_endpoints_and_attributes_the_herdr_session"
    for name in RETAINED:
        mapping[tests+"run_"+name.replace("-","_")+".py"] = "retained."+name
    for name,test in PROJECT_CASES.items():
        mapping[tests+"run_"+name+".py"] = "test_matrix_tools.MatrixAdoptionTests.test_"+test
    for name in ("test_slot", "merge_replay", "qa_matrix_timing", "row_runner"):
        mapping[hosted+"tests/run_"+name+".py"] = "test_matrix_tools.MatrixAdoptionTests.test_"+PROJECT_CASES[name]
    mapping[hosted+"tests/run_complete_check.py"] = "test_matrix_tools.MatrixAdoptionTests.test_native_task_completion_with_the_packaged_checker"
    mapping[hosted+"tests/run_review_queue.py"] = "test_matrix_tools.MatrixAdoptionTests.test_project_review_queue"
    mapping[hosted+"tests/run_heavy_lock.py"] = "test_matrix_tools.MatrixAdoptionTests.test_pinned_heavy_admission"
    case = "test_tracker_fixtures.TrackerFixtureTests.test_command_and_python_entries_answer_from_local_state"
    mapping[tests+"fake-gh/gh"] = case
    mapping["tests/carried/adapters/codex/scripts/tests/fake-gh/gh"] = case
    for name in ("baseline-bugs","commit-check","plan-review","pr-metadata","provenance-check","provenance-claims",
                 "ready-check","review-queue","review-scope","train-assemble","train-promote","train-publish",
                 "train-record","trunk-check"):
        mapping[tests+"fake-gh-"+name+"/gh"] = case
        if name not in {"baseline-bugs","commit-check","plan-review","provenance-claims"}:
            mapping[tests+"fake-gh-"+name+"/fake_gh.py"] = case
    for command in ("save-report.sh", "save_report.py", "state.sh", "state.py",
                    "save-verdict-comment.sh", "save_verdict_comment.py"):
        mapping["integration/multipli/.claude/scripts/" + command] = (
            "test_project_entrypoints.ProjectHookTests.test_report_and_state_entrypoints_preserve_report_bytes")
    for command in ("tests/run_save_report.py", "tests/run_state.py", "tests/run_save_verdict_comment.py"):
        mapping["integration/multipli/.claude/scripts/" + command] = (
            "test_project_reports.ProjectReportTests.test_public_report_and_session_state_commands")
    for name in ("run_train_record.py", "run_train_assemble.py", "run_review_scope.py", "run_trunk_check.py",
                 "fake-gh-ready-check/fake_gh.py", "attribution_fixtures.py",
                 "run_hosted_principal.py"):
        mapping[hosted+"tests/"+name] = (
            "test_train_provenance.TrainProvenanceTests.test_project_fixture_runners_load_their_dependencies_from_the_adopted_checkout")
    mapping["integration/multipli/.process/adapters/claude/hooks/tests/run_stubs.py"] = (
        "test_claude_hooks.ClaudeAdoptionTests.test_adopted_hook_stubs_use_the_host_install_and_prefer_the_worker_mount")
    for name in ("run_plan_review.py", "review_account.py"):
        mapping[hosted+"tests/"+name] = (
            "test_plan_limits.HistoricalPlanLimitsTests.test_carried_plan_suite_invokes_the_project_wrapper_and_refuses_a_missing_criterion")
    return mapping


def distribution_snapshot(source):
    source = Path(source)
    classify = runpy.run_path(str(source/"audit-executables.py"))["is_entry"]
    cases = distribution_cases()
    snapshot = {}
    for folder,dirs,files in os.walk(source):
        dirs[:] = [d for d in dirs if d not in {".git","__pycache__"}]
        if Path(folder)==source:
            dirs[:] = [d for d in dirs if d!="kit"]  # Separate release manifest and executable audit.
        for file in files:
            path = Path(folder)/file
            name = path.relative_to(source).as_posix()
            if path.is_symlink():
                raise ValueError("unexpected linked distribution source: "+name)
            data = path.read_bytes()
            if name not in cases and not (classify(path,data) or path.suffix==".js"):
                continue
            if name not in cases:
                raise ValueError("untested distribution executable: "+name)
            snapshot[name] = dict(sha256=hashlib.sha256(data).hexdigest(),mode=path.stat().st_mode&0o777,
                                  case=cases[name])
    if set(cases)!=set(snapshot):
        raise ValueError("missing distribution executables: "+", ".join(sorted(set(cases)-set(snapshot))))
    return snapshot


def confirm_distribution(before,after,passed):
    if before!=after:
        raise ValueError("distribution changed during verification")
    missing = {name:entry["case"] for name,entry in before.items() if entry["case"] not in passed}
    if missing:
        raise ValueError("missing executable unit evidence: "+json.dumps(missing,sort_keys=True))
    return before


def verification_digest(source):
    """Include imported helpers and fixture data even when they have no command-line entry."""
    records = []
    for folder,dirs,files in os.walk(source):
        if Path(folder)==source:
            dirs[:] = [d for d in dirs if d in {"audit","integration","kit","packaging","tests","register"}]
        dirs[:] = [d for d in dirs if d!="__pycache__"]
        for name in files:
            path = Path(folder)/name
            if path.is_symlink() or not path.is_file():
                raise ValueError("unexpected verification file: "+str(path))
            records.append((path.relative_to(source).as_posix(),path.stat().st_mode&0o111,
                            hashlib.sha256(path.read_bytes()).hexdigest()))
    return hashlib.sha256(json.dumps(sorted(records),separators=(",",":")).encode()).hexdigest()
