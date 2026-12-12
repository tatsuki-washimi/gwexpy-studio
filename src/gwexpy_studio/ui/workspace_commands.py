"""Workspace command shapes shared by the Qt bridge and window."""

WORKSPACE_GESTURES = frozenset(
    {
        "load",
        "apply",
        "read_io",
        "apply_multi",
        "compare_selections",
        "time_frequency_maps",
        "run_peak_fit",
        "run_block_mean_psd",
        "run_resonance_comparison",
        "diagnosis_maps",
        "run_coupling_diagnosis",
        "run_diagnosis_block_psd",
    }
)

WORKSPACE_REQUIRED = {
    "comparison_psds": frozenset({"object_ids"}),
    "record_comparison_decision": frozenset({"object_id", "status", "reason"}),
    "peak_workspace": frozenset({"psd"}),
    "run_peak_fit": frozenset({"psd", "params"}),
    "run_block_mean_psd": frozenset({"timeseries"}),
    "run_resonance_comparison": frozenset({"psd"}),
    "resonance_comparison_workspace": frozenset({"psd"}),
    "record_fit_decision": frozenset({"fit_id", "status", "reason"}),
    "selection_members": frozenset({"source"}),
    "time_frequency_maps": frozenset({"source", "selector", "stride", "q"}),
    "diagnosis_maps": frozenset({"source", "selector", "cwt", "hht"}),
    "run_coupling_diagnosis": frozenset({"source", "drafts"}),
    "run_diagnosis_block_psd": frozenset({"source", "selector", "selections"}),
    "record_diagnosis_decision": frozenset({"result_id", "status", "reason"}),
    "compare_selections": frozenset({"source", "drafts"}),
    "new_project": frozenset(),
    "open_project": frozenset({"path"}),
    "save_project": frozenset(),
    "close_project": frozenset(),
    "set_ui_state": frozenset({"ui_state"}),
    "undo_analysis": frozenset(),
    "redo_analysis": frozenset(),
    "review_restore": frozenset(),
    "restore_project": frozenset({"review", "confirmed"}),
    "list_recoveries": frozenset(),
    "recover_project": frozenset({"run_id"}),
    "discard_recovery": frozenset({"run_id"}),
}
WORKSPACE_OPTIONAL: dict[str, frozenset[str]] = {
    kind: frozenset() for kind in WORKSPACE_REQUIRED
}
WORKSPACE_OPTIONAL.update(
    {
        "selection_members": frozenset({"diagnosis"}),
        "diagnosis_maps": frozenset({"name", "channels"}),
        "compare_selections": frozenset({"fft"}),
        "save_project": frozenset({"path", "ui_state"}),
        "new_project": frozenset({"ui_state"}),
        "review_restore": frozenset({"redo"}),
        "run_block_mean_psd": frozenset({"params"}),
        "run_resonance_comparison": frozenset({"params"}),
        "run_coupling_diagnosis": frozenset(
            {"channel_metadata", "fft", "bootstrap_iterations", "bootstrap_seed"}
        ),
        "run_diagnosis_block_psd": frozenset({"params"}),
    }
)
