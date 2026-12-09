"""Translate an assigned harness to a concrete argument vector inside its own worker context."""


def launch_argv(harness, role, brief, model=None):
    if not isinstance(brief, str) or not brief.strip() or "\0" in brief:
        raise ValueError("a task brief is required")
    if not isinstance(role, str) or not role.strip():
        raise ValueError("missing role")
    if model is not None and (
        not isinstance(model, str) or not model or model.startswith("-")
    ):
        raise ValueError("invalid model")
    if role == "governor":
        if harness != "codex" or model not in (None, "gpt-6.2-astra"):
            raise ValueError("governor requires Codex gpt-6.2-astra")
        model = "gpt-6.2-astra"
    model_args = ["--model", model] if model else []
    prompt = "start" if role == "director" else f"Assigned role: {role}\n\n{brief}"
    if harness == "claude":
        return ["claude", "--dangerously-skip-permissions", *model_args, "--", prompt]
    if harness == "codex":
        return [
            "codex",
            "--no-daemon",
            "--dangerously-bypass-approvals-and-sandbox",
            *model_args,
            "--",
            prompt,
        ]
    if harness == "copilot":
        return ["copilot", "--allow-all", *model_args, "--interactive", prompt]
    raise ValueError("unknown harness")
