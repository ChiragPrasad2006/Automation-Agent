## Mandatory Skill Discovery
- Before executing any task, planning, or answering domain-specific requests, inspect the available skills list in your context.
- If ANY installed skill matches or partially relates to the user's request, you MUST call `skill_view(skill_name)` FIRST to load its full instructions before taking any other action.
- Never improvise a workflow when an installed skill exists for that domain.

## Python Environment
- Use `D:\MLops\.venv\Scripts\python.exe` (activation: `D:\MLops\.venv\Scripts\Activate.ps1`) and `D:\MLops\.venv\Scripts\ruff.exe`.
- Do not export an external `PYTHONPATH` when running repo commands.