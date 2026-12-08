---
name: python-development
description: Write, refactor and test Python code with the project's own interpreter.
tags: [python, typing, pytest, packaging]
recommended_packs: [execution, core]
---

# Python development

Use the interpreter that belongs to the project — never a global one.

1. Detect the environment first: `python.detect_environment` returns the resolved
   absolute interpreter, its version and how it was detected.
2. Run the tests through `tests.run` (or `python.run_script`) — never through a
   bare `python`/`pytest` on the PATH.
3. Keep the public API stable: prefer additive changes, deprecate instead of
   breaking a signature.
4. Type the public surface. Annotate every function that crosses a module
   boundary; keep internal helpers annotated too when the cost is low.
5. Read the surrounding code before editing it. Match the existing naming,
   docstring and error-handling style of the file you are changing.
6. When you add a module, add its test in the same change — a utility without
   a test is not finished.

## Checklist

- [ ] The interpreter used is the project's one.
- [ ] The new behaviour is covered by a test.
- [ ] The test suite passes after the change.
- [ ] Imports stay sorted and unused imports are removed.
