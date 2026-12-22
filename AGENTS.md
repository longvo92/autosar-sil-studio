# Working agreement

Read README.md and the four files under docs before changing behavior. Work in the main session. Respond in Vietnamese unless asked otherwise. Keep code and repository documentation in English.

Run python -m unittest discover -s tests -v before and after changes. Start with the first incomplete milestone. Implement a small end-to-end slice, test positive and negative cases, and report the exact commands, platform, gaps and changed files. Keep the sample runnable.

Use synthetic fixtures only. Keep original ASW untouched. No MATLAB dependencies, architecture-specific names in the core or mandatory LLVM/Ninja. GUI work starts with M7, after M5 and M6 are complete; the core and CLI must keep working without it. Do not build a C debugger, code editor or parameter tuning. Preserve CLI compatibility. Never treat missing service responses, missing expected values or unresolved communication as successful validation. Do not publish or push without a direct request.
